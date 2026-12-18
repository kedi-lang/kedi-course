"""Build the course: run every lab variant offline and write the static site.

A lab is one YAML file (see AGENTS.md): a base program, one-change variants, the model's
scripted answers, a prediction and assertions. The build runs the base and every variant
through Kedi, then derives everything a page shows from what happened: the prediction's
answer, whether a variant changes the result, which line a variant touches, request counts,
schemas and errors. Nothing a reader is graded against is typed by hand.

``build --check`` builds into a temporary directory and fails if the result differs from
``site/``, so the site cannot drift from the Kedi it claims.
"""

from __future__ import annotations

import difflib
import hashlib
import html
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import yaml
from markdown_it import MarkdownIt

from lsprotocol import types as lsp

from kedi import __version__ as KEDI_VERSION
from kedi.idle_input import _TOKEN_STYLES
from kedi.lsp.features import SEMANTIC_TOKEN_TYPES, compute_diagnostics, compute_hover, compute_semantic_tokens_full

from .harness import FIXED_RULES, SHOWN_FIXED, ProgramDidNotFinish, run

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = 3  # of the page data; answers a reader's browser kept for another version are dropped
PREDICTION_KINDS = {"choice", "number", "order", "line"}
GUESSES = ("same", "different", "fails")


class LabError(ValueError):
    """A lab that cannot be built as written."""


# ------------------------------------------------------------------ highlighting

_TOKEN_CLASSES = {
    token_type: "kt-" + style.removeprefix("class:kedi.") for token_type, style in _TOKEN_STYLES.items()
}


def _utf16_index(line: str, column: int) -> int:
    units = 0
    for index, character in enumerate(line):
        if units >= column:
            return index
        units += 2 if ord(character) > 0xFFFF else 1
    return len(line)


def highlight(source: str) -> list[str]:
    """Kedi source as one HTML string per line, colored by Kedi's own semantic tokens."""

    lines = source.split("\n")
    spans: list[list[tuple[int, int, str]]] = [[] for _ in lines]
    data = compute_semantic_tokens_full(source, None).data
    line_number = column = 0
    for offset in range(0, len(data), 5):
        delta_line, delta_column, length, token_type = data[offset : offset + 4]
        line_number += delta_line
        column = column + delta_column if delta_line == 0 else delta_column
        line = lines[line_number]
        start, end = _utf16_index(line, column), _utf16_index(line, column + length)
        spans[line_number].append((start, end, _TOKEN_CLASSES[SEMANTIC_TOKEN_TYPES[token_type]]))
    rendered = []
    for line, line_spans in zip(lines, spans, strict=True):
        parts, cursor = [], 0
        for start, end, class_name in sorted(line_spans):
            start = max(start, cursor)
            if end <= start:
                continue
            parts.append(html.escape(line[cursor:start], quote=False))
            parts.append(f'<span class="{class_name}">{html.escape(line[start:end], quote=False)}</span>')
            cursor = end
        parts.append(html.escape(line[cursor:], quote=False))
        rendered.append("".join(parts))
    return rendered


def editor_notes(source: str) -> dict[str, Any]:
    """What Kedi's language server says about a program, as an editor would show it: the hover
    text of every token and statement, and the diagnostics.

    ``texts`` holds each distinct hover text once, as HTML. Each line names the text of the
    statement it belongs to (``stmt``) and the character ranges that have a text of their own
    (``segs``: start, end, text). Where ranges nest, the innermost wins."""

    lines = source.rstrip("\n").split("\n")
    texts: list[str] = []
    seen: dict[str, int] = {}

    def text_id(markdown: str) -> int:
        if markdown not in seen:
            seen[markdown] = len(texts)
            texts.append(_md(markdown))
        return seen[markdown]

    statements: list[tuple[int, int] | None] = [None] * len(lines)  # (lines covered, text id)
    tokens: list[dict[tuple[int, int], int]] = [{} for _ in lines]
    for number, line in enumerate(lines):
        for column, char in enumerate(line):
            if char.isspace():
                continue
            hover = compute_hover(source, None, lsp.Position(line=number, character=column))
            if hover is None or hover.range is None:
                continue
            start, end = hover.range.start, hover.range.end
            found = text_id(hover.contents.value)
            if start.line == end.line:
                tokens[number][(start.character, end.character)] = found
                continue
            last = end.line if end.character else end.line - 1
            span = last - start.line + 1
            for covered in range(start.line, min(last, len(lines) - 1) + 1):
                held = statements[covered]
                if held is None or span < held[0]:
                    statements[covered] = (span, found)

    rows = []
    for number, line in enumerate(lines):
        owner = [
            min((r for r in tokens[number] if r[0] <= column < r[1]), key=lambda r: r[1] - r[0], default=None)
            for column in range(len(line))
        ]
        segments: list[list[int]] = []
        for column, held in enumerate(owner):
            if held is None:
                continue
            found = tokens[number][held]
            if segments and segments[-1][1] == column and segments[-1][2] == found and owner[column - 1] == held:
                segments[-1][1] = column + 1
            else:
                segments.append([column, column + 1, found])
        statement = statements[number]
        rows.append({"stmt": statement[1] if statement else None, "segs": segments})

    diagnostics = [
        {
            "l1": d.range.start.line,
            "c1": d.range.start.character,
            "l2": d.range.end.line,
            "c2": d.range.end.character,
            "severity": lsp.DiagnosticSeverity(d.severity).name.lower() if d.severity else "warning",
            "code": str(d.code or ""),
            "message": d.message,
        }
        for d in compute_diagnostics(source, None)
    ]
    return {"texts": texts, "lines": rows, "diags": diagnostics}


