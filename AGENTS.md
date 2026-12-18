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
web/                       the site's own files: course.js (helpers, derived questions, the page),
                           course.css, fonts/ (with their licence), the logo; copied into site/assets/
                           home.yaml: the home page (header links, the lab that runs on it,
                           the questions and the lab each opens); read by the build
site/                      generated; commit it with the sources
```

## A lesson (`lesson.yaml`)

```yaml
id: L3
number: 3
title: Types are contracts
summary: One sentence for the lesson list (inline markdown).
intro: |
  Markdown paragraphs before the first lab.
labs: [L3.1, L3.2]            # order of the lesson's tabs; `optional: true` marks a lab's tab
reverse:                       # the closing "work backwards" lab (one per lesson)
  lab: L3.1                    # a lab of this lesson
  target: retry                # one of its variant ids; what its run shows (result, and the model of each
                               # request) must differ from every other variant's, and another variant must
                               # send as many requests, end and print as it does, so that only the
                               # requests decide (the build checks both)
  question: Which one change to the base program gave these requests?
  explain: Inline markdown shown after the reader picks.
  evidence_explain: Inline markdown, optional. With it the lab asks a second question, which
                    names the look-alikes and asks which part of the requests rules them out
                    (instructions, messages, schema, tools, the model's answer). It needs one
                    part that differs from every look-alike, or the build fails. Use it where
                    that part is the lesson's point, not in every lesson.
outro: |
  Markdown after the last lab: what the lesson showed, and what comes next.
```

An assessment lesson (`assessment: true`, no `reverse:`) is read on the reader's own: new
programs, each mixing rules from several lessons. Its labs may leave out `variants:` and give
`predict:` as a list of questions about the base program, each with its own `explain`. The
progress page counts it apart from the guided lessons ("On your own"). Every key comes from the
harness, as everywhere else. The course's last lesson ends with a *Results* tab: the whole
course's progress.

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
    ask:                            # optional: the question this change asks, in a prediction's
      kind: number                  # form (choice | number | line), answered from the variant's
      question: How many requests does the program send now?   # own run. Vary the kinds within
      of: requests                  # a lab; `was[...]` reads the base run (`was['size'](0)`).
takeaway: One sentence, the lab's point.
optional: false
```

### Laying out a program
Write the program in paragraphs, as a reader scans it: the settings at the top (`> adapter:`,
`> model:`, `> history:` and the like) are one paragraph, then a blank line. Each block that
spans lines (a procedure, profile, type, Python block, loop, `> if:`/`> else:`, session) has a
blank line before and after it; one-line statements that work together stay together. Parts
that run as one stay together too: `> loop` with its `> map:`, tasks started side by side. Never
put a blank line inside a block: a blank line ends a template block, so it would change the
program. Edits whose `find` crosses a blank line include it (`"...\n\n>> ..."`).

### Prediction kinds
- **choice**: 2 to 4 choices, each with a `when` predicate. Exactly one must be true of the base
  run, or the build fails.
  The page draws choices in a random order for each reader, so no choice may refer to another by
  its place ("the first one", "the above"), and the order you write them in gives nothing away.
- **number**: `of:` an expression giving a whole number, e.g. `requests` or `len(system(0))`.
- **order**: `of:` an expression giving a list, e.g. `system(0)`; optional `labels:` maps
  items to the words shown. The reader puts the items in order.
- **line**: the base run must fail at a line; the reader picks the line in the program.

A variant asks one question. With `ask:` it is the one you wrote; `ask:` can also be a list,
asked in turn. Every question shows its verdict, the right answer and a note at once, so each
question of a list carries its own `explain` (the last may leave it out: the change's own
explanation follows it). Write each note so that it does not answer the next question. Only the
change's run waits for the last answer, because the run answers them all. Without `ask:`, the
page derives one question from the facts (how many requests now, how the run ends, which part of the request changed,
which line stops it, how many warnings), never the same kind twice running. Write `ask:`
wherever the change has a better question than those.

### Scripted answers
One entry per model request, in order:
- a scalar or list is a typed answer (`3`, `three`, `[a, b]`);
- a mapping of field names is a template's or record's answer (`{director: ..., year: 2001}`);
- `{text: "..."}` is a plain text answer;
- `{tool: lookup, args: {city: Paris}}` calls one of the program's tools (agent mode); add
  `text: "..."` to say something before the call (`Stream[Commentary]`);
- `{calls: [{tool: lookup, args: {...}}, {tool: lookup, args: {...}}]}` asks for several calls in
  one answer;
- `{fail: 503}` fails that request with an HTTP status (fallbacks, retries) and a typical error
  body for that provider, so the failure reads as it would in a real run; `body: {...}` scripts
  another;
  `{fail: 503, after: "Once "}` on a streamed request sends that text first, then fails (on a
  request that does not stream it simply fails).

Script every request a lab sends: the build refuses a lab whose run goes past its script.

How answers meet requests:
- Programs run statement by statement (Kedi's sequential engine), so requests arrive in reading
  order and every build is identical. Each request takes the **first unused answer that fits
  it**: a field mapping fits only a request whose answer has those fields; anything else fits
  any request.
- A lab about concurrency sets `parallel: true`: the program then runs as `kedi FILE` runs it,
  independent statements at once; the fact `max_in_flight` says how many requests overlapped.
  Requests are shown in a fixed order, so never assert on which one came first.
  Requests sent together take their answers in any order: when their answers differ, give each
  one `for: <text>` (`{for: Paris, river: the Seine}`), and it goes to the request whose
  latest user text holds that text.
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
Python error, ...), `error_line` (the program line), `error_code`, `estimate` (the tokens Kedi
estimated for a request it refused to send, else None), `stdout`, `models` (the model
id of each request), `warnings` (codes of Kedi's editor warnings for the program, e.g.
`K-DIRECT-TOOL-RESULT`; the page shows them in the program once the run is on show), `max_in_flight` (labs with
`parallel: true` only), `users()` (every user message text, all requests, in order), and per
request `i`: `user(i)` (last user message text), `messages(i)` (role, text; roles are user,
model, tool call, tool, correction), `system(i)` (instruction part ids), `system_text(i)`,
`schema(i)` (the answer's schema as the model receives it, dict or None: in direct mode a raw
ask's type, unless it is a record, wrapped in one `response` property; `kedi_tool_calls`
beside the fields for a direct-mode `> use:` tool), `schema_text(i)`,
`tools(i)` (tool names), `tool_text(i, name)` (its description), `tool_schema(i, name)` (its
parameters), `size(i)` (the request's size in characters; `size(i, 'system')`, `'tools'`,
`'schema'`, `'messages'` for one part), `sent` (the run's total), `kept(i)` (how many characters
of request `i` repeat an earlier request to the same model word for word, from its start),
`stops(i)` (the part where the two first differ: `'tools'`, `'answer schema'`, `'instructions'`
or `'messages'`; None when no earlier request went to that model), `continues(i)` (the index
of the earlier request that request `i` starts with in full, else None). In a variant, `was`
holds the base run's facts (`was['requests']`, `was['size'](0)`). Plus `len`, `any`, `all`, `sorted`, `range`, `list`, `set`, `str`, `min`, `max`, `sum`;
comprehensions see every fact.

What the build does for you:
- Each request is shown with the render it was sent for (matched by its user text), so
  concurrent statements and a parent's turn after a child show the right instructions.
- Random ids (subagent run ids, task handles) become `id-1`, `id-2`, and the run's clock starts
  at a fixed moment (an artifact's creation and expiry times), so labs that show them stay
  deterministic.
- Every request is measured: its size by part, and the start it shares with an earlier request
  to the same model. Tools and the answer schema count as coming first, then the instructions,
  then the messages, which is the order a provider's prefix cache compares them in (Anthropic:
  tools, system, messages, and a changed tool definition invalidates all of it; OpenAI: tool
  names, schemas and ordering change the cached prefix). A failed request is not compared. The page
  calls the shared start the prefix kept, and never calls it a cache hit: no provider is asked.
- A correction shows every word the model receives. Where the words are the framework's (an
  agent's validation errors), the page says so beside the role, outside the text.
- A program still running after 30 s fails the lab with a clear error (a session loop nobody
  closes, for example).
- Each request also shows the model's answer as the lab scripts it, and tool results as the
  JSON the model receives.
- In a `parallel: true` lab, only requests that were in flight together are put in a fixed
  order; the rest keep the order they went out in.
- Two runs that fail with the same error at the same statement count as the same result, even
  if lines above moved it; editor warnings appear only after the reveal.
- `kedi-course check` prints how each variant's result compares with the base's (same,
  different, fails) and the editor warnings of each run.
- Labels, titles, choice texts and order labels are inline markdown, escaped: quote `<x>` and
  `<<x>>` freely inside backticks; use double backticks for code that contains a backtick.

## Rules (each one comes from a probe of Kedi)
1. **Name the mode in every program**: `> adapter: pydantic` (direct) or `> agent: pydantic`.
2. **Use `provider/model` ids only** (`openai/gpt-6-luna`, `anthropic/claude-sonnet-5-5`). Never
   `> model: test`.
3. **Assert only on text Kedi owns**: `<TemplateInstructions>`, the user text, instruction part
   ids, schemas, Kedi's error messages. The framework's own words (an agent's validation
   errors, `final_result`) are shown as the model receives them, and never asserted on or
   quoted in prose.
4. **Deterministic reveals only**: no elapsed time, no call order, no counts of a run cut short.
5. **One change per variant.** If a variant needs two edits to make one idea work (a new
   line and its use), that is fine; two ideas are not.
6. **Teach the intended behaviour, never a known defect** (kedi-lang/kedi#383). No question,
   variant, explanation, takeaway or assertion may rest on one: no message wording that is
   wrong today, no count of what ran before a refusal that should have been static. Drop or
   redesign a variant whose result is the defect. Defect text that would show in every request
   is shown on the course's pages as it will be once fixed (`kedi-course run FILE` still
   prints what Kedi sends), by the rules in `harness.py` (`FIXED_RULES`; none since Kedi
   0.2.5 fixed the four it held). A full build fails on a rule that no longer finds anything,
   so remove a rule when Kedi fixes its defect.
7. **Quote YAML strings that contain `: `** (`label: "Add `> retries: 1`"`), or the file will
   not parse.
8. **Say what the run shows about models, in Kedi's terms.** A lab is about Kedi, and what Kedi
   does is how agents work: who wrote each part of a request, how large it is, what repeats
   from an earlier request and where that stops, who ran a call, what cost one more request,
   what the model never saw. When a lab shows one of these, its explanation or takeaway says so
   in a plain sentence. No separate "agent engineering" sections.
9. **Prose**: plain, specific, active voice, sentence case. Explain *why* Kedi does it. No
   em dashes in prose. Inline code with backticks.

## Credits
The predict-then-reveal pattern and the "change one thing" method follow Pydantic's AI
harness engineering course (MIT, © Pydantic Services Inc.); the code and prose here are our
own. See NOTICE.
