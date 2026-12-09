"""Run a Kedi program offline and record what the model sees.

Programs run as ``kedi FILE`` runs them: Kedi's model resolution hands every model id to a
scripted ``FunctionModel``, so the program's own ``> adapter:`` / ``> agent:`` lines decide the
mode. Nothing leaves the machine and no key is read.

What is recorded is Kedi's: the instruction parts it renders, the messages as the model receives
them (attachments included), the tools it offers and the output schema it asks for, the warnings
Kedi's editor shows for the program, then the program's value or its exact error. Requests are
counted at the model, not where Kedi renders them: a retry or a fallback sends again without
rendering again.

The scripted answers come from the lab. A request past the script gets a schema-valid synthetic
answer, and the result says so (the build refuses a lab that leaves one).

Two things are derived for every request, because they are what a reader of a run asks first:
how big each part of it is, and how much of it repeats an earlier request word for word (the
part a provider's prefix cache can reuse).
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import datetime
import http
import io
import json
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    BinaryContent,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from kedi.agent_adapter.model_resolution import pydantic_model_resolution

# Kedi does not export a request observer yet; the one private import lives here.
from kedi.agent_adapter.request.context import observe_requests
from kedi.engine import SequentialEngine
from kedi.lang import compile_program, parse_program
from kedi.lsp.features.diagnostics import compute_diagnostics

TIMEOUT_SECONDS = 30
FRAMEWORK = "Pydantic AI"  # Whose words a message carries when they are not the author's or Kedi's.

# What a provider answers when a request fails: the body its SDK hands back, so a failed request
# reads as it would in a real run. They are typical bodies, not recordings; a lab can script its
# own with ``{fail: 503, body: {...}}``.
_ERROR_BODIES: dict[str, dict[int, Any]] = {
    "openai": {
        401: {
            "message": "Incorrect API key provided: sk-proj-********************************Qx7A. "
            "You can find your API key at https://platform.openai.com/account/api-keys.",
            "type": "invalid_request_error",
            "param": None,
            "code": "invalid_api_key",
        },
        429: {
            "message": "Rate limit reached for requests. Please try again in 1.2s.",
            "type": "requests",
            "param": None,
            "code": "rate_limit_exceeded",
        },
        500: {
            "message": "The server had an error while processing your request. Sorry about that!",
            "type": "server_error",
            "param": None,
            "code": None,
        },
        503: {
            "message": "The engine is currently overloaded, please try again later.",
            "type": "server_error",
            "param": None,
            "code": None,
        },
    },
    "anthropic": {
        401: {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}},
        429: {
            "type": "error",
            "error": {"type": "rate_limit_error", "message": "This request would exceed your organization's rate limit."},
        },
        500: {"type": "error", "error": {"type": "api_error", "message": "Internal server error"}},
        503: {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
        529: {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
    },
}


def _error_body(spec: dict[str, Any], model: str) -> Any:
    if "body" in spec:
        return spec["body"]
    status = int(spec["fail"])
    provider = model.partition(":")[0].split("-")[0]
    known = _ERROR_BODIES.get(provider, {})
    return known.get(status) or {"error": {"code": status, "message": http.HTTPStatus(status).phrase}}


# Known defects of Kedi (kedi-lang/kedi#383) that would otherwise show in every request. The
# course teaches the intended behaviour, so these are shown as they will be once fixed. Each
# rule counts its uses: a full build fails on a rule that no longer finds anything, so a rule
# leaves with the defect.
_STUB_DESCRIPTION = "This stub is generated for Python introspection."
_RETURNS_SUFFIX = re.compile(r"\s*Returns `[^`]+` instance\.$")
SHOWN_FIXED: collections.Counter[str] = collections.Counter()
_intended = False  # Set for the length of one run: the build shows the intended form, `run FILE` what Kedi sends.
FIXED_RULES = {
    "stub description": "a `~Type` schema carries a stub docstring as its description",
    "returns suffix": "a procedure tool's description ends with \"Returns `T` instance.\"",
    "error class": "an error header names RuntimeError in place of the error's class",
    "child artifact part": "a task child's artifact contract sits inside its profile part",
}


def _description(value: str) -> str | None:
    """A schema or tool description as intended: None when nothing of it is the author's."""

    if not _intended:
        return value or None
    if value == _STUB_DESCRIPTION:
        SHOWN_FIXED["stub description"] += 1
        return None
    cut = _RETURNS_SUFFIX.sub("", value)
    if cut != value:
        SHOWN_FIXED["returns suffix"] += 1
    return cut or None


