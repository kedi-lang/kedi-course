"""Walk every lab of the built site at 1366 and 360 px; report JS errors and overflow.

Each lab is opened from its tab and stepped to its end with "Show me", so every question, every
run, each lesson's closing lab and the course's results tab are drawn once.

Run after `kedi-course build`: `.venv/bin/python tests/browser_smoke.py` (needs `playwright install chromium-headless-shell`).
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

SITE = Path("site").resolve()
WIDE = """() => {
  const wide = (el) => el.scrollWidth > el.clientWidth + 1;
  return wide(document.documentElement) || [...document.querySelectorAll('.pane, .coach, .bar')].some(wide);
}"""


def drive(page, url):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.goto(url)
    tabs = page.locator(".lab-pick")
    labs = tabs.count()
    steps = 0
    for index in range(labs):
        tabs.nth(index).click()
        for _ in range(40):
            coach = page.locator(".coach")
            if coach.get_attribute("data-asking") == "true":
                page.locator(".btn.alt").click()
            elif page.locator(".coach .tally").count():
                break
            else:
                page.locator(".btn.go").click()
            steps += 1
            if page.evaluate(WIDE):
                errors.append(f"lab {index} step {coach.get_attribute('data-step')}: wider than the screen")
        else:
            errors.append(f"lab {index}: no end after 40 steps")
        if page.locator(".results-pane").count():
            if not page.locator(".results-pane .progress-list li").count():
                errors.append(f"lab {index}: results without the course's lessons")
        elif not page.locator(".rq, .nothing").count():
            errors.append(f"lab {index}: no run on show at its end")
    return labs, steps, errors


# A derived question whose key disagrees with what the page shows of the two runs: the "Still /
# Changed" line, what the program printed, or the message it ended with.
CONTRADICTIONS = """() => {
  const PARTS = ["system", "messages", "schema", "tools"];
  const message = (facts) => (facts.outcome.message || "").replace(/\\bline \\d+/g, "line");
  const out = [];
  for (const lab of KC.data.labs) {
    const qs = KC.questions(lab);
    lab.variants.forEach((v, k) => {
      const q = qs[k][0];
      if (!q || q.kind === "ask") return;
      const sw = KC.swap(lab, v);
      const parts = new Set();
      KC.compare(lab.facts, v.facts).requests.forEach((c) => c.changed.filter((p) => PARTS.includes(p)).forEach((p) => parts.add(p)));
      const quiet = sw.same && (lab.facts.stdout || "") === (v.facts.stdout || "") && message(lab.facts) === message(v.facts);
      if (q.kind === "effect" && ((q.answer === 0) !== (quiet && !parts.size) || (q.answer === 1) !== (quiet && parts.size > 0)))
        out.push(lab.id + " " + v.id + ": effect key " + q.answer + " against " + JSON.stringify(sw.changed));
      if (q.kind === "part" && JSON.stringify(q.answer < PARTS.length ? [PARTS[q.answer]] : []) !== JSON.stringify([...parts]))
        out.push(lab.id + " " + v.id + ": part key " + q.answer + " against " + JSON.stringify([...parts]));
    });
  }
  return out;
}"""


def answering(browser) -> list[str]:
    """Answer one question of each kind, right and wrong, and reload in the middle of a lab."""

    problems = []
    page = browser.new_page(viewport={"width": 1366, "height": 820})
    page.on("pageerror", lambda e: problems.append(str(e)))
    verdict = lambda: page.locator(".fb .lead").inner_text()  # noqa: E731

    def expect(what, got, want):
        if got != want:
            problems.append(f"{what}: {got!r}, expected {want!r}")

    # an order question, put right: move each part up to its place
    page.goto((SITE / "L4/index.html").as_uri())
    page.evaluate("localStorage.clear()")
    page.reload()
    page.locator(".btn.go").click()
    for place, part in enumerate(page.evaluate("KC.data.labs[0].prediction.answer")):
        while page.evaluate("[...document.querySelectorAll('.order li button:first-of-type')].map((b) => b.dataset.key.slice(3))").index(part) > place:
            page.locator(f'[data-key="up:{part}"]').click()
    page.locator(".btn.go").click()
    expect("order, put right", verdict(), "Right.")

    # a number by keyboard, wrong and then kept across a reload
    page.goto((SITE / "L3/index.html").as_uri())
    page.locator(".btn.go").click()
    page.keyboard.press("2")
    page.keyboard.press("Enter")
    expect("number, wrong", verdict(), "Not quite.")
    page.reload()
    expect("step after a reload", page.locator(".coach").get_attribute("data-step"), "1")
    expect("verdict after a reload", verdict(), "Not quite.")
    expect("run on show after a reload", page.locator(".rq").count() > 0, True)

    # a line picked in the program: walk lab 3.2 to its line question
    page.locator('[data-key="lab:L3.2"]').click()
    for _ in range(20):
        if page.locator(".code.picking").count():
            break
        (page.locator(".btn.alt") if page.locator(".coach").get_attribute("data-asking") == "true" else page.locator(".btn.go")).click()
    else:
        problems.append("lab 3.2: no line question")
    line = page.evaluate("KC.questions(KC.data.labs.find((lab) => lab.id === 'L3.2')).flat().find((q) => q.type === 'line').answer")
    page.locator(f'.row[data-n="{line}"]').click()
    page.locator(".btn.go").click()
    expect("line, picked in the program", verdict(), "Right.")

    # a choice, wrong: the reason it is wrong shows under it. Options are drawn in a random order
    # for each reader, so the test picks one by its authored number; the keyboard's 1 picks the
    # option drawn first, whichever it is.
    page.goto((SITE / "L7/index.html").as_uri())
    page.locator(".btn.go").click()
    reasoned = page.evaluate("KC.data.labs[0].prediction.choices.findIndex((c) => c.why)")
    page.locator(f'.coach .opt[data-opt="{reasoned}"]').click()
    page.locator(".btn.go").click()
    expect("choice, wrong", verdict(), "Not quite.")
    expect("why under the wrong choice", page.locator(".opt.is-wrong .why").count(), 1)
    drawn = page.locator(".coach .opt").all_inner_texts()
    page.reload()
    expect("options in the same order after a reload", page.locator(".coach .opt").all_inner_texts(), drawn)
    expect("your pick on the same option after a reload", page.locator(".coach .opt.is-wrong").get_attribute("data-opt"), str(reasoned))
    page.locator(".btn.back").click()
    page.locator(".btn.go").click()
    expect("options in the same order after going back", page.locator(".coach .opt").all_inner_texts(), drawn)

    # the home page goes on where the reader was, and its own lab draws what a lesson draws
    page.locator('[data-key="lab:L7.2"]').click()
    page.goto((SITE / "index.html").as_uri())
    expect("start button", page.locator("#start").inner_text(), "Continue lesson 7")
    expect("start button's link", page.locator("#start").get_attribute("href"), "L7/index.html#L7.2")
    reasoned = page.evaluate("KC.data.sample.prediction.choices.findIndex((c) => c.why)")
    page.locator(f'.try .opt[data-opt="{reasoned}"]').click()   # the choice that carries a reason
    page.locator('.try [data-key="go"]').click()
    expect("home lab, wrong", page.locator(".try .fb .lead").inner_text(), "Not quite.")
    expect("home lab, why under the wrong choice", page.locator(".try .opt.is-wrong .why").count(), 1)
    expect("home lab, short instruction parts open", page.locator(".try .seen details.fold[open]").count(), 1)

    # a change that, like its base, sends nothing and ends the same way changes nothing:
    # lab 5.1, "Convert inside the substitution"
    page.goto((SITE / "L5/index.html").as_uri())
    wrapped = 2 + page.evaluate("KC.data.labs[0].variants.findIndex((v) => v.id === 'wrapped')")
    page.locator(".btn.go").click()
    for _ in range(20):
        if page.locator(".coach").get_attribute("data-step") == str(wrapped):
            break
        (page.locator(".btn.alt") if page.locator(".coach").get_attribute("data-asking") == "true" else page.locator(".btn.go")).click()
    page.locator(".coach .opt").first.click()
    page.locator(".btn.go").click()
    expect("nothing sent, nothing changes", verdict(), "Right.")

    # a closing lab: which change it was, then the part of its request that shows it, clicked
    page.goto((SITE / "L6/index.html").as_uri() + "#L6.R")
    page.locator(".btn.go").click()
    page.locator(f'.coach .opt[data-opt="{page.evaluate("KC.data.reverse.answer")}"]').click()
    page.locator(".btn.go").click()
    expect("closing lab, the change", verdict(), "Right.")
    page.locator(".btn.go").click()
    page.locator('[data-key="part:' + page.evaluate("KC.data.reverse.evidence") + '"]').first.click()
    page.locator(".btn.go").click()
    expect("closing lab, the part that shows it", verdict(), "Right.")

    # a change that asks several questions: each one shows its verdict and its own note at once,
    # and the change's run comes after the last (2.4's chain: two right, then one wrong)
    page.goto((SITE / "L2/index.html").as_uri() + "#L2.4")
    keys = page.evaluate("KC.questions(KC.data.labs.find((lab) => lab.id === 'L2.4'))[0].map((q) => q.answer)")
    page.locator(".btn.go").click()
    page.locator(".btn.alt").click()
    page.locator(".btn.go").click()
    for number in keys[:2]:
        page.keyboard.press(str(number))
        page.keyboard.press("Enter")
        expect("several questions, a verdict at once", verdict(), "Right.")
        expect("several questions, a note of its own", page.locator(".coach .prose").count(), 1)
        expect("several questions, the change's run waits", page.locator(".coach .swap").count(), 0)
        page.locator(".btn.go").click()
    page.reload()
    expect("several questions, a reload goes on at the third", "question 3 of 3" in page.locator(".coach .kicker").first.inner_text(), True)
    expect("several questions, show me on each", page.locator(".btn.alt").inner_text(), "Show me")
    page.locator(f'.coach .opt[data-opt="{(keys[2] + 1) % 3}"]').click()
    page.locator(".btn.go").click()
    expect("several questions, the last verdict", verdict(), "Not quite.")
    expect("several questions, the change's run after the last", page.locator(".coach .swap").count(), 1)
    expect("several questions, counted one by one", page.locator(".bar-end .score").inner_text(), "2 of 3 right")

    # the lesson on your own: a new program asks several questions, each with its verdict at
    # once; its run waits for the last one
    page.goto((SITE / "L11/index.html").as_uri() + "#L11.1")
    keys = page.evaluate("KC.data.labs[0].predictions.map((p) => p.answer)")
    page.locator(".btn.go").click()
    for number in keys[:2]:
        page.keyboard.press(str(number))
        page.keyboard.press("Enter")
        expect("on your own, a verdict at once", verdict(), "Right.")
        expect("on your own, the run waits for the last question", page.locator(".rq").count(), 0)
        page.locator(".btn.go").click()
    page.locator(f'.coach .opt[data-opt="{keys[2]}"]').click()
    page.locator(".btn.go").click()
    expect("on your own, the run after the last question", page.locator(".rq").count() > 0, True)
    expect("on your own, the bar counts as in any lesson", page.locator(".bar-end .score").inner_text(), "3 of 3 right")

    # the course's last tab and the progress page: the two scores, counted apart
    page.locator('[data-key="lab:L11.results"]').click()
    scores = lambda kind: page.locator(f".score-card.{kind} .tally").inner_text().split(": ")[1].split(".")[0]  # noqa: E731
    expect("results, the course's lessons", page.locator(".results-pane .progress-list li").count(), 11)
    expect("results, guided practice", scores("guided"), "7 right, 3 wrong")
    expect("results, on your own", scores("own"), "3 right, 0 wrong")
    page.goto((SITE / "progress.html").as_uri())
    expect("progress, guided practice", scores("guided"), "7 right, 3 wrong")
    expect("progress, on your own", scores("own"), "3 right, 0 wrong")
    page.close()
    return problems


def main() -> int:
    failed = False
    with sync_playwright() as p:
        browser = p.chromium.launch()
        problems = answering(browser)
        print(f"answering: {problems or 'ok'}")
        failed = bool(problems)
        for width, height in ((1366, 820), (360, 740)):
            context = browser.new_context(viewport={"width": width, "height": height}, has_touch=width < 900)
            home = context.new_page()
            home_errors = []
            home.on("pageerror", lambda e: home_errors.append(str(e)))
            home.goto((SITE / "index.html").as_uri())
            lessons = home.locator(".lessons a").count()
            out = home.locator(".home-bar .out a").count()
            # the lab on the page: answer it, and the request opens beside it
            home.locator(".try .opt").first.click()
            home.locator('.try [data-key="go"]').click()
            tried = home.locator(".try .fb").count() and home.locator(".try .seen").count()
            wide = home.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth + 1")
            print(f"{width} home: lessons={lessons} links={out} lab={'ok' if tried else 'no run'} wide={wide} errors={home_errors}")
            failed = failed or bool(home_errors) or not lessons or not out or not tried or wide
            home.goto((SITE / "progress.html").as_uri())
            rows = home.locator(".progress-list li").count()
            wide = home.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth + 1")
            print(f"{width} progress: lessons={rows} wide={wide} errors={home_errors}")
            failed = failed or bool(home_errors) or rows != lessons or wide
            for directory in sorted(SITE.glob("L*"), key=lambda d: int(d.name[1:])):
                page = context.new_page()
                labs, steps, errors = drive(page, (directory / "index.html").as_uri())
                errors += page.evaluate(CONTRADICTIONS)
                page.close()
                print(f"{width} {directory.name}: labs={labs} steps={steps} errors={errors}")
                failed = failed or bool(errors) or not labs
            context.close()
        browser.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
