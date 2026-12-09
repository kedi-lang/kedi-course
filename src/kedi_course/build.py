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
import shutil
import tempfile
from pathlib import Path
from typing import Any

import yaml
from markdown_it import MarkdownIt

from kedi import __version__ as KEDI_VERSION
from kedi.idle_input import _TOKEN_STYLES
from kedi.lsp.features import SEMANTIC_TOKEN_TYPES, compute_semantic_tokens_full

from .harness import ProgramDidNotFinish, run

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = 1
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


# ------------------------------------------------------------------ facts and expressions


class Facts:
    """One run's facts, as lab expressions read them (``requests == 1``, ``user(0)``, ...)."""

    def __init__(self, data: dict[str, Any], source: str = "") -> None:
        self.data = data
        self.source = source

    def scope(self) -> dict[str, Any]:
        data = self.data
        outcome = data["outcome"]
        requests = data["requests"]

        def request(index: int) -> dict[str, Any]:
            if index >= len(requests):
                raise LabError(f"request {index} was never sent ({len(requests)} sent)")
            return requests[index]

        return {
            "requests": len(requests),
            "renders": data["renders"],
            "ok": outcome["kind"] == "value",
            "value": outcome.get("value"),
            "error": outcome.get("message", "") if outcome["kind"] == "error" else "",
            "error_type": outcome.get("type", "") if outcome["kind"] == "error" else "",
            "error_line": outcome.get("line") if outcome["kind"] == "error" else None,
            "error_code": outcome.get("code", "") if outcome["kind"] == "error" else "",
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
            "answer_schema": lambda i=0: request(i)["answer_schema"],
            "answer_schema_text": lambda i=0: json.dumps(request(i)["answer_schema"]),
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
    """Which base lines a variant changes (its spot) and its lines marked against the base."""

    base_lines, lines = base.split("\n"), variant.split("\n")
    matcher = difflib.SequenceMatcher(a=base_lines, b=lines, autojunk=False)
    changed: list[int] = []
    marks = ["same"] * len(lines)
    removed: list[dict[str, Any]] = []
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        changed.extend(range(a1, a2) if a2 > a1 else [min(a1, len(base_lines) - 1)])
        for index in range(b1, b2):
            marks[index] = "added"
        for index in range(a1, a2):
            removed.append({"before": b1, "line": base_lines[index]})
    return {"spot": min(changed) if changed else None, "marks": marks, "removed": removed}


def _spot(base: str, edits: list[dict[str, str]]) -> dict[str, int]:
    """The base line a reader clicks to make a change: where its first edit's text begins."""

    for edit in edits:
        find = edit["find"]
        start = base.find(find)
        if start >= 0:
            start += len(find) - len(find.lstrip())
            return {"spot": base.count("\n", 0, start)}
    return {}


def _check_keys(data: dict[str, Any], allowed: set[str], required: set[str], where: str) -> None:
    unknown = set(data) - allowed
    missing = required - set(data)
    if unknown:
        raise LabError(f"{where}: unknown keys {sorted(unknown)}")
    if missing:
        raise LabError(f"{where}: missing keys {sorted(missing)}")


def build_lab(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text())
    where = f"{path.parent.name}/{path.name}"
    _check_keys(
        raw,
        {"id", "title", "intro", "base", "answers", "predict", "variants", "assert", "takeaway", "optional", "parallel"},
        {"id", "title", "base", "predict", "variants"},
        where,
    )
    base_source = raw["base"].rstrip("\n") + "\n"
    parallel = bool(raw.get("parallel"))
    cwd = str(path.parent)  # A lab's files (images, documents) sit next to it.
    base = Facts(_run(base_source, raw.get("answers"), parallel, cwd, where), base_source)
    for expression in raw.get("assert") or []:
        if not base.eval(expression, f"{where} assert"):
            raise LabError(f"{where}: assertion failed on the base program: {expression}")

    prediction = _prediction(raw["predict"], base, base_source, where)

    variants = []
    seen_ids = set()
    if not 2 <= len(raw["variants"]) <= 5:
        raise LabError(f"{where}: a lab has 2 to 5 variants")
    for entry in raw["variants"]:
        vwhere = f"{where} variant {entry.get('id')!r}"
        _check_keys(entry, {"id", "label", "explain", "edits", "answers", "assert"}, {"id", "label", "explain"}, vwhere)
        if entry["id"] in seen_ids:
            raise LabError(f"{vwhere}: duplicate id")
        seen_ids.add(entry["id"])
        edits = entry.get("edits") or []
        source = _apply(base_source, edits, vwhere)
        answers = entry.get("answers", raw.get("answers"))
        if source == base_source and answers == raw.get("answers"):
            raise LabError(f"{vwhere}: a variant changes the program, or the model's answers")
        facts = Facts(_run(source, answers, parallel, cwd, vwhere), source)
        for expression in entry.get("assert") or []:
            if not facts.eval(expression, f"{vwhere} assert"):
                raise LabError(f"{vwhere}: assertion failed: {expression}")
        guess, also = _guess(base, facts)
        variants.append(
            {
                "id": entry["id"],
                "label": _md_inline(entry["label"]),
                "explain": _md_inline(entry["explain"]),
                "lines": highlight(source.rstrip("\n")),
                "diff": {**_diff(base_source.rstrip("\n"), source.rstrip("\n")), **_spot(base_source, edits)},
                "model_only": source == base_source,
                "guess": guess,
                "also": also,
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
        "prediction": prediction,
        "facts": base.data,
        "variants": variants,
    }


def _run(source: str, answers: Any, parallel: bool, cwd: str, where: str) -> dict[str, Any]:
    try:
        return run(source, answers, parallel=parallel, cwd=cwd)
    except ProgramDidNotFinish as exc:
        raise LabError(f"{where}: {exc}") from None


def _fails_before_sending(facts: Facts) -> bool:
    return facts.data["outcome"]["kind"] == "error" and not facts.data["requests"]


def _guess(base: Facts, variant: Facts) -> tuple[str, list[str]]:
    """How a variant's result compares with the base's: the reader's one-tap guess, and any
    other guess that is also right (a variant that fails before sending, on a base that does
    too but differently, is also a different result)."""

    if variant.signature() == base.signature():
        return "same", []
    if _fails_before_sending(variant):
        return "fails", ["different"] if _fails_before_sending(base) else []
    return "different", []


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
    _check_keys(raw, {"id", "number", "title", "summary", "intro", "labs", "reverse", "outro"},
                {"id", "number", "title", "summary", "labs"}, where)
    labs = [build_lab(directory / f"{lab_id}.yaml") for lab_id in raw["labs"]]
    reverse = None
    if raw.get("reverse"):
        spec = raw["reverse"]
        lab = next((lab for lab in labs if lab["id"] == spec["lab"]), None)
        if lab is None:
            raise LabError(f"{where}: reverse lab {spec['lab']!r} is not in this lesson")
        targets = [variant for variant in lab["variants"] if variant["id"] == spec["target"]]
        if not targets:
            raise LabError(f"{where}: reverse target {spec['target']!r} is not a variant of {lab['id']}")
        signatures = [Facts(variant["facts"]).signature() for variant in lab["variants"]]
        if signatures.count(Facts(targets[0]["facts"]).signature()) != 1:
            raise LabError(f"{where}: two variants of {lab['id']} give the target's result")
        reverse = {
            "lab": lab["id"],
            "question": _md_inline(spec.get("question", "Which one change gives this result?")),
            "choices": [variant["label"] for variant in lab["variants"]],
            "answer": [variant["id"] for variant in lab["variants"]].index(spec["target"]),
            "facts": targets[0]["facts"],
            "explain": _md_inline(spec.get("explain", "")),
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
    }


def _page(title: str, body: str, *, depth: int, data: dict[str, Any] | None = None) -> str:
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
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="topbar"><a class="brand" href="{prefix}index.html">Kedi course</a><span class="topbar-meta">Computed offline against Kedi {KEDI_VERSION}</span></header>
<main id="main">
{body}
</main>
<footer class="foot">Every result on this page was computed offline by Kedi {KEDI_VERSION} with a scripted model: no key, no cost. To see what your own program sends, run <code>kedi-course run FILE</code>.</footer>
{payload}<script src="{prefix}assets/course.js"></script>
</body>
</html>
"""


def build_site(out: Path) -> None:
    lessons_root = ROOT / "lessons"
    lessons = [build_lesson(directory) for directory in sorted(p for p in lessons_root.iterdir() if (p / "lesson.yaml").exists())]
    lessons.sort(key=lambda lesson: lesson["number"])
    if out.exists():
        shutil.rmtree(out)
    (out / "assets").mkdir(parents=True)
    for asset in ("course.js", "course.css"):
        shutil.copy(ROOT / "web" / asset, out / "assets" / asset)
    items = "\n".join(
        f'<li><span class="num">{lesson["number"]}</span><div>'
        f'<a href="{lesson["id"]}/index.html">{html.escape(lesson["title"])}</a><p>{lesson["summary"]}</p>'
        f'<p class="labs-count">{sum(not lab["optional"] for lab in lesson["labs"])} labs</p></div></li>'
        for lesson in lessons
    )
    home = (ROOT / "web" / "home.md").read_text()
    (out / "index.html").write_text(
        _page("Learn Kedi by changing one thing", f'<section class="home">{_md(home)}<ol class="lessons">{items}</ol></section>', depth=0)
    )
    for index, lesson in enumerate(lessons):
        directory = out / lesson["id"]
        directory.mkdir()
        neighbours = {
            "previous": {"id": lessons[index - 1]["id"], "title": lessons[index - 1]["title"]} if index else None,
            "next": {"id": lessons[index + 1]["id"], "title": lessons[index + 1]["title"]} if index + 1 < len(lessons) else None,
        }
        body = f'<article class="lesson" id="lesson" data-lesson="{lesson["id"]}"></article>'
        (directory / "index.html").write_text(
            _page(f'{lesson["number"]}. {lesson["title"]}', body, depth=1, data={**lesson, **neighbours, "kedi": KEDI_VERSION})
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
