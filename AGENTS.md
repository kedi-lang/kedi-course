# Writing the Kedi course

The course teaches Kedi by showing what a program sends to the model. Every lab is a small
program, one prediction, and two to five one-change variants. Kedi itself computes every
result offline with a scripted model, at build time. **Nothing a reader is graded against is
typed by hand.** You write programs, scripted answers, questions, predicates and prose; the
build derives the counts, schemas, errors, answers and diffs.

## Commands

```console
uv sync                       # Kedi from PyPI (see pyproject.toml), the course package
.venv/bin/kedi-course check L3   # build one lesson in memory; never touches site/
.venv/bin/kedi-course build      # run every lab and write site/
.venv/bin/kedi-course build --check   # fail if site/ is stale
.venv/bin/kedi-course run FILE   # run any Kedi file offline and print what the model sees
```

When several people (or agents) write lessons at once, each runs `check` on their own lesson.
Only one final `build` writes `site/`.

## Layout

```text
lessons/L<n>/lesson.yaml   the lesson: title, summary, intro, lab order, reverse lab, outro
lessons/L<n>/L<n>.<k>.yaml one lab
src/kedi_course/           harness (runs programs), build (labs to pages), cli
web/                       course.js, course.css, home.md (copied into site/)
site/                      generated; commit it with the sources
research/                  the research the labs come from (BRIEF.md, probes/)
```

## A lesson (`lesson.yaml`)

```yaml
id: L3
number: 3
title: Types are contracts
summary: One sentence for the lesson list (inline markdown).
intro: |
  Markdown paragraphs before the first lab.
labs: [L3.1, L3.2]            # order on the page; a lab with `optional: true` goes in a fold
reverse:                       # the closing "work backwards" lab (one per lesson)
  lab: L3.1                    # a lab of this lesson
  target: retry                # one of its variant ids; its result must differ from every other variant's
  question: Which one change to the base program gave these requests?
  explain: Inline markdown shown after the reader picks.
outro: |
  Markdown after the last lab: what the lesson showed, and what comes next.
```

## A lab (`L3.1.yaml`)

```yaml
id: L3.1
title: The answer does not fit
intro: |
  Markdown: set up the program in two or three sentences. Do not give the answer away.
base: |
  > adapter: pydantic
  > model: openai/gpt-6-luna
  [count: int] << How many sides has a triangle?
  = `count`
answers:                       # the model's answers, one per model request, in order
  - three
predict:
  kind: choice                 # choice | number | order | line
  question: What happens in direct mode?
  choices:
    - text: It retries silently and returns 3.
      when: "requests == 2 and ok"            # a predicate over the base run's facts
    - text: The statement fails after one request.
      when: "requests == 1 and not ok"
      why: Optional, shown under the choice after the reveal.
  explain: Inline markdown shown after the reveal.
assert:                        # facts the base run must have; the build fails otherwise
  - "error_type == 'DirectRetriesExhausted'"
variants:                      # 2 to 5, each exactly ONE change to the base
  - id: retry
    label: Add `> retries: 1`      # what the change is, as the reader would say it
    edits:                          # exact substring replacements, applied to the base;
                                    # the line where the first `find` begins is the one the
                                    # reader clicks, so anchor it on the line the change is about
      - find: "> model: openai/gpt-6-luna\n"
        replace: "> model: openai/gpt-6-luna\n> retries: 1\n"
    answers: [three, 3]             # optional; defaults to the lab's answers. A variant with
                                    # answers and no edits changes only what the model does
                                    # ("what if the provider answers 401?"); the page says so
    explain: Inline markdown shown after the reader sees the change.
    assert: ["requests == 2", "value == '3'"]
takeaway: One sentence, the lab's point.
optional: false
```

### Prediction kinds
- **choice**: 2 to 4 choices, each with a `when` predicate. Exactly one must be true of the base
  run, or the build fails.
- **number**: `of:` an expression giving a whole number, e.g. `requests` or `len(system(0))`.
- **order**: `of:` an expression giving a list, e.g. `system(0)`; optional `labels:` maps
  items to the words shown. The reader puts the items in order.
- **line**: the base run must fail at a line; the reader picks the line in the program.

Each variant also gets a one-tap guess (same result, different result, fails before sending),
graded from the facts. You do not write that answer.

### Scripted answers
One entry per model request, in order:
- a scalar or list is a typed answer (`3`, `three`, `[a, b]`);
- a mapping of field names is a template's or record's answer (`{director: ..., year: 2001}`);
- `{text: "..."}` is a plain text answer;
- `{tool: lookup, args: {city: Paris}}` calls one of the program's tools (agent mode); add
  `text: "..."` to say something before the call (`Stream[Commentary]`);
- `{fail: 503}` fails that request with an HTTP status (fallbacks, retries);
  `{fail: 503, after: "Once "}` on a streamed request sends that text first, then fails (on a
  request that does not stream it simply fails).