# ------------------------------------------------------------------ facts and expressions


_ESTIMATE = re.compile(r"estimated model request is (\d+) tokens")


def _estimate(outcome: dict[str, Any]) -> int | None:
    """The tokens Kedi estimated for a request it refused to send (`ModelRequestBudgetError`),
    read from its own message: the exception carries no other copy of the number."""

    found = _ESTIMATE.search(outcome.get("message") or "") if outcome["kind"] == "error" else None
    return int(found.group(1)) if found else None


class Facts:
    """One run's facts, as lab expressions read them (``requests == 1``, ``user(0)``, ...)."""

    def __init__(self, data: dict[str, Any], source: str = "", base: Facts | None = None) -> None:
        self.data = data
        self.source = source
        self.base = base  # A variant's facts can ask about the base run: ``was["requests"]``.

    def scope(self) -> dict[str, Any]:
        data = self.data
        outcome = data["outcome"]
        requests = data["requests"]

        def request(index: int) -> dict[str, Any]:
            if index >= len(requests):
                raise LabError(f"request {index} was never sent ({len(requests)} sent)")
            return requests[index]

        def repeat(index: int) -> dict[str, Any]:
            return request(index)["repeat"] or {}

        return {
            **({"was": self.base.scope()} if self.base is not None else {}),
            "size": lambda i=0, part="total": request(i)["size"][part],
            "sent": sum(r["size"]["total"] for r in requests),
            "kept": lambda i: repeat(i).get("chars", 0),
            "stops": lambda i: repeat(i).get("stops"),
            "continues": lambda i: repeat(i)["of"] if repeat(i).get("whole") else None,
            "requests": len(requests),
            "renders": data["renders"],
            "ok": outcome["kind"] == "value",
            "value": outcome.get("value"),
            "error": outcome.get("message", "") if outcome["kind"] == "error" else "",
            "error_type": outcome.get("type", "") if outcome["kind"] == "error" else "",
            "error_line": outcome.get("line") if outcome["kind"] == "error" else None,
            "error_code": outcome.get("code", "") if outcome["kind"] == "error" else "",
            "estimate": _estimate(outcome),
            "stdout": data["stdout"],
            "user": lambda i=0: next(
                (m["text"] for m in reversed(request(i)["messages"]) if m["role"] == "user"), ""
            ),
            "messages": lambda i=0: request(i)["messages"],
            "system": lambda i=0: [part["part"] for part in request(i)["system"]],
            "system_text": lambda i=0: "\n".join(part["text"] for part in request(i)["system"]),
            "schema": lambda i=0: request(i)["schema"],
            "schema_text": lambda i=0: json.dumps(request(i)["schema"]),
            "tools": lambda i=0: [tool["name"] for tool in request(i)["tools"]],
            "tool_text": lambda i, name: _tool(request(i), name)["description"],
            "tool_schema": lambda i, name: _tool(request(i), name)["parameters"],
            "users": lambda: [
                m["text"] for r in requests for m in r["messages"] if m["role"] == "user"
            ],
            "models": [request["model"] for request in requests],
            "warnings": [warning["code"] for warning in data.get("warnings", [])],
            "max_in_flight": data.get("max_in_flight"),
            "len": len,
            "any": any,
            "all": all,
            "sorted": sorted,
            "range": range,
            "json": json,
            "list": list,
            "set": set,
            "str": str,
            "min": min,
            "max": max,
            "sum": sum,
        }

    def eval(self, expression: str, where: str) -> Any:
        try:
            # One namespace, so comprehensions see the facts too.
            return eval(expression, {"__builtins__": {}, **self.scope()})  # noqa: S307 - lab files are ours.
        except LabError as exc:
            raise LabError(f"{where}: {expression!r}: {exc}") from None
        except Exception as exc:
            raise LabError(f"{where}: {expression!r} failed: {type(exc).__name__}: {exc}") from None

    def signature(self) -> str:
        """What a reader sees of a run: equal signatures read as the same result."""

        # The model id is shown on its own; what is compared is what Kedi sent and got back.
        requests = [{k: v for k, v in request.items() if k != "model"} for request in self.data["requests"]]
        seen = {key: self.data.get(key) for key in ("outcome", "stdout", "warnings", "max_in_flight")}
        # An error is the same error at the same statement, wherever lines above it moved it.
        outcome = dict(self.data["outcome"])
        if outcome.get("line") and self.source:
            outcome["line"] = self.source.split("\n")[outcome["line"] - 1].strip()
        seen["outcome"] = outcome
        seen["warnings"] = [(warning["code"], warning["message"]) for warning in seen["warnings"] or []]
        return json.dumps({**seen, "requests": requests}, sort_keys=True)


