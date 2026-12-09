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
answer, and the result says so.
"""

from __future__ import annotations

import asyncio
import contextlib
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
FRAMEWORK_NOTICE = "(the framework's own retry notice; its wording is not Kedi's)"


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


_CONTROL = {"text", "tool", "args", "fail", "after"}


def _is_control(spec: Any) -> bool:
    return isinstance(spec, dict) and bool(spec) and set(spec) <= _CONTROL and bool(set(spec) & {"text", "tool", "fail"})


def _answer(spec: Any, info: AgentInfo, recording: _Recording, model: str) -> ModelResponse:
    """The model's response for one scripted answer.

    ``{text: ...}`` answers in text; ``{tool: name, args: {...}}`` calls one of the program's
    tools, and with ``text`` as well says something first; ``{fail: 503}`` fails the request
    with that HTTP status; anything else is the structured answer (a typed value, or a mapping
    of template fields)."""

    if spec is None:
        recording.synthetic = True
        if info.output_tools:
            tool = info.output_tools[0]
            return ModelResponse(parts=[ToolCallPart(tool.name, _sample(tool.parameters_json_schema))])
        return ModelResponse(parts=[TextPart("A synthetic answer.")])
    if _is_control(spec):
        if "fail" in spec:
            raise ModelHTTPError(int(spec["fail"]), _display_model(model), body=None)
        parts: list[Any] = []
        if "text" in spec:
            parts.append(TextPart(str(spec["text"])))
        if "tool" in spec:
            parts.append(ToolCallPart(spec["tool"], spec.get("args") or {}))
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
    """The conversation as the model receives it, in Kedi's terms.

    The framework's own output tool shows as the answer it carried, not as a tool. Where the
    framework wraps a retry in its own words, the panel shows Kedi's text inside the wrapper, or
    a neutral notice when none of the words are Kedi's."""

    out: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    text = _content_text(part.content)
                    fenced = _FENCE.search(text)
                    if fenced:
                        out.append({"role": "correction", "text": fenced.group(2), "wrapped": True})
                    else:
                        out.append({"role": "user", "text": text})
                elif isinstance(part, ToolReturnPart) and part.tool_name in output_tools:
                    if "did not validate" in str(part.content):  # Kedi's own correction.
                        out.append({"role": "correction", "text": str(part.content)})
                    else:
                        out.append({"role": "correction", "text": FRAMEWORK_NOTICE})
                elif isinstance(part, ToolReturnPart):  # As the model receives it: JSON for values.
                    out.append({"role": "tool", "name": part.tool_name, "text": part.model_response_str()})
                elif isinstance(part, RetryPromptPart):
                    text = part.content if isinstance(part.content, str) else FRAMEWORK_NOTICE
                    out.append({"role": "correction", "text": text})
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
            kind, message = tail[0].strip(), "\n".join(line.strip() for line in tail[1:]).strip()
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


def _fits(spec: Any, info: AgentInfo) -> bool:
    """Whether a scripted answer suits a request: a mapping of fields suits a request whose
    answer has those fields; anything else suits any request."""

    if not isinstance(spec, dict) or not spec or _is_control(spec):
        return True
    if not info.output_tools:
        return False
    return set(spec) <= set(info.output_tools[0].parameters_json_schema.get("properties", {}))


def run(source: str, answers: list[Any] | None = None, *, cwd: str | None = None,
        parallel: bool = False) -> dict[str, Any]:
    """Run ``source`` with the scripted ``answers`` and return what happened, as JSON-ready data.

    Programs run statement by statement, so requests arrive in reading order and every build
    is the same. ``parallel`` runs them as ``kedi FILE`` does, with independent statements at
    once: requests are then shown in a fixed order, and the facts record how many were in
    flight together. Each request takes the first unused answer that suits it."""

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
            with recording.lock:
                spec = next((s for s in unused if _fits(s, info)), None)
                if spec is not None:
                    unused.remove(spec)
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
                    raise ModelHTTPError(int(spec["fail"]), _display_model(name), body=None)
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
    for request in facts["requests"]:
        del request["group"]
    return _stable_ids(facts)


def _render_for(renders: list[Any], messages: list[dict[str, Any]]) -> Any:
    """The render a request was sent for: the latest one whose user text it carries. Concurrent
    statements render before either sends, and a parent's next turn follows a child's render,
    so the most recent render is not always the right one."""

    users = [message["text"] for message in messages if message["role"] == "user"]
    for render in reversed(renders):
        if render.user and any(render.user in text for text in users):
            return render
    return renders[-1] if renders else None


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


def _scripted(spec: Any, info: AgentInfo) -> Any:
    """What the model answered, as the lab scripted it (None when it failed or was synthetic).
    In direct mode this is the whole answer, ``kedi_tool_calls`` included."""

    if spec is None or (_is_control(spec) and "fail" in spec):
        return None
    if _is_control(spec):
        answer: dict[str, Any] = {}
        if "text" in spec:
            answer["text"] = spec["text"]
        if "tool" in spec:
            answer["tool call"] = {"name": spec["tool"], "args": spec.get("args") or {}}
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
                "system": [
                    {"part": part.identity, "text": str(part.content)}
                    for part in (render.instruction_parts if render is not None else [])
                ],
                "messages": messages,
                "tools": [
                    {"name": tool.name, "description": tool.description or "", "parameters": tool.parameters_json_schema}
                    for tool in info.function_tools
                ],
                "schema": schema,
                "answer_schema": _answer_schema(info, schema),
                "answer": _scripted(spec, info),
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


_ID = re.compile(r"\b(?:[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b")


def _stable_ids(facts: dict[str, Any]) -> dict[str, Any]:
    """Random ids (subagent runs, task handles) as ``id-1``, ``id-2``, in order of appearance, so
    every build of a lab is the same."""

    text = json.dumps(facts, sort_keys=True)
    names: dict[str, str] = {}
    text = _ID.sub(lambda found: names.setdefault(found.group(0), f"id-{len(names) + 1}"), text)
    return json.loads(text)
