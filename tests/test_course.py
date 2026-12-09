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