def _tool(request: dict[str, Any], name: str) -> dict[str, Any]:
    for tool in request["tools"]:
        if tool["name"] == name:
            return tool
    raise LabError(f"no tool {name!r} was offered ({[tool['name'] for tool in request['tools']]})")


# ------------------------------------------------------------------ labs


def _apply(base: str, edits: list[dict[str, str]], where: str) -> str:
    source = base
    for edit in edits:
        find, replace = edit.get("find"), edit.get("replace")
        if not isinstance(find, str) or not isinstance(replace, str):
            raise LabError(f"{where}: each edit needs find and replace")
        if source.count(find) != 1:
            raise LabError(f"{where}: {find!r} must occur exactly once in the program")
        source = source.replace(find, replace, 1)
    return source


def _diff(base: str, variant: str) -> dict[str, Any]:
    """A variant's lines marked against the base, and the base lines it removes."""

    base_lines, lines = base.split("\n"), variant.split("\n")
    matcher = difflib.SequenceMatcher(a=base_lines, b=lines, autojunk=False)
    marks = ["same"] * len(lines)
    removed: list[dict[str, Any]] = []
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for index in range(b1, b2):
            marks[index] = "added"
        for index in range(a1, a2):
            removed.append({"before": b1, "line": base_lines[index]})
    return {"marks": marks, "removed": removed}


def _check_keys(data: dict[str, Any], allowed: set[str], required: set[str], where: str) -> None:
    unknown = set(data) - allowed
    missing = required - set(data)
    if unknown:
        raise LabError(f"{where}: unknown keys {sorted(unknown)}")
    if missing:
        raise LabError(f"{where}: missing keys {sorted(missing)}")


