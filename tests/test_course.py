"""The course builds, its site matches the sources, and the harness reports what Kedi sends."""

from kedi_course.build import build
from kedi_course.harness import run

FILM = """> adapter: pydantic
> model: openai/gpt-6-luna
>> Spirited Away was directed by [director: str] and released in [year: int].
= `(director, year)`
"""


def test_site_matches_a_fresh_build() -> None:
    assert build(check=True) == 0


def test_one_template_is_one_request_with_kedi_instructions() -> None:
    facts = run(FILM, [{"director": "Hayao Miyazaki", "year": 2001}])
    assert facts["outcome"] == {"kind": "value", "value": "('Hayao Miyazaki', 2001)"}
    (request,) = facts["requests"]
    assert request["model"] == "openai/gpt-6-luna"
    assert [part["part"] for part in request["system"]] == ["template.instructions"]
    assert request["messages"][0]["text"].startswith("Fields to be substituted")
    assert not facts["synthetic"]


def test_an_unscripted_request_is_marked_synthetic() -> None:
    assert run(FILM)["synthetic"]


def test_a_parse_error_reports_its_line_and_code() -> None:
    facts = run(FILM.replace(" and released in [year: int].", ".\n<director> released it in [year: int]."))
    assert facts["requests"] == []
    assert facts["outcome"]["type"] == "KediParseError"
    assert facts["outcome"]["line"] == 4
    assert facts["outcome"]["code"].startswith("K-")


import pytest

from kedi_course.build import LabError, build_lab

LAB = """id: T.1
title: A test lab
base: |
  > adapter: pydantic
  > model: openai/gpt-6-luna
  [count: int] << How many sides has a triangle?
  = `count`
answers: [3]
predict:
  kind: choice
  question: How many requests?
  choices:
    - {text: One., when: "requests == 1"}
    - {text: Two., when: "requests == 2"}
variants:
  - id: retry
    label: Add retries
    edits: [{find: "> model: openai/gpt-6-luna\\n", replace: "> model: openai/gpt-6-luna\\n> retries: 1\\n"}]
    answers: [three, 3]
    explain: The first answer does not fit, so Kedi asks again.
  - id: same
    label: Ask the same thing
    edits: [{find: "How many sides", replace: "How many sides"}]
    explain: Nothing changes.
"""


def _lab(tmp_path, text):
    path = tmp_path / "T.1.yaml"
    path.write_text(text)
    return path


def test_a_lab_derives_its_answers_from_the_run(tmp_path) -> None:
    good = LAB.replace('edits: [{find: "How many sides", replace: "How many sides"}]',
                       'edits: [{find: "[count: int]", replace: "[count: int | str]"}]')
    lab = build_lab(_lab(tmp_path, good))
    assert lab["prediction"]["answer"] == 0
    retry, other = lab["variants"]
    assert retry["guess"] == "different" and len(retry["facts"]["requests"]) == 2
    assert retry["diff"]["spot"] == 1  # the model line its edit anchors on, counted from 0


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (('when: "requests == 2"', 'when: "requests >= 1"'), "exactly one choice"),
        (('edits: [{find: "How many sides", replace: "How many sides"}]',
          'edits: [{find: "How many sides", replace: "How many sides"}]'), "changes the program, or the model"),
        (('find: "> model: openai/gpt-6-luna\\n", ', 'find: "> model: nowhere\\n", '), "exactly once"),
    ],
)
def test_a_lab_that_cannot_be_true_does_not_build(tmp_path, change, message) -> None:
    with pytest.raises(LabError, match=message):
        build_lab(_lab(tmp_path, LAB.replace(*change)))