A request past the script gets a schema-valid synthetic answer, and the page says so. Script
every request a lab shows.

How answers meet requests:
- Programs run statement by statement (Kedi's sequential engine), so requests arrive in reading
  order and every build is identical. Each request takes the **first unused answer that fits
  it**: a field mapping fits only a request whose answer has those fields; anything else fits
  any request.
- A lab about concurrency sets `parallel: true`: the program then runs as `kedi FILE` runs it,
  independent statements at once; the fact `max_in_flight` says how many requests overlapped.
  Requests are shown in a fixed order, so never assert on which one came first.
- A streamed request (`Stream[str]`, `Stream[Report]`, ...) gets the same scripted answer in
  pieces: text word by word, a structured answer as fragments of its JSON.
- `{fail: 503}` is one failed request. Kedi retries a 503 twice on the same model by default
  (`request_retries`), then moves to `> fallback:`; script one `{fail: ...}` per request that
  should fail (e.g. three fails, then the fallback's answer). A 401 is not retried.
- Files a program reads (`image("cat.png")`, documents) sit next to the lab's YAML in the lesson
  directory; programs run there. Keep them tiny (an image of a few hundred bytes).

### Facts available to `when`, `of` and `assert`
`requests` (count at the model), `renders`, `ok`, `value` (repr string), `error` (message),
`error_type` (as the reader's terminal shows it: `KediParseError`, `TypeError` for an inline
Python error, ...), `error_line` (the program line), `error_code`, `stdout`, `models` (the model
id of each request), `warnings` (codes of Kedi's editor warnings for the program, e.g.
`K-DIRECT-TOOL-RESULT`; the page shows them under the program), `max_in_flight` (labs with
`parallel: true` only), `users()` (every user message text, all requests, in order), and per
request `i`: `user(i)` (last user message text), `messages(i)` (role, text; roles are user,
model, tool call, tool, correction), `system(i)` (instruction part ids), `system_text(i)`,
`schema(i)` (Kedi's answer schema, dict or None), `schema_text(i)`, `answer_schema(i)` /
`answer_schema_text(i)` (the answer's schema as the model receives it, only when Kedi adds
fields to it, such as `kedi_tool_calls` for a direct-mode `> use:` tool; else None),
`tools(i)` (tool names), `tool_text(i, name)` (its description), `tool_schema(i, name)` (its
parameters). Plus `len`, `any`, `all`, `sorted`, `range`, `list`, `set`, `str`, `min`, `max`;
comprehensions see every fact.

What the build does for you:
- Each request is shown with the render it was sent for (matched by its user text), so
  concurrent statements and a parent's turn after a child show the right instructions.
- Random ids (subagent run ids, task handles) become `id-1`, `id-2`, so labs that show them
  stay deterministic.
- A program still running after 30 s fails the lab with a clear error (a session loop nobody
  closes, for example).
- Each request also shows the model's answer as the lab scripts it, and tool results as the
  JSON the model receives.
- In a `parallel: true` lab, only requests that were in flight together are put in a fixed
  order; the rest keep the order they went out in.
- Two runs that fail with the same error at the same statement count as the same result, even
  if lines above moved it; editor warnings appear only after the reveal.
- `kedi-course check` prints each variant's guess (and any other accepted guess) and the
  editor warnings of each run.
- Labels, titles, choice texts and order labels are inline markdown, escaped: quote `<x>` and
  `<<x>>` freely inside backticks; use double backticks for code that contains a backtick.

## Rules (each one comes from a probe; see research/BRIEF.md §4.1)
1. **Name the mode in every program**: `> adapter: pydantic` (direct) or `> agent: pydantic`.
2. **Use `provider/model` ids only** (`openai/gpt-6-luna`, `anthropic/claude-sonnet-5-5`). Never
   `> model: test`.
3. **Assert only on text Kedi owns**: `<TemplateInstructions>`, the user text, instruction part
   ids, schemas, Kedi's error messages. Never on the framework's framing (`final_result`, tool
   return wording).
4. **Deterministic reveals only**: no elapsed time, no call order, no counts of a run cut short.
5. **One change per variant.** If a variant needs two edits to make one idea work (a new
   line and its use), that is fine; two ideas are not.
6. **Do not quote known defects** (research/BRIEF.md §7, U1-U16) in prose or assertions, e.g.
   the `~Type` stub description.
7. **Quote YAML strings that contain `: `** (`label: "Add `> retries: 1`"`), or the file will
   not parse.
8. **Prose**: plain, specific, active voice, sentence case. Explain *why* Kedi does it. No
   em dashes in prose. Inline code with backticks.

## Credits
The predict-then-reveal pattern and the "change one thing" method follow Pydantic's AI
harness engineering course (MIT, © Pydantic Services Inc.); the code and prose here are our
own. See NOTICE.