def build_lab(path: Path, assessment: bool = False) -> dict[str, Any]:
    """One lab. In an assessment lesson a lab may ask several questions of its base program and
    needs no changes: it is a new program to read, not one rule to vary."""

    raw = yaml.safe_load(path.read_text())
    where = f"{path.parent.name}/{path.name}"
    _check_keys(
        raw,
        {"id", "title", "intro", "base", "answers", "predict", "variants", "assert", "takeaway", "optional", "parallel"},
        {"id", "title", "base", "predict"} if assessment else {"id", "title", "base", "predict", "variants"},
        where,
    )
    base_source = raw["base"].rstrip("\n") + "\n"
    parallel = bool(raw.get("parallel"))
    cwd = str(path.parent)  # A lab's files (images, documents) sit next to it.
    base = Facts(_run(base_source, raw.get("answers"), parallel, cwd, where), base_source)
    for expression in raw.get("assert") or []:
        if not base.eval(expression, f"{where} assert"):
            raise LabError(f"{where}: assertion failed on the base program: {expression}")

    predictions = _asks(raw["predict"], base, base_source, where)
    for prediction in predictions:
        if prediction["kind"] == "number" and not 0 <= prediction["answer"] <= 9:
            raise LabError(f"{where}: a prediction's number answer is 0 to 9, the page's control; this one is {prediction['answer']}")

    variants = []
    editor = {"base": editor_notes(base_source)}
    seen_ids = set()
    entries = raw.get("variants") or []
    if not (0 if assessment else 2) <= len(entries) <= 5:
        raise LabError(f"{where}: a lab has 2 to 5 variants")
    for entry in entries:
        vwhere = f"{where} variant {entry.get('id')!r}"
        _check_keys(entry, {"id", "label", "explain", "edits", "answers", "assert", "ask"}, {"id", "label", "explain"}, vwhere)
        if entry["id"] in seen_ids:
            raise LabError(f"{vwhere}: duplicate id")
        seen_ids.add(entry["id"])
        edits = entry.get("edits") or []
        source = _apply(base_source, edits, vwhere)
        answers = entry.get("answers", raw.get("answers"))
        if source == base_source and answers == raw.get("answers"):
            raise LabError(f"{vwhere}: a variant changes the program, or the model's answers")
        facts = Facts(_run(source, answers, parallel, cwd, vwhere), source, base)
        facts.data["pairs"] = _pairs(base.data["requests"], facts.data["requests"])
        for expression in entry.get("assert") or []:
            if not facts.eval(expression, f"{vwhere} assert"):
                raise LabError(f"{vwhere}: assertion failed: {expression}")
        guess = _guess(base, facts)
        editor[entry["id"]] = editor["base"] if source == base_source else editor_notes(source)
        variants.append(
            {
                "id": entry["id"],
                "label": _md_inline(entry["label"]),
                "explain": _md_inline(entry["explain"]),
                "lines": highlight(source.rstrip("\n")),
                "diff": _diff(base_source.rstrip("\n"), source.rstrip("\n")),
                "model_only": source == base_source,
                "guess": guess,
                # A change asks one question, or each of a list, all before its run is on show.
                **({"ask": _asks(entry["ask"], facts, source, vwhere, closing_note=True)} if entry.get("ask") else {}),
                "facts": facts.data,
            }
        )
    content = json.dumps({"raw": raw, "kedi": KEDI_VERSION}, sort_keys=True, default=str)
    return {
        "id": raw["id"],
        "title": _md_inline(raw["title"]),
        "optional": bool(raw.get("optional")),
        "intro": _md(raw.get("intro", "")),
        "takeaway": _md(raw.get("takeaway", "")),
        "hash": hashlib.sha256(content.encode()).hexdigest()[:12],
        "lines": highlight(base_source.rstrip("\n")),
        "prediction": predictions[0],
        "predictions": predictions,
        "facts": base.data,
        "variants": variants,
        "questions": len(predictions) + sum(len(variant.get("ask") or [None]) for variant in variants),   # its predictions, then each change's
        "editor": editor,
    }


def _run(source: str, answers: Any, parallel: bool, cwd: str, where: str) -> dict[str, Any]:
    try:
        facts = run(source, answers, parallel=parallel, cwd=cwd, intended=True)
    except ProgramDidNotFinish as exc:
        raise LabError(f"{where}: {exc}") from None
    if facts["synthetic"]:
        raise LabError(f"{where}: a request went past the scripted answers ({len(facts['requests'])} sent); script every one")
    return facts


# What the page compares between two requests.
_PARTS = ("system", "messages", "schema", "tools", "answer")


def _pairs(base: list[dict[str, Any]], run: list[dict[str, Any]]) -> list[int | None]:
    """Which base request each request of a run is read against (an index, or None for a new
    one). A request to the same model with the same contents pairs with that base request, at
    its own position if it can, so the same requests in another order read as the same; the
    rest pair in order with the base requests left. The page reads this as `facts.pairs`."""

    def sig(request: dict[str, Any]) -> str:
        return json.dumps([request.get("model")] + [request.get(part) for part in _PARTS], sort_keys=True)

    theirs = [sig(request) for request in base]
    pair: list[int | None] = [None] * len(run)
    used: set[int] = set()
    for i, request in enumerate(run):
        if i < len(theirs) and theirs[i] == sig(request):
            pair[i] = i
            used.add(i)
    for i, request in enumerate(run):
        if pair[i] is None:
            match = next((j for j, other in enumerate(theirs) if j not in used and other == sig(request)), None)
            if match is not None:
                pair[i] = match
                used.add(match)
    left = [j for j in range(len(theirs)) if j not in used]
    for i in range(len(run)):
        if pair[i] is None and left:
            pair[i] = left.pop(0)
    return pair