_RETURNS_IN_JSON = re.compile(r"\s*Returns `[^`\"]+` instance\.(?=\")")


def _result_as_intended(text: str) -> str:
    """A tool result that quotes a tool's description (code mode's ``get_tool_schema``)."""

    cut = _RETURNS_IN_JSON.sub("", text) if _intended else text
    if cut != text:
        SHOWN_FIXED["returns suffix"] += 1
    return cut


def _as_intended(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_as_intended(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key == "description" and isinstance(value, str):
            value = _description(value)
            if value is None:
                continue
        out[key] = _as_intended(value)
    return out


class ProgramDidNotFinish(RuntimeError):
    """A program still running after ``TIMEOUT_SECONDS``: it waits for something that never comes."""


@dataclass
class _Recording:
    events: list[tuple[str, Any]] = field(default_factory=list)  # ("render", r) / ("call", c)
    lock: threading.Lock = field(default_factory=threading.Lock)
    synthetic: bool = False
    in_flight: int = 0
    max_in_flight: int = 0
    group: int = 0  # Calls sent while another is in flight share a group.


def _display_model(name: str) -> str:
    """``openai-chat:gpt-6-luna`` as the program wrote it: ``openai/gpt-6-luna``."""

    provider, _, model = name.partition(":")
    return f"{provider.split('-')[0]}/{model}" if model else name


def _sample(schema: dict[str, Any], defs: dict[str, Any] | None = None) -> Any:
    """A value valid against ``schema``: the synthetic answer for an unscripted request."""

    defs = defs if defs is not None else schema.get("$defs", {})
    if "$ref" in schema:
        return _sample(defs[schema["$ref"].split("/")[-1]], defs)
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return _sample(schema[key][0], defs)
    kind = schema.get("type")
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", list(properties))
        return {name: _sample(value, defs) for name, value in properties.items() if name in required}
    if kind == "array":
        return [_sample(schema.get("items", {}), defs)]
    return {"integer": 3, "number": 1.5, "boolean": True, "null": None}.get(kind, "text")


_CONTROL = {"text", "tool", "args", "calls", "fail", "after", "body"}


def _is_control(spec: Any) -> bool:
    return isinstance(spec, dict) and bool(spec) and set(spec) <= _CONTROL and bool(set(spec) & {"text", "tool", "calls", "fail"})


def _answer(spec: Any, info: AgentInfo, recording: _Recording, model: str) -> ModelResponse:
    """The model's response for one scripted answer.

    ``{text: ...}`` answers in text; ``{tool: name, args: {...}}`` calls one of the program's
    tools, and with ``text`` as well says something first; ``{calls: [{tool: ..., args: ...},
    ...]}`` asks for several calls in one answer; ``{fail: 503}`` fails the request
    with that HTTP status and a typical provider error body; anything else is the structured
    answer (a typed value, or a mapping of template fields)."""

    if spec is None:
        recording.synthetic = True
        if info.output_tools:
            tool = info.output_tools[0]
            return ModelResponse(parts=[ToolCallPart(tool.name, _sample(tool.parameters_json_schema))])
        return ModelResponse(parts=[TextPart("A synthetic answer.")])
    if _is_control(spec):
        if "fail" in spec:
            raise ModelHTTPError(int(spec["fail"]), _display_model(model), body=_error_body(spec, model))
        parts: list[Any] = []
        if "text" in spec:
            parts.append(TextPart(str(spec["text"])))
        for call in _calls(spec):
            parts.append(ToolCallPart(call["tool"], call.get("args") or {}))
        return ModelResponse(parts=parts)
    if not info.output_tools:
        return ModelResponse(parts=[TextPart(spec if isinstance(spec, str) else json.dumps(spec))])
    tool = info.output_tools[0]
    properties = list(tool.parameters_json_schema.get("properties", {}))
    # A template's fields travel as themselves; a single field or a typed value takes the bare
    # answer ({"response": value} for a typed ask).
    if isinstance(spec, dict) and spec and set(spec) <= set(properties):
        args = spec
    elif len(properties) == 1:
        args = {properties[0]: spec}
    else:
        args = {"response": spec}
    return ModelResponse(parts=[ToolCallPart(tool.name, args)])


def _calls(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """The tool calls one scripted answer asks for: ``tool`` is one, ``calls`` is several."""

    return [spec] if "tool" in spec else list(spec.get("calls") or [])


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    pieces = []
    for item in content:
        if isinstance(item, str):
            pieces.append(item)
        elif isinstance(item, BinaryContent):
            pieces.append(f"[{item.media_type}, {len(item.data)} bytes]")
        else:
            pieces.append(f"[{type(item).__name__}]")
    return "".join(pieces)


_FENCE = re.compile(r"<pyai:(\w+)>\s*(.*?)\s*</pyai:\1>", re.S)


def _messages(messages: list[Any], output_tools: set[str]) -> list[dict[str, Any]]:
    """The conversation as the model receives it.

    The framework's own output tool shows as the answer it carried, not as a tool. A correction
    keeps every word the model receives; ``by`` names whose words they are when they are not
    Kedi's."""

    out: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    text = _content_text(part.content)
                    if _FENCE.search(text):  # The framework's retry wrapper around a correction.
                        out.append({"role": "correction", "text": text, "by": FRAMEWORK})
                    else:
                        out.append({"role": "user", "text": text})
                elif isinstance(part, ToolReturnPart) and part.tool_name in output_tools:
                    if isinstance(part.content, str) and "did not validate" in part.content:
                        out.append({"role": "correction", "text": part.content})  # Kedi's own.
                    elif isinstance(part.content, str):
                        out.append({"role": "correction", "text": part.content, "by": FRAMEWORK})
                    else:
                        out.append({"role": "correction", "text": json.dumps(part.content, indent=2), "by": FRAMEWORK})
                elif isinstance(part, ToolReturnPart):  # As the model receives it: JSON for values.
                    out.append({"role": "tool", "name": part.tool_name, "text": _result_as_intended(part.model_response_str())})
                elif isinstance(part, RetryPromptPart):
                    out.append({"role": "correction", "text": part.model_response(), "by": FRAMEWORK})
        elif isinstance(message, ModelResponse):
            for part in message.parts:
                if isinstance(part, TextPart):
                    out.append({"role": "model", "text": part.content})
                elif isinstance(part, ToolCallPart):
                    args = part.args if isinstance(part.args, dict) else json.loads(part.args or "{}")
                    if part.tool_name in output_tools:
                        out.append({"role": "model", "text": json.dumps(args.get("response", args))})
                    else:
                        out.append({"role": "tool call", "name": part.tool_name, "text": json.dumps(args)})
    return out


_SOURCE_LINE = re.compile(r'File "<source>", line (\d+)')
_ANY_LINE = re.compile(r"(?<!Python )line (\d+)")


def _error(exc: BaseException) -> dict[str, Any]:
    """The error a reader sees: its type, its message, and the program line it points at."""

    text = str(exc)
    kind = type(exc).__name__
    message = text
    diagnostics = getattr(exc, "diagnostics", None)
    if diagnostics:  # A parse error: Kedi's own diagnostic, with its code and line.
        first = diagnostics[0]
        return {"type": kind, "message": first.message, "line": first.span.start_line, "code": first.code}
    for header in ("Inline Python error:", "Kedi error:"):
        if header in text:
            tail = text.split(header, 1)[1].strip().splitlines()
            named, message = tail[0].strip(), "\n".join(line.strip() for line in tail[1:]).strip()
            if _intended and named == "RuntimeError" and kind != "RuntimeError" and not kind.endswith("ExecutionError"):
                SHOWN_FIXED["error class"] += 1  # The error's own class, as the header should say.
            else:
                kind = named
            break
    lines = _SOURCE_LINE.findall(text) or _ANY_LINE.findall(text)
    return {"type": kind, "message": message, "line": int(lines[-1]) if lines else None}


def _warnings(source: str) -> list[dict[str, Any]]:
    """What Kedi's editor flags in the program, short of an error that stops it."""

    found = []
    for diagnostic in compute_diagnostics(source, None):
        if int(diagnostic.severity or 1) == 1:
            continue  # Errors stop the run; the outcome shows them.
        found.append(
            {"code": str(diagnostic.code or ""), "line": diagnostic.range.start.line + 1, "message": diagnostic.message}
        )
    return found


def _without_for(spec: Any) -> Any:
    """A scripted answer without its ``for`` key."""

    if isinstance(spec, dict) and "for" in spec:
        return {key: value for key, value in spec.items() if key != "for"}
    return spec


def _meant_for(spec: Any, asked: str) -> bool:
    """``for: Paris`` keeps an answer for the request whose latest user text holds that text.
    Requests sent together arrive in any order, so their answers need it to stay paired."""

    return not (isinstance(spec, dict) and "for" in spec) or str(spec["for"]) in asked


def _last_user_text(messages: list[Any]) -> str:
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in reversed(message.parts):
                if isinstance(part, UserPromptPart):
                    return _content_text(part.content)
    return ""


def _fits(spec: Any, info: AgentInfo) -> bool:
    """Whether a scripted answer suits a request: a mapping of fields suits a request whose
    answer has those fields; anything else suits any request."""

    if not isinstance(spec, dict) or not spec or _is_control(spec):
        return True
    if not info.output_tools:
        return False
    return set(spec) <= set(info.output_tools[0].parameters_json_schema.get("properties", {}))


def run(source: str, answers: list[Any] | None = None, *, cwd: str | None = None,
        parallel: bool = False, intended: bool = False) -> dict[str, Any]:
    """Run ``source`` with the scripted ``answers`` and return what happened, as JSON-ready data.

    Programs run statement by statement, so requests arrive in reading order and every build
    is the same. ``parallel`` runs them as ``kedi FILE`` does, with independent statements at
    once: requests are then shown in a fixed order, and the facts record how many were in
    flight together. Each request takes the first unused answer that suits it. ``intended``
    shows known defects of Kedi as they will be once fixed (see ``FIXED_RULES``); the course's
    pages ask for it, and ``kedi-course run FILE`` does not, so it prints what Kedi sends."""

    global _intended
    _intended = intended

    result: dict[str, Any] = {}
    original_stdout = sys.stdout
    worker = threading.Thread(target=lambda: result.update(_run(source, answers, cwd, parallel)), daemon=True)
    worker.start()
    worker.join(TIMEOUT_SECONDS)
    if worker.is_alive():
        sys.stdout = original_stdout  # The stuck run still holds the redirect.
        raise ProgramDidNotFinish(f"the program was still running after {TIMEOUT_SECONDS} s")
    return result


def _run(source: str, answers: list[Any] | None, cwd: str | None, parallel: bool) -> dict[str, Any]:
    recording = _Recording()
    unused = list(answers or [])

    def resolver(name: str) -> FunctionModel:
        def take(messages: list[Any], info: AgentInfo) -> Any:
            asked = _last_user_text(messages)
            with recording.lock:
                found = next((s for s in unused if _meant_for(s, asked) and _fits(_without_for(s), info)), None)
                if found is not None:
                    unused.remove(found)
                spec = _without_for(found)
                if recording.in_flight == 0:
                    recording.group += 1
                recording.events.append(("call", (name, list(messages), info, recording.group, spec)))
                recording.in_flight += 1
                recording.max_in_flight = max(recording.max_in_flight, recording.in_flight)
            return spec

        def done() -> None:
            with recording.lock:
                recording.in_flight -= 1

        def respond(messages: list[Any], info: AgentInfo) -> ModelResponse:
            spec = take(messages, info)
            try:
                if parallel:
                    time.sleep(0.05)  # Long enough for requests sent together to overlap.
                return _answer(spec, info, recording, name)
            finally:
                done()

        async def stream(messages: list[Any], info: AgentInfo) -> Any:
            # A streamed request gets the same scripted answer, in pieces: text word by word,
            # a structured answer as fragments of its JSON. {fail: 503, after: "Once "} sends
            # that text first, then fails.
            spec = take(messages, info)
            try:
                if _is_control(spec) and "fail" in spec and "after" in spec:
                    yield str(spec["after"])
                    raise ModelHTTPError(int(spec["fail"]), _display_model(name), body=_error_body(spec, name))
                response = _answer(spec, info, recording, name)
                for index, part in enumerate(response.parts):
                    if isinstance(part, TextPart):
                        for word in re.findall(r"\S+\s*", part.content) or [part.content]:
                            yield word
                    elif isinstance(part, ToolCallPart):
                        text = part.args if isinstance(part.args, str) else json.dumps(part.args)
                        size = max(1, len(text) // 4)
                        for start in range(0, len(text), size):
                            yield {index: DeltaToolCall(name=part.tool_name if not start else None,
                                                        json_args=text[start:start + size])}
            finally:
                done()

        return FunctionModel(respond, stream_function=stream, model_name=name)

    def rendered(request: Any) -> None:
        with recording.lock:
            recording.events.append(("render", request))

    stdout = io.StringIO()
    outcome: dict[str, Any]
    runtime = None
    with pydantic_model_resolution(resolver), contextlib.redirect_stdout(stdout):
        try:
            with contextlib.chdir(cwd) if cwd else contextlib.nullcontext():
                runtime = compile_program(
                    parse_program(source), **({} if parallel else {"engine": SequentialEngine()})
                )
                with observe_requests(rendered):
                    value = runtime.run_main()
            outcome = {"kind": "value", "value": None if value is None else repr(value)}
        except BaseException as exc:  # noqa: BLE001 - the error is the lab's reveal.
            outcome = {"kind": "error", **_error(exc)}
        finally:
            if runtime is not None:
                with contextlib.suppress(Exception):
                    asyncio.run(runtime.aclose())
    facts = _facts(recording, outcome, stdout.getvalue())
    facts["warnings"] = _warnings(source)
    if parallel:
        # Requests sent together arrive in any order: show each such group in a fixed order,
        # and the groups in the order they went out.
        facts["requests"].sort(key=lambda request: (request["group"], _ID.sub("id", json.dumps(request, sort_keys=True))))
        facts["max_in_flight"] = recording.max_in_flight
    facts = _stable_ids(facts)
    _measure(facts["requests"])
    return facts


def _render_for(renders: list[Any], messages: list[dict[str, Any]]) -> Any:
    """The render a request was sent for: the latest one whose user text it carries. Concurrent
    statements render before either sends, and a parent's next turn follows a child's render,
    so the most recent render is not always the right one."""

    users = [message["text"] for message in messages if message["role"] == "user"]
    for render in reversed(renders):
        if render.user and any(render.user in text for text in users):
            return render
    return renders[-1] if renders else None


def _instruction_parts(parts: list[Any]) -> list[dict[str, str]]:
    """The instruction parts of a request, the artifact contract always a part of its own."""

    out = []
    for part in parts:
        text = str(part.content)
        cut = text.find("<ArtifactInstructions>")
        if _intended and part.identity == "profile.instructions" and cut >= 0:
            SHOWN_FIXED["child artifact part"] += 1
            if text[:cut].strip():
                out.append({"part": part.identity, "text": text[:cut].rstrip()})
            out.append({"part": "artifacts.instructions", "text": text[cut:]})
        else:
            out.append({"part": part.identity, "text": text})
    return out


def _answer_schema(info: AgentInfo, schema: dict[str, Any] | None) -> dict[str, Any] | None:
    """The answer's schema as the model receives it, when Kedi adds fields to the one it
    rendered (``kedi_tool_calls`` in direct mode, a tool capture's arguments in place of the
    field)."""

    if not info.output_tools:
        return None
    delivered = info.output_tools[0].parameters_json_schema
    sent = delivered.get("properties", {})
    rendered = (schema or {}).get("properties", {})
    if set(sent) <= {"response"}:
        return None  # A typed value travels wrapped; the schema is Kedi's as rendered.
    changed = set(sent) != set(rendered) or any(_shape(sent[key]) != _shape(rendered[key]) for key in sent)
    return delivered if changed else None


_SHAPE_KEYS = {"type", "properties", "items", "anyOf", "oneOf", "required", "$ref", "enum", "const"}


def _shape(schema: Any) -> Any:
    """A schema's shape (fields and types), for comparison only. Titles, descriptions and
    constraints are left out: a provider's schema transform moves them around (``maxLength``
    into the description, for one), and that is the framework's lowering, not Kedi's."""

    if isinstance(schema, dict):
        return {key: _shape(value) for key, value in schema.items() if key in _SHAPE_KEYS}
    if isinstance(schema, list):
        return [_shape(item) for item in schema]
    return schema


def _scripted(spec: Any, model: str) -> Any:
    """What came back for a request, as the lab scripted it (None when it was synthetic): the
    model's answer, or the status and body of a failed request. In direct mode an answer is the
    whole answer, ``kedi_tool_calls`` included."""

    if spec is None:
        return None
    if _is_control(spec) and "fail" in spec:
        failed = {"fail": int(spec["fail"]), "body": _error_body(spec, model)}
        return {**failed, "after": spec["after"]} if "after" in spec else failed
    if _is_control(spec):
        answer: dict[str, Any] = {}
        if "text" in spec:
            answer["text"] = spec["text"]
        calls = [{"name": call["tool"], "args": call.get("args") or {}} for call in _calls(spec)]
        if len(calls) == 1:
            answer["tool call"] = calls[0]
        elif calls:
            answer["tool calls"] = calls
        return answer
    return spec


def _facts(recording: _Recording, outcome: dict[str, Any], stdout: str) -> dict[str, Any]:
    requests: list[dict[str, Any]] = []
    renders: list[Any] = []
    for kind, item in recording.events:
        if kind == "render":
            renders.append(item)
            continue
        name, raw_messages, info, group, spec = item
        messages = _messages(raw_messages, {tool.name for tool in info.output_tools})
        render = _render_for(renders, messages)
        schema = render.output_json_schema if render is not None else None
        requests.append(
            {
                "model": _display_model(name),
                "kind": f"{render.prompt_kind}/{render.call_kind}" if render is not None else None,
                "system": _instruction_parts(render.instruction_parts if render is not None else []),
                "messages": messages,
                "tools": [
                    {
                        "name": tool.name,
                        "description": _description(tool.description or "") or "",
                        "parameters": _as_intended(tool.parameters_json_schema),
                    }
                    for tool in info.function_tools
                ],
                "schema": _as_intended(schema),
                "answer_schema": _as_intended(_answer_schema(info, schema)),
                "answer": _scripted(spec, name),
                "group": group,
            }
        )
    return {
        "outcome": outcome,
        "requests": requests,
        "renders": len(renders),
        "stdout": stdout,
        "synthetic": recording.synthetic,
    }


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _blocks(request: dict[str, Any]) -> list[tuple[str, str, int]]:
    """A request as an ordered run of blocks (part, content, characters): what a provider's
    prefix cache compares. Tool definitions and the answer schema come first, then the
    instructions, then the messages in order, so a change early in a request leaves nothing
    after it reusable."""

    size = request["size"]
    answer_schema = request["answer_schema"] or request["schema"]
    head = [
        ("tools", _compact(request["tools"]), size["tools"]),
        ("answer schema", _compact(answer_schema), size["schema"]),
        *(("instructions", part["part"] + "\n" + part["text"], len(part["text"])) for part in request["system"]),
    ]
    return head + [
        ("messages", _compact([message["role"], message.get("name"), message["text"]]), len(message["text"]))
        for message in request["messages"]
    ]


def _measure(requests: list[dict[str, Any]]) -> None:
    """Give every request its size by part, in characters, and what it repeats.

    ``repeat`` names the earlier request to the same model that this one shares the longest
    start with, and the part where the two first differ. Only a difference inside the messages
    gets a count: everything before that message is then identical, word for word. Requests
    sent together cannot repeat one another, so only earlier groups are compared, and a request
    the provider failed left nothing behind to repeat.

    The order (tools and answer schema, instructions, messages) is the providers': Anthropic
    builds its cache as tools, system, messages, and a changed tool definition invalidates all
    of it; OpenAI lists tool names, schemas and ordering among what changes the cached prefix.
    Kedi sends a typed answer's schema as a tool definition, or as the provider's own output
    format."""

    for request in requests:
        answer_schema = request["answer_schema"] or request["schema"]
        sizes = {
            "system": sum(len(part["text"]) for part in request["system"]),
            "tools": sum(len(_compact(tool)) for tool in request["tools"]),
            "schema": len(_compact(answer_schema)) if answer_schema else 0,
            "messages": sum(len(message["text"]) for message in request["messages"]),
        }
        request["size"] = {**sizes, "total": sum(sizes.values())}
    for index, request in enumerate(requests):
        blocks = _blocks(request)
        best: tuple[int, int, int] | None = None  # (characters, shared blocks, earlier index)
        for earlier in range(index):
            other = requests[earlier]
            failed = isinstance(other["answer"], dict) and "fail" in other["answer"]
            if other["model"] != request["model"] or other["group"] == request["group"] or failed:
                continue
            shared = 0
            for mine, theirs in zip(blocks, _blocks(other)):
                if mine[:2] != theirs[:2]:
                    break
                shared += 1
            characters = sum(block[2] for block in blocks[:shared])
            if best is None or (characters, shared) >= best[:2]:
                best = (characters, shared, earlier)
        if best is None:
            request["repeat"] = None
            continue
        characters, shared, earlier = best
        stops = blocks[shared][0] if shared < len(blocks) else "messages"
        repeat: dict[str, Any] = {"of": earlier, "stops": stops}
        if stops == "messages":
            kept = sum(1 for block in blocks[:shared] if block[0] == "messages")
            repeat.update(
                messages=kept,
                chars=characters,
                share=round(characters / request["size"]["total"], 3) if request["size"]["total"] else 0.0,
                whole=shared == len(_blocks(requests[earlier])),
            )
        request["repeat"] = repeat


_ID = re.compile(r"\b(?:[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b")


_TIME = re.compile(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")
_EPOCH = datetime.datetime(2026, 1, 1, 9, 0, tzinfo=datetime.UTC)


def _stable_ids(facts: dict[str, Any]) -> dict[str, Any]:
    """Random ids (subagent runs, task handles) as ``id-1``, ``id-2``, in order of appearance, and
    the run's clock as starting at a fixed moment (an artifact's creation and expiry times keep
    their distance), so every build of a lab is the same."""

    text = json.dumps(facts, sort_keys=True)
    names: dict[str, str] = {}
    text = _ID.sub(lambda found: names.setdefault(found.group(0), f"id-{len(names) + 1}"), text)
    stamps = [datetime.datetime.fromisoformat(found.replace("Z", "+00:00")) for found in _TIME.findall(text)]
    if stamps:
        start = min(stamps)

        def fixed(found: re.Match[str]) -> str:
            moment = datetime.datetime.fromisoformat(found.group(0).replace("Z", "+00:00"))
            minutes = round((moment - start).total_seconds() / 60)
            return (_EPOCH + datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

        text = _TIME.sub(fixed, text)
    return json.loads(text)
