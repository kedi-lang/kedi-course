"""``kedi-course build [--check]`` and ``kedi-course run FILE``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .harness import run


def _panel(facts: dict) -> str:
    """What the model saw, as text: the same panel the pages show."""

    lines = []
    for index, request in enumerate(facts["requests"], 1):
        lines.append(f"── Request {index} · {request['model']} · {request['kind']}")
        for part in request["system"]:
            lines.append(f"  system part {part['part']} ({len(part['text'])} characters)")
        for message in request["messages"]:
            name = f" {message['name']}" if message.get("name") else ""
            text = message["text"].replace("\n", "\n      ")
            lines.append(f"  {message['role']}{name}: {text}")
        for tool in request["tools"]:
            lines.append(f"  tool offered: {tool['name']}: {tool['description']}")
        if request["schema"] is not None:
            lines.append(f"  output schema: {json.dumps(request['schema'])}")
        if request["answer_schema"] is not None:
            lines.append(f"  the answer as sent: {json.dumps(request['answer_schema'])}")
        if request["answer"] is not None:
            lines.append(f"  its answer (scripted): {json.dumps(request['answer'])}")
    outcome = facts["outcome"]
    if not facts["requests"]:
        lines.append("── Nothing was sent to a model.")
    if facts["stdout"]:
        lines.append("── Printed:\n" + facts["stdout"].rstrip())
    if outcome["kind"] == "value":
        lines.append(f"── Value: {outcome['value']}")
    else:
        where = f" (line {outcome['line']})" if outcome.get("line") else ""
        lines.append(f"── {outcome['type']}{where}: {outcome['message']}")
    for warning in facts["warnings"]:
        lines.append(f"── Editor warning, line {warning['line']} ({warning['code']}): {warning['message']}")
    if facts.get("max_in_flight") is not None:
        lines.append(f"── At most {facts['max_in_flight']} request(s) in flight at once.")
    if facts["synthetic"]:
        lines.append("── Some answers were synthetic: schema-valid placeholders, not a model's words.")
    lines.append(f"── {len(facts['requests'])} model request(s).")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kedi-course")
    commands = parser.add_subparsers(dest="command", required=True)
    build_cmd = commands.add_parser("build", help="run every lab and write site/")
    build_cmd.add_argument("--check", action="store_true", help="fail if site/ is stale")
    check_cmd = commands.add_parser("check", help="build one lesson's labs without writing site/")
    check_cmd.add_argument("lesson", help="a lesson id, such as L3")
    run_cmd = commands.add_parser("run", help="run a Kedi file offline and show what the model sees")
    run_cmd.add_argument("file", type=Path)
    run_cmd.add_argument("--answers", help="the model's answers in order, as a JSON list")
    run_cmd.add_argument("--parallel", action="store_true", help="run independent statements at once, as kedi FILE does")
    args = parser.parse_args(argv)
    if args.command == "build":
        from .build import LabError, build

        try:
            return build(check=args.check)
        except LabError as exc:
            print(f"lab error: {exc}", file=sys.stderr)
            return 2
    if args.command == "check":
        from .build import ROOT, LabError, build_lesson

        try:
            lesson = build_lesson(ROOT / "lessons" / args.lesson)
        except LabError as exc:
            print(f"lab error: {exc}", file=sys.stderr)
            return 2
        for lab in lesson["labs"]:
            guesses = ", ".join(
                f"{v['id']}={'/'.join([v['guess'], *v['also']])}"
                + (f" [warns {','.join(w['code'] for w in v['facts']['warnings'])}]" if v["facts"]["warnings"] else "")
                for v in lab["variants"]
            )
            warns = ",".join(w["code"] for w in lab["facts"]["warnings"])
            print(f"{lab['id']}: prediction answer {lab['prediction']['answer']!r}"
                  f"{f' [base warns {warns}]' if warns else ''}; variants {guesses}")
        print(f"{lesson['id']} builds: {len(lesson['labs'])} labs")
        return 0
    answers = json.loads(args.answers) if args.answers else None
    print(_panel(run(args.file.read_text(), answers, cwd=str(args.file.resolve().parent), parallel=args.parallel)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