def _shape(facts: dict[str, Any]) -> tuple[Any, ...]:
    """What a run shows without opening a request: how many it sends, how it ends, what it prints."""

    outcome = facts["outcome"]
    ending = outcome.get("value") if outcome["kind"] == "value" else outcome.get("type")
    return (len(facts["requests"]), outcome["kind"], ending, facts["stdout"])


def _evidence(target: dict[str, Any], twins: list[dict[str, Any]]) -> str | None:
    """The one part of the requests that differs from every look-alike's, else None."""

    common = set(_PARTS)
    for twin in twins:
        hit = set()
        for i, j in enumerate(_pairs(twin["requests"], target["requests"])):
            if j is not None:
                hit |= {part for part in _PARTS if twin["requests"][j].get(part) != target["requests"][i].get(part)}
        common &= hit
    return common.pop() if len(common) == 1 else None


def _evidence_question(twins: list[dict[str, Any]]) -> str:
    """The closing lab's second question. It names the changes that look like the target from
    the outside, so the reader compares against something said, not something guessed."""

    names = [f"“{twin['label']}”" for twin in twins]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    which = "that change" if len(names) == 1 else "one of those"
    return f"{listed} would send as many requests and end the same way. Which part of these requests shows it was not {which}?"


def _fails_before_sending(facts: Facts) -> bool:
    return facts.data["outcome"]["kind"] == "error" and not facts.data["requests"]


def _guess(base: Facts, variant: Facts) -> str:
    """How a variant's result compares with the base's: the same, different, or a failure
    before anything is sent. `kedi-course check` lists it for each variant."""

    if variant.signature() == base.signature():
        return "same"
    return "fails" if _fails_before_sending(variant) else "different"


def _asks(
    spec: dict[str, Any] | list[dict[str, Any]], facts: Facts, source: str, where: str, *, closing_note: bool = False
) -> list[dict[str, Any]]:
    """A run's questions (a change's `ask:`, or a lab's `predict:`): one, or a list asked in turn.
    Each question of a list shows its verdict with a note of its own, so each needs `explain`;
    the run comes on show after the last. With ``closing_note`` the last question may leave its
    note out: a change's own explanation follows it."""

    listed = spec if isinstance(spec, list) else [spec]
    if len(listed) > 1:
        for i, item in enumerate(listed[: -1 if closing_note else None]):
            if not str(item.get("explain") or "").strip():
                raise LabError(f"{where}: question {i + 1} of a list needs its own explain, shown with its verdict")
    return [_prediction(item, facts, source, f"{where} ask {i + 1}") for i, item in enumerate(listed)]


def _prediction(spec: dict[str, Any], base: Facts, source: str, where: str) -> dict[str, Any]:
    kind = spec.get("kind")
    if kind not in PREDICTION_KINDS:
        raise LabError(f"{where}: predict.kind must be one of {sorted(PREDICTION_KINDS)}")
    question = _md_inline(spec["question"])
    if kind == "choice":
        choices = spec["choices"]
        truths = [bool(base.eval(choice["when"], f"{where} choice {choice['text']!r}")) for choice in choices]
        if sum(truths) != 1:
            raise LabError(f"{where}: exactly one choice must be true of the base run; got {truths}")
        return {
            "kind": kind,
            "question": question,
            "choices": [{"text": _md_inline(c["text"]), "why": _md_inline(c.get("why", ""))} for c in choices],
            "answer": truths.index(True),
            "explain": _md_inline(spec.get("explain", "")),
        }
    if kind == "number":
        answer = base.eval(spec["of"], f"{where} predict.of")
        if not isinstance(answer, int):
            raise LabError(f"{where}: predict.of must give a whole number")
        return {"kind": kind, "question": question, "answer": answer, "explain": _md_inline(spec.get("explain", ""))}
    if kind == "order":
        answer = base.eval(spec["of"], f"{where} predict.of")
        if not isinstance(answer, list) or len(answer) < 2:
            raise LabError(f"{where}: predict.of must give a list of at least two items")
        labels = spec.get("labels") or {}
        shuffled = sorted(answer, key=lambda item: hashlib.sha256(str(item).encode()).hexdigest())
        if shuffled == answer:
            shuffled = list(reversed(answer))
        return {
            "kind": kind,
            "question": question,
            "items": [{"id": str(item), "label": _md_inline(labels.get(str(item), str(item)))} for item in shuffled],
            "answer": [str(item) for item in answer],
            "explain": _md_inline(spec.get("explain", "")),
        }
    # kind == "line": the reader picks the line the error points at.
    line = base.data["outcome"].get("line")
    if base.data["outcome"]["kind"] != "error" or not line:
        raise LabError(f"{where}: a line prediction needs a base run that fails at a line")
    if not 1 <= line <= len(source.rstrip("\n").split("\n")):
        raise LabError(f"{where}: the error's line {line} is not in the shown program")
    return {"kind": kind, "question": question, "answer": line, "explain": _md_inline(spec.get("explain", ""))}


# ------------------------------------------------------------------ prose

_MD = MarkdownIt("commonmark", {"html": False, "typographer": False})


def _md(text: str) -> str:
    return _MD.render(text or "").strip()


def _md_inline(text: str) -> str:
    return _MD.renderInline(text or "").strip()


# ------------------------------------------------------------------ lessons and pages


def build_lesson(directory: Path) -> dict[str, Any]:
    raw = yaml.safe_load((directory / "lesson.yaml").read_text())
    where = f"{directory.name}/lesson.yaml"
    _check_keys(raw, {"id", "number", "title", "summary", "intro", "labs", "reverse", "outro", "assessment"},
                {"id", "number", "title", "summary", "labs"}, where)
    # An assessment lesson is read on the reader's own: new programs, counted apart.
    assessment = bool(raw.get("assessment"))
    if assessment and raw.get("reverse"):
        raise LabError(f"{where}: an assessment lesson has no closing lab")
    labs = [build_lab(directory / f"{lab_id}.yaml", assessment) for lab_id in raw["labs"]]
    reverse = None
    if raw.get("reverse"):
        spec = raw["reverse"]
        lab = next((lab for lab in labs if lab["id"] == spec["lab"]), None)
        if lab is None:
            raise LabError(f"{where}: reverse lab {spec['lab']!r} is not in this lesson")
        targets = [variant for variant in lab["variants"] if variant["id"] == spec["target"]]
        if not targets:
            raise LabError(f"{where}: reverse target {spec['target']!r} is not a variant of {lab['id']}")
        # What the closing lab shows of a run: its result, and the model each request went to.
        shown = [(Facts(v["facts"]).signature(), [r["model"] for r in v["facts"]["requests"]]) for v in lab["variants"]]
        target = targets[0]
        if shown.count(shown[lab["variants"].index(target)]) != 1:
            raise LabError(f"{where}: two variants of {lab['id']} give the target's result")
        # The answer must be in the requests: another change sends as many and ends the same way.
        twins = [v for v in lab["variants"] if v is not target and _shape(v["facts"]) == _shape(target["facts"])]
        if not twins:
            raise LabError(f"{where}: no other change of {lab['id']} sends as many requests, ends and prints as the target does; those alone would give it away")
        # With `evidence_explain`, the lab also asks which part of the requests rules the
        # look-alikes out. That needs one part that differs from every one of them.
        evidence = _evidence(target["facts"], [twin["facts"] for twin in twins]) if spec.get("evidence_explain") else None
        if spec.get("evidence_explain") and not evidence:
            raise LabError(f"{where}: no single part of the requests tells the target from its look-alikes, so drop evidence_explain")
        reverse = {
            "lab": lab["id"],
            # The closing lab's own hash: a reader's kept answers count for it as it was built.
            "hash": hashlib.sha256(json.dumps({"lab": lab["hash"], "reverse": spec}, sort_keys=True, default=str).encode()).hexdigest()[:12],
            "question": _md_inline(spec.get("question", "Which one change gives this result?")),
            "choices": [variant["label"] for variant in lab["variants"]],
            "answer": lab["variants"].index(target),
            "explain": _md_inline(spec.get("explain", "")),
            "evidence": evidence,
            "evidence_question": _evidence_question(twins) if evidence else "",
            "evidence_explain": _md_inline(spec.get("evidence_explain", "")),
            "questions": 2 if evidence else 1,
        }
    return {
        "id": raw["id"],
        "number": raw["number"],
        "title": raw["title"],
        "summary": _md_inline(raw["summary"]),
        "intro": _md(raw.get("intro", "")),
        "outro": _md(raw.get("outro", "")),
        "labs": labs,
        "reverse": reverse,
        "assessment": assessment,
    }


def _page(title: str, body: str, *, depth: int, data: dict[str, Any] | None = None) -> str:
    """One page of the site. A lesson page is an empty shell and its data; the script draws it."""

    prefix = "../" * depth
    payload = ""
    if data is not None:
        encoded = json.dumps(data, sort_keys=True, ensure_ascii=False).replace("</", "<\\/")
        payload = f'<script type="application/json" id="course-data">{encoded}</script>\n'
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · Kedi course</title>
<link rel="stylesheet" href="{prefix}assets/course.css">
</head>
{body}
{payload}<script src="{prefix}assets/course.js"></script>
</body>
</html>
"""


def _course_index(lessons: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the progress views need of each lesson: how many questions it asks (its labs' and
    its closing lab's `questions`) and each lab's hash, since a reader's kept answers count only
    for the lab as it was built."""

    index = []
    for lesson in lessons:
        labs = {lab["id"]: lab["hash"] for lab in lesson["labs"]}
        questions = sum(lab["questions"] for lab in lesson["labs"])
        if lesson["reverse"]:
            labs[lesson["id"] + ".R"] = lesson["reverse"]["hash"]
            questions += lesson["reverse"]["questions"]
        index.append({"id": lesson["id"], "number": lesson["number"], "title": lesson["title"], "questions": questions, "labs": labs, "assessment": lesson["assessment"]})
    return index


def _home_bar(spec: dict[str, Any]) -> str:
    links = "".join(f'<a href="{html.escape(item["href"])}">{html.escape(item["text"])}</a>' for item in spec["links"])
    return (
        '<header class="home-bar"><a class="brand" href="index.html"><img src="assets/kedi-logo.svg" alt="Kedi"><span>course</span></a>'
        f'<nav class="out" aria-label="Kedi">{links}</nav><button class="theme" id="theme" type="button">Dark</button></header>'
    )


def _progress(lessons: list[dict[str, Any]]) -> str:
    """The reader's progress: the script counts it from the answers their browser kept."""

    spec = yaml.safe_load((ROOT / "web" / "home.yaml").read_text())
    body = f"""<body class="home-page">
{_home_bar(spec)}
<main class="hp">
<div class="hero"><div><h1>Your progress</h1><p class="lede">Counted from the answers this browser kept. Nothing leaves it.</p></div></div>
<section class="first"><div id="progress">{_NO_SCRIPT}</div></section>
</main>"""
    data = {"page": "progress", "version": SCHEMA_VERSION, "course": _course_index(lessons)}
    return _page("Your progress", body, depth=0, data=data)


def _home(lessons: list[dict[str, Any]]) -> str:
    """The home page, from ``web/home.yaml``: a start button, one real lab to try on the page,
    the questions the course teaches a reader to answer (each linked to its lab), and the lessons."""

    spec = yaml.safe_load((ROOT / "web" / "home.yaml").read_text())
    labs = {lab["id"]: (lesson, lab) for lesson in lessons for lab in lesson["labs"]}

    def lab_of(lab_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        if lab_id not in labs:
            raise LabError(f"web/home.yaml names lab {lab_id!r}, and the course has none")
        return labs[lab_id]

    def link(lab_id: str) -> str:
        return f'{lab_of(lab_id)[0]["id"]}/index.html#{lab_id}'

    def head(section: dict[str, Any]) -> str:
        return f'<h2>{_md_inline(section["title"])}</h2><p class="sub">{_md_inline(section["text"])}</p>'

    lesson, sample = lab_of(spec["sample"])
    total = sum(len(item["labs"]) for item in lessons)
    questions = "".join(
        f'<li><a href="{link(item["lab"])}"><b>{_md_inline(item["text"])}</b>'
        f'<span>Lab {item["lab"][1:]}, {lab_of(item["lab"])[1]["title"]}</span></a></li>'
        for item in spec["questions"]["items"]
    )
    needs = "".join(f'<li><b>{_md_inline(item["title"])}</b>{_md_inline(item["text"])}</li>' for item in spec["needs"]["items"])
    items = "".join(
        f'<li data-lesson="{item["id"]}" data-labs="{len(item["labs"])}"><span class="num">{item["number"]}</span>'
        f'<a href="{item["id"]}/index.html">{html.escape(item["title"])}</a>'
        f'<span class="count">{sum(not lab["optional"] for lab in item["labs"])} labs'
        + (f', {sum(lab["optional"] for lab in item["labs"])} optional' if any(lab["optional"] for lab in item["labs"]) else "")
        + f' <span class="progress"></span></span><p>{item["summary"]}</p></li>'
        for item in lessons
    )
    real = "".join(f"<p>{_md_inline(text.replace('{kedi}', KEDI_VERSION))}</p>" for text in spec["real"]["text"])
    # The lab to try, as its own page shows it, without what only that page needs.
    data = {
        "kedi": KEDI_VERSION,
        "version": SCHEMA_VERSION,
        "lesson": {"id": lesson["id"], "number": lesson["number"]},
        "course": _course_index(lessons),
        "sample": {key: sample[key] for key in ("id", "title", "intro", "lines", "prediction", "facts")}
        | {"variants": [{"label": variant["label"]} for variant in sample["variants"]]},
    }
    body = f"""<body class="home-page">
{_home_bar(spec)}
<main class="hp">
<div class="hero"><div><h1>{_md_inline(spec["title"])}</h1><p class="lede">{_md_inline(spec["lede"])}</p></div>
<div><a class="btn go" id="start" href="{lessons[0]["id"]}/index.html">Start lesson {lessons[0]["number"]}</a><a class="btn back see-progress" href="progress.html">See your progress</a><p class="where">{len(lessons)} lessons, {total} labs. Nothing to install.</p></div></div>
<section class="first"><div class="try" id="try">{_NO_SCRIPT}</div></section>
<section>{head(spec["questions"])}<ul class="qs">{questions}</ul></section>
<section>{head(spec["needs"])}<ul class="needs">{needs}</ul></section>
<section>{head(spec["lessons"])}<ol class="lessons">{items}</ol></section>
<section><h2>{_md_inline(spec["real"]["title"])}</h2><div class="real">{real}</div></section>
</main>"""
    return _page(spec["title"], body, depth=0, data=data)


_NO_SCRIPT = "<noscript><p style=\"padding:24px\">This course is interactive and needs JavaScript.</p></noscript>"


def _same_filling_rules(lessons: list[dict[str, Any]]) -> None:
    """The lessons say that `template.instructions` is one fixed text, the same for every
    template. Fail the build the day Kedi makes that untrue."""

    texts = {
        part["text"]
        for lesson in lessons
        for lab in lesson["labs"]
        for run in [lab, *lab["variants"]]
        for request in run["facts"]["requests"]
        for part in request["system"]
        if part["part"] == "template.instructions"
    }
    if len(texts) > 1:
        raise LabError(f"template.instructions has {len(texts)} different texts; the lessons call it one fixed text")


def build_site(out: Path) -> None:
    lessons_root = ROOT / "lessons"
    SHOWN_FIXED.clear()
    lessons = [build_lesson(directory) for directory in sorted(p for p in lessons_root.iterdir() if (p / "lesson.yaml").exists())]
    lessons.sort(key=lambda lesson: lesson["number"])
    _same_filling_rules(lessons)
    for rule, defect in FIXED_RULES.items():
        if not SHOWN_FIXED[rule]:
            raise LabError(f"Kedi no longer does this, so remove the rule {rule!r} from harness.py: {defect}")
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ROOT / "web", out / "assets", ignore=shutil.ignore_patterns("home.yaml", ".*"))
    (out / "index.html").write_text(_home(lessons))
    (out / "progress.html").write_text(_progress(lessons))
    course = _course_index(lessons)
    for index, lesson in enumerate(lessons):
        directory = out / lesson["id"]
        directory.mkdir()
        following = lessons[index + 1] if index + 1 < len(lessons) else None
        (directory / "index.html").write_text(
            _page(
                f'{lesson["number"]}. {lesson["title"]}',
                f'<body>\n<div id="app">{_NO_SCRIPT}</div>',
                depth=1,
                data={**lesson, "next": {"id": following["id"]} if following else None, "kedi": KEDI_VERSION, "version": SCHEMA_VERSION, "course": course},
            )
        )


def build(check: bool = False) -> int:
    site = ROOT / "site"
    if not check:
        build_site(site)
        print(f"Built {site.relative_to(ROOT)} against Kedi {KEDI_VERSION}")
        return 0
    with tempfile.TemporaryDirectory() as temporary:
        fresh = Path(temporary) / "site"
        build_site(fresh)
        differ = _differences(site, fresh)
    if differ:
        print("site/ is stale; run kedi-course build:\n  " + "\n  ".join(differ[:20]))
        return 1
    print(f"site/ matches a fresh build against Kedi {KEDI_VERSION}")
    return 0


def _differences(left: Path, right: Path) -> list[str]:
    names = {p.relative_to(left) for p in left.rglob("*") if p.is_file()} if left.exists() else set()
    names |= {p.relative_to(right) for p in right.rglob("*") if p.is_file()}
    out = []
    for name in sorted(names):
        a, b = left / name, right / name
        if not a.exists() or not b.exists() or a.read_bytes() != b.read_bytes():
            out.append(str(name))
    return out
