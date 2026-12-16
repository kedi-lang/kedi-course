/* The Kedi course. One file, three parts: helpers that read the course data and compare two
   runs; the question a change asks when its lab wrote none; and the page itself. */
(function () {
  "use strict";

  const KC = (window.KC = {});
  const payload = document.getElementById("course-data");
  KC.data = JSON.parse(payload.textContent);   // a lesson, or the home page's sample lab

  // ---- what the reader's browser keeps: the theme, and each lesson's answers
  KC.load = function (key) {
    try { return JSON.parse(localStorage.getItem("kedi-course:" + key)); } catch (error) { return null; }
  };
  KC.save = function (key, value) {
    try { localStorage.setItem("kedi-course:" + key, JSON.stringify(value)); } catch (error) { /* private mode: nothing is kept */ }
  };

  // ---- theme: ?theme=dark|light wins, then the reader's last choice, then the system setting
  const root = document.documentElement;
  const asked = new URLSearchParams(location.search).get("theme");
  root.dataset.theme = asked || KC.load("theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  KC.toggleTheme = function () {
    root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
    KC.save("theme", root.dataset.theme);
    return root.dataset.theme;
  };

  // ---- DOM
  KC.h = function (tag, attrs, ...kids) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "html") node.innerHTML = value; // HTML the course build wrote, already escaped
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return node;
  };
  KC.plain = function (html) {
    const box = document.createElement("div");
    box.innerHTML = html;
    return box.textContent;
  };

  KC.letter = (index) => "ABCDEFGH"[index];

  // ---- text
  const compact = function (value) {
    if (Array.isArray(value)) return "[" + value.map(compact).join(", ") + "]";
    if (value && typeof value === "object") {
      return "{" + Object.entries(value).map(([k, v]) => JSON.stringify(k) + ": " + compact(v)).join(", ") + "}";
    }
    return JSON.stringify(value);
  };
  KC.json = function (value, width) {
    const line = compact(value);
    return line.length <= (width || 64) ? line : JSON.stringify(value, null, 2);
  };
  KC.pretty = function (text) {
    if (!/^\s*[[{]/.test(text)) return text;
    try {
      return KC.json(JSON.parse(text), 48);
    } catch (error) {
      return text;
    }
  };
  KC.count = (n, word) => n + " " + word + (n === 1 ? "" : "s");

  // ---- progress, counted from the answers the reader's browser kept. A question ends right,
  // wrong, or shown: the reader asked for the answer without a guess.
  KC.tally = function (records, questions, held) {
    const t = { questions, right: 0, wrong: 0, shown: 0, held: held || 0 };
    for (const record of records) {
      if (!record) continue;
      if (record.right === null) t.shown += 1;
      else t[record.right ? "right" : "wrong"] += 1;
    }
    return t;
  };
  // One lesson of the course index. Its labs are the ones the browser kept, or `labs` for the
  // lesson that is open; a lab rebuilt since (another hash) counts nothing.
  KC.lessonTally = function (lesson, version, labs) {
    if (!labs) {
      const kept = KC.load(lesson.id);
      labs = kept && kept.version === version ? kept.labs : {};
    }
    const records = [];
    let held = 0;
    for (const [id, lab] of Object.entries(labs)) {
      if (lesson.labs[id] !== lab.hash) continue;
      records.push(lab.base, ...Object.values(lab.seen || {}));
      held += Object.keys(lab.hold || {}).length;
    }
    return KC.tally(records, lesson.questions, held);
  };
  KC.sum = (tallies) => tallies.reduce((a, t) => ({ questions: a.questions + t.questions, right: a.right + t.right, wrong: a.wrong + t.wrong, shown: a.shown + t.shown, held: a.held + t.held }),
    { questions: 0, right: 0, wrong: 0, shown: 0, held: 0 });
  KC.percent = (t) => Math.round((100 * (t.right + t.wrong + t.shown + t.held)) / t.questions);
  KC.tallyText = function (t, where, skipped) {
    const answered = t.right + t.wrong;
    const here = where ? " " + where : "";
    const looked = !t.shown ? ""
      : skipped ? "You skipped " + KC.count(t.shown, "question") + (answered ? "" : here) + "."
      : "You looked at " + KC.count(t.shown, "answer") + (answered ? "" : here) + " without guessing.";
    if (!answered) return looked || "No answers yet" + here + ".";
    return ["You answered " + answered + " of " + KC.count(t.questions, "question") + here + ": " + t.right + " right, " + t.wrong + " wrong.", looked].join(" ").trim();
  };
  // A bar of the questions: right, wrong and shown in their colours, the rest still to do.
  KC.doneMeter = function (t, label) {
    const share = (n) => ((100 * n) / t.questions).toFixed(2) + "%";
    return KC.h("div", { class: "done-meter", role: "img", "aria-label": label + ", " + KC.percent(t) + "% done. " + KC.tallyText(t) },
      ["right", "wrong", "shown", "held"].map((kind) => (t[kind] ? KC.h("span", { class: kind, style: "width:" + share(t[kind]) }) : null)));
  };
  // The whole course: one line for all of it, then each lesson. `open` is the lesson on screen,
  // whose answers are newer than the kept ones; `root` reaches the site's top from this page.
  // Two scores: the guided lessons, where every answer gets its verdict at once, and the lesson on
  // your own, whose verdicts wait for its end.
  KC.progressView = function (course, version, open, root) {
    const h = KC.h;
    const rows = course.map((lesson) => ({ lesson, t: KC.lessonTally(lesson, version, open && open.id === lesson.id ? open.labs : null) }));
    const span = (list) => (list.length === 1 ? "Lesson " + list[0].lesson.number : "Lessons " + list[0].lesson.number + " to " + list[list.length - 1].lesson.number);
    const card = function (kind, title, sub, list, where) {
      if (!list.length) return null;
      const t = KC.sum(list.map((row) => row.t));
      const own = kind === "own";
      const waiting = own && t.held && !(t.right + t.wrong + t.shown);
      return h("section", { class: "score-card " + kind },
        h("h3", {}, title), h("p", { class: "sub" }, span(list) + ": " + sub),
        h("p", { class: "tally" }, waiting ? "You answered " + t.held + " of " + KC.count(t.questions, "question") + ". The results come at the end of the lesson." : KC.tallyText(t, where, own)),
        KC.doneMeter(t, title));
    };
    return h("div", { class: "progress-view" },
      h("div", { class: "scores" },
        card("guided", "Guided practice", "a verdict and a run after every answer.", rows.filter((row) => !row.lesson.assessment), "in guided practice"),
        card("own", "On your own", "new programs, every verdict at the end.", rows.filter((row) => row.lesson.assessment), "on your own")),
      h("ol", { class: "progress-list" }, rows.map(({ lesson, t }) =>
        h("li", {},
          h("span", { class: "num" }, lesson.number),
          h("a", { href: root + lesson.id + "/index.html" }, lesson.title),
          h("span", { class: "pct" }, KC.percent(t) + "%"),
          KC.doneMeter(t, "Lesson " + lesson.number),
          h("p", {}, t.right + t.wrong + t.shown
            ? t.right + " right, " + t.wrong + " wrong" + (t.shown ? ", " + t.shown + " shown" : "") + ", of " + KC.count(t.questions, "question") + "."
            : t.held ? (lesson.assessment ? t.held + " of " + KC.count(t.questions, "question") + " answered; the results come at the end." : "Started; " + KC.count(t.questions, "question") + " in all.")
            : "Not started: " + KC.count(t.questions, "question") + ".")))));
  };

  // ---- one request, ready to draw; `old` is the base run's request at the same position
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const answerOf = function (req) {
    const answer = req.answer;
    if (answer && typeof answer === "object" && !Array.isArray(answer)) {
      const calls = answer["tool calls"];
      if (calls) return { kind: "tool", name: calls.map((c) => c.name).join(" and "), text: calls.map((c) => c.name + " " + KC.json(c.args, 48)).join("\n"), said: answer.text || null, plain: true };
      const call = answer["tool call"];
      if (call) return { kind: "tool", name: call.name || call.tool, text: KC.json(call.args || call, 48), said: answer.text || null };
      if (typeof answer.text === "string" && Object.keys(answer).length === 1) return { kind: "text", text: answer.text };
      if (answer.fail !== undefined) return { kind: "fail", status: answer.fail, text: KC.json(answer.body, 48), after: answer.after || null };
      return { kind: "value", text: KC.json(answer, 48) };
    }
    if (answer === null || answer === undefined) return { kind: "none", text: "" };
    return { kind: "value", text: typeof answer === "string" ? answer : KC.json(answer, 48) };
  };
  KC.request = function (req, old) {
    const changed = (key) => !!old && !same(old[key], req[key]);
    const names = (list) => list.map((tool) => tool.name);
    const before = old ? names(old.tools) : [];
    return {
      model: req.model,
      kind: req.kind,
      system: {
        items: req.system,
        chars: req.system.reduce((sum, part) => sum + part.text.length, 0),
        changed: changed("system"),
      },
      messages: {
        items: req.messages.map((m) => ({
          role: m.role === "tool" ? "tool result" : m.role,
          name: m.name || null,
          text: KC.pretty(m.text),
          by: m.by || null,
        })),
        changed: changed("messages"),
      },
      schema: {
        text: req.schema ? KC.json(req.schema) : null,
        changed: changed("schema"),
      },
      tools: {
        items: req.tools,
        changed: changed("tools"),
        added: old ? names(req.tools).filter((name) => !before.includes(name)) : [],
        dropped: old ? before.filter((name) => !names(req.tools).includes(name)) : [],
      },
      answer: Object.assign(answerOf(req), { changed: changed("answer") }),
      user: (req.messages.filter((m) => m.role === "user").pop() || { text: "" }).text,
    };
  };
  const KEYS = ["system", "messages", "schema", "tools", "answer"];
  // Which base request each request of a run is read against (an index, or null for a new one).
  // A request to the same model with the same contents (KEYS) pairs with that base request, at
  // its own position if it can, so the same requests in another order read as the same; the
  // rest pair in order with the base requests left.
  KC.pairs = function (base, run) {
    const sig = (req) => JSON.stringify([req.model].concat(KEYS.map((key) => (req[key] === undefined ? null : req[key]))));
    const theirs = base.requests.map(sig);
    const pair = run.requests.map(() => null);
    const used = new Set();
    const take = (i, j) => { pair[i] = j; used.add(j); };
    run.requests.forEach((req, i) => { if (i < theirs.length && theirs[i] === sig(req)) take(i, i); });
    run.requests.forEach((req, i) => {
      if (pair[i] !== null) return;
      const j = theirs.findIndex((other, k) => !used.has(k) && other === sig(req));
      if (j >= 0) take(i, j);
    });
    const left = theirs.map((_, j) => j).filter((j) => !used.has(j));
    run.requests.forEach((req, i) => { if (pair[i] === null && left.length) take(i, left.shift()); });
    return pair;
  };
  KC.compare = function (base, run) {
    const pair = KC.pairs(base, run);
    const requests = run.requests.map(function (req, i) {
      const from = pair[i];
      if (from === null) return { status: "new", changed: [], from };
      const view = KC.request(req, base.requests[from]);
      const changed = KEYS.filter((key) => view[key].changed);
      return { status: changed.length ? "changed" : "same", changed, from };
    });
    return {
      requests,
      gone: base.requests.length - pair.filter((from) => from !== null).length,
      outcome: !same(base.outcome, run.outcome),
    };
  };
  // The requests a run sends together, by number; a run that sends one at a time has none.
  const groupOf = (facts, i) => (facts.requests[i].group === undefined ? "i" + i : facts.requests[i].group);
  const together = function (facts) {
    const by = new Map();
    facts.requests.forEach((req, i) => by.set(groupOf(facts, i), (by.get(groupOf(facts, i)) || []).concat(i + 1)));
    return [...by.values()].filter((group) => group.length > 1);
  };
  const timing = function (facts) {
    const groups = together(facts), n = facts.requests.length;
    if (!groups.length) return "one at a time";
    if (groups.length === 1 && groups[0].length === n) return "all " + n + " together";
    return groups.map((g) => "requests " + g.slice(0, -1).join(", ") + " and " + g[g.length - 1] + " together").join("; ");
  };
  // Do two requests both runs send go out together in one run and apart in the other?
  KC.regrouped = function (base, run) {
    const pair = KC.pairs(base, run);
    for (let i = 0; i < run.requests.length; i++) {
      for (let j = i + 1; j < run.requests.length; j++) {
        if (pair[i] === null || pair[j] === null) continue;
        if ((groupOf(run, i) === groupOf(run, j)) !== (groupOf(base, pair[i]) === groupOf(base, pair[j]))) return true;
      }
    }
    return false;
  };
  // Request numbers inside requests sent together are only the build's order, so a run with any
  // concurrency is never described as one request taking another's place.
  KC.concurrent = (base, run) => !!(together(base).length || together(run).length);
  KC.outcome = function (facts) {
    const o = facts.outcome;
    if (o.kind === "value") return { ok: true, value: o.value };
    return { ok: false, type: o.type, line: o.line, message: o.message };
  };
  // "1 request, fails" / "2 requests, returns 3": a run in a few words
  KC.brief = function (facts) {
    const o = KC.outcome(facts);
    const sent = facts.requests.length ? KC.count(facts.requests.length, "request") : "nothing sent";
    return sent + ", " + (o.ok ? "returns " + o.value : "fails with " + o.type);
  };

  // A change against the base, in words: both runs in brief, and which parts of which requests moved.
  // When the count and the result stay the same, the parts are the whole story.
  KC.swap = function (lab, variant) {
    const cmp = KC.compare(lab.facts, variant.facts);
    const names = { system: "instructions", messages: "messages", schema: "answer schema", tools: "tools", answer: "the model's answer" };
    const changed = [];
    const sequential = !KC.concurrent(lab.facts, variant.facts);
    cmp.requests.forEach(function (c, i) {
      const was = sequential && c.from !== null && c.from !== i ? " (request " + (c.from + 1) + " before)" : "";
      if (c.status === "new") changed.push("request " + (i + 1) + " is new");
      else if (c.status === "changed") changed.push("request " + (i + 1) + was + ": " + c.changed.map((key) => names[key]).join(", "));
    });
    if (cmp.gone) changed.push(KC.count(cmp.gone, "request") + " no longer sent");
    if (KC.regrouped(lab.facts, variant.facts)) changed.push("timing: " + timing(lab.facts) + " before, " + timing(variant.facts) + " now");
    const moved = sequential ? cmp.requests.map((c, i) => (c.status === "same" && c.from !== i ? "request " + (i + 1) + " was request " + (c.from + 1) : null)).filter(Boolean) : [];
    if (moved.length) changed.push(changed.length ? moved.join(", ") : "the order: the same requests go out, " + moved.join(", "));
    const before = KC.brief(lab.facts);
    const now = KC.brief(variant.facts);
    return { before, now, same: before === now, changed };
  };

  // ---- the program as rows; a variant's rows carry its diff
  KC.rows = function (lab, variant) {
    if (!variant || variant.model_only) {
      return lab.lines.map((html, i) => ({
        n: i + 1,
        html,
        mark: "same",
      }));
    }
    const rows = [];
    const gone = (i) => variant.diff.removed.filter((r) => r.before === i).forEach((r) => rows.push({ n: null, text: r.line, mark: "removed", spots: [] }));
    variant.lines.forEach(function (html, i) {
      gone(i);
      rows.push({ n: i + 1, html, mark: variant.diff.marks[i] });
    });
    variant.diff.removed.filter((r) => r.before >= variant.lines.length).forEach((r) => rows.push({ n: null, text: r.line, mark: "removed", spots: [] }));
    return rows;
  };

  // ---- redraw a region and keep the reader's place: focus by data-key, scroll by data-scroll
  KC.mount = function (target, draw) {
    return function () {
      const active = document.activeElement;
      const key = active && target.contains(active) ? active.dataset.key || "" : null;
      const scrolls = [...target.querySelectorAll("[data-scroll]")].map((node) => [node.dataset.scroll, node.scrollTop]);
      target.replaceChildren(draw());
      for (const [name, top] of scrolls) {
        const node = target.querySelector('[data-scroll="' + name + '"]');
        if (node) node.scrollTop = top;
      }
      if (key === null) return;
      const next = (key && target.querySelector('[data-key="' + key + '"]:not([disabled])')) || target.querySelector("[data-land]");
      if (next) next.focus({ preventScroll: true });
    };
  };

})();

/* The question a change asks. A lab's author writes it (`ask:` in the lab's YAML) and the build
   computes its answer; a change without one gets a question derived here from the computed
   runs, of varied kinds: every choice is a real run of the same lab, every answer a fact. */
(function () {
  "use strict";
  const KC = window.KC;
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const esc = (text) => String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  // A fixed order for choices that is not the order they were found in.
  const weight = (text) => [...text].reduce((sum, char) => (sum * 31 + char.charCodeAt(0)) % 9973, 7);

  // How a run ends, as a key and as a sentence.
  function ending(facts) {
    const o = facts.outcome;
    if (o.kind === "value") return { key: "returns:" + o.value, html: "It returns <code>" + esc(o.value) + "</code>." };
    if (!facts.requests.length) return { key: "stops:" + o.type, html: "Kedi stops it before anything is sent (<code>" + esc(o.type) + "</code>)." };
    return { key: "fails:" + o.type, html: "It fails after the model answers (<code>" + esc(o.type) + "</code>)." };
  }
  // The parts of what the model receives that a change altered, over the requests both runs have.
  const PARTS = ["system", "messages", "schema", "tools"];
  const PART_NAMES = { system: "The instructions", messages: "The messages", schema: "The answer schema", tools: "The tools offered" };
  function changedParts(base, run) {
    const hit = new Set();
    const pair = KC.pairs(base, run);
    run.requests.forEach(function (req, i) {
      const view = KC.request(req, pair[i] === null ? undefined : base.requests[pair[i]]);
      PARTS.forEach((part) => { if (view[part].changed) hit.add(part); });
    });
    return PARTS.filter((part) => hit.has(part));
  }

  // Every kind a change could be asked, each with its answer. A kind is left out when asking it
  // would be unfair (too few real choices, or more than one right answer).
  function candidates(lab, variant) {
    const base = lab.facts;
    const run = variant.facts;
    const n = run.requests.length;
    const out = {};

    out.count = { kind: "count", type: "number", max: 9, answer: n,
      prompt: "How many requests does the program send now?",
      said: (v) => (v === 1 ? "It sends 1 request." : "It sends " + v + " requests.") };

    const ends = [];
    [base].concat(lab.variants.map((v) => v.facts)).forEach(function (facts) {
      const e = ending(facts);
      if (!ends.some((x) => x.key === e.key)) ends.push(e);
    });
    ends.sort((a, b) => weight(lab.id + a.key) - weight(lab.id + b.key));
    if (ends.length >= 3) {
      out.outcome = { kind: "outcome", type: "choice", options: ends.map((e) => e.html),
        answer: ends.findIndex((e) => e.key === ending(run).key), prompt: "How does the program end now?" };
    }

    if (n === base.requests.length && n > 0) {
      const parts = changedParts(base, run);
      if (parts.length <= 1) {
        out.part = { kind: "part", type: "choice", parts: PARTS,
          options: PARTS.map((part) => PART_NAMES[part]).concat(["None of them"]),
          answer: parts.length ? PARTS.indexOf(parts[0]) : PARTS.length,
          prompt: "Which part of what the model receives changes?" };
      }
    }

    // One tool the first request offers now, among tools this change took away. The right one is
    // new with this change, or one that a sibling change takes away, so it is never a giveaway.
    if (base.requests.length && n > 0) {
      const names = (facts) => facts.requests[0].tools.map((tool) => tool.name);
      const now = names(run);
      const dropped = names(base).filter((name) => !now.includes(name));
      const siblings = lab.variants.filter((v) => v !== variant && v.facts.requests.length).map((v) => names(v.facts));
      const right = now.find((name) => !names(base).includes(name)) || now.find((name) => siblings.some((list) => !list.includes(name)));
      if (right && dropped.length >= 2) {
        const options = [right].concat(dropped.slice(0, 3)).sort((a, b) => weight(variant.id + a) - weight(variant.id + b));
        out.tool = { kind: "tool", type: "choice", options: options.map((name) => "<code>" + esc(name) + "</code>"),
          answer: options.indexOf(right), prompt: "Which of these tools does the first request offer now?" };
      }
    }

    if (base.warnings.length || run.warnings.length) {
      out.warnings = { kind: "warnings", type: "number", max: 5, answer: run.warnings.length,
        prompt: "The editor shows " + KC.count(base.warnings.length, "warning") + " on the base program. How many does it show on this one?",
        said: (v) => "The editor shows " + KC.count(v, "warning") + "." };
    }

    // Asked only where stopping at a line is in play, with "it runs to the end" always on offer.
    const stops = (facts) => facts.outcome.kind === "error" && facts.outcome.line;
    if (!variant.model_only && (stops(base) || stops(run)) && !(run.outcome.kind === "error" && !run.outcome.line)) {
      out.line = { kind: "line", type: "line", answer: stops(run) ? run.outcome.line : 0,
        prompt: "Where does this program stop? Click a line, or say it runs to the end." };
    }

    const message = (facts) => (facts.outcome.message || "").replace(/\bline \d+/g, "line");
    const sameDoing = n === base.requests.length && ending(base).key === ending(run).key && base.stdout === run.stdout;
    // What the model receives changed only if a request differs: two runs that send the same
    // requests, or none at all, and end the same way change nothing here.
    const sameRequests = n === base.requests.length && changedParts(base, run).length === 0;
    // None of the three options can say "the same requests at another time" or "the same failure
    // with another message", so a change like that is not asked this.
    if (!KC.regrouped(base, run) && !(sameDoing && message(base) !== message(run))) {
      out.effect = { kind: "effect", type: "choice",
        options: ["Nothing changes.",
          "Only what the model receives changes. The program prints and returns the same.",
          "What the program does changes: its result, what it prints, or how many requests it sends."],
        answer: sameDoing ? (sameRequests ? 0 : 1) : 2, prompt: "What does this change do?" };
    }
    return out;
  }

  // What a change is most about comes first; a lab then takes, change by change, the kind it has
  // used least, so a lab's questions differ and no kind marks out the change that does nothing.
  function preference(lab, variant, can) {
    const base = lab.facts;
    const run = variant.facts;
    const order = [];
    if (run.requests.length !== base.requests.length) order.push("count");
    if (can.line && can.line.answer && !run.requests.length) order.push("line");
    if (can.outcome && ending(base).key !== ending(run).key) order.push("outcome");
    if (can.warnings && can.warnings.answer !== base.warnings.length) order.push("warnings");
    if (can.tool) order.push("tool");
    if (can.part) order.push("part");
    ["effect", "count", "outcome", "line", "warnings"].forEach((kind) => { if (can[kind] && !order.includes(kind)) order.push(kind); });
    return order;
  }
  // A question the lab's author wrote for a change (`ask:` in the lab's YAML); the build computed its answer.
  function fromAsk(ask) {
    if (ask.kind === "number") return { kind: "ask", type: "number", max: Math.max(9, ask.answer + 3), answer: ask.answer, prompt: ask.question, said: (v) => "The answer is " + v + "." };
    if (ask.kind === "choice") return { kind: "ask", type: "choice", options: ask.choices.map((c) => c.text), whys: ask.choices.map((c) => c.why), answer: ask.answer, prompt: ask.question };
    return { kind: "ask", type: "line", answer: ask.answer, prompt: ask.question, mustStop: true };
  }
  const cache = {};
  KC.questions = function (lab) {
    if (cache[lab.id]) return cache[lab.id];
    const used = {};
    let previous = null;
    const list = lab.variants.map(function (variant) {
      if (variant.ask) { previous = "ask"; return variant.ask.map(fromAsk); }
      const can = candidates(lab, variant);
      const order = preference(lab, variant, can);
      const least = Math.min.apply(null, order.map((kind) => used[kind] || 0));
      const fresh = order.filter((k) => (used[k] || 0) === least);
      const kind = fresh.find((k) => k !== previous) || fresh[0];   // never the same kind twice running, if another fits
      used[kind] = (used[kind] || 0) + 1;
      previous = kind;
      return [can[kind]];
    });
    return (cache[lab.id] = list);
  };
  // The lab's own prediction, in the same shape.
  KC.baseQuestion = (lab) => KC.predictionQuestion(lab.prediction);
  KC.predictionQuestion = (p) => Object.assign(question(p), { explain: p.explain });
  const question = function (p) {
    if (p.kind === "number") return { kind: "predict", type: "number", max: 9, answer: p.answer, prompt: p.question, said: (v) => "The answer is " + v + "." };
    if (p.kind === "choice") return { kind: "predict", type: "choice", options: p.choices.map((c) => c.text), whys: p.choices.map((c) => c.why), answer: p.answer, prompt: p.question };
    if (p.kind === "order") return { kind: "predict", type: "order", items: p.items, answer: p.answer, prompt: p.question };
    return { kind: "predict", type: "line", answer: p.answer, prompt: p.question, mustStop: true };
  };
  // The right answer as a sentence, for the feedback.
  KC.saidRight = function (q, lineCount) {
    if (q.type === "number") return q.said(q.answer);
    if (q.type === "choice" || q.type === "order") return null; // the marked options say it
    return q.answer ? "Kedi stops at line " + q.answer + "." : "It runs to the end.";
  };
})();

(function () {
  "use strict";
  const { h } = KC;
  const num = (value) => value.toLocaleString("en");
  const clip = (text, n) => { const one = String(text).replace(/\s+/g, " ").trim(); return one.length > n ? one.slice(0, n - 1) + "…" : one; };
  const toneOf = (record) => (record.right === null ? "shown" : record.right ? "right" : "wrong");

  // ---- what both pages draw: a question, its answer, and a request. Each page brings its own
  // redraw and its own way of taking a pick; `s` holds the pick and the tool that is open.
  let draw = null;
  let setPick = null;

  // A question's control. `variant` is the change on show, for the lines a line question offers.
  function control(lab, q, s, variant) {
    if (q.type === "number") {
      const n = s.pick;
      return h("div", { class: "stepper", role: "group", "aria-label": "Your answer" },
        h("button", { type: "button", "data-key": "minus", "aria-label": n === null ? "Zero" : "One fewer", disabled: n === 0, onclick: () => setPick(n === null ? 0 : n - 1) }, "−"),
        h("output", { class: "display" + (n === null ? " is-empty" : ""), "aria-live": "polite" }, n === null ? "?" : n),
        h("button", { type: "button", "data-key": "plus", "aria-label": "One more", disabled: n >= q.max, onclick: () => setPick(n === null ? 1 : n + 1) }, "+"));
    }
    if (q.type === "choice") {
      return h("div", { class: "opts", role: "radiogroup", "aria-label": KC.plain(q.prompt) }, q.options.map((html, i) =>
        h("label", { class: "opt" + (s.pick === i ? " is-picked" : "") },
          h("input", { type: "radio", name: "pick", "data-key": "opt:" + i, checked: s.pick === i, onchange: () => setPick(i) }),
          h("span", { html }))));
    }
    if (q.type === "order") {
      const order = s.pick || q.items.map((item) => item.id);
      const move = (i, by) => { const next = order.slice(); [next[i], next[i + by]] = [next[i + by], next[i]]; setPick(next); };
      return h("ol", { class: "order", "aria-label": "Your order" }, order.map((id, i) =>
        h("li", {}, h("span", { html: q.items.find((item) => item.id === id).label }),
          h("button", { type: "button", "data-key": "up:" + id, "aria-label": "Move up", disabled: i === 0, onclick: () => move(i, -1) }, "↑"),
          h("button", { type: "button", "data-key": "down:" + id, "aria-label": "Move down", disabled: i === order.length - 1, onclick: () => move(i, 1) }, "↓"))));
    }
    const count = lab.lines.length && KC.rows(lab, variant).filter((row) => row.n).length;
    const item = (value, text, cls) => h("label", { class: (cls || "") + (s.pick === value ? " is-picked" : "") },
      h("input", { type: "radio", name: "pick", "data-key": "line:" + value, checked: s.pick === value, onchange: () => setPick(value) }), text);
    return h("div", { class: "lines", role: "radiogroup", "aria-label": "Line" },
      Array.from({ length: count }, (_, i) => item(i + 1, i + 1)),
      q.mustStop ? null : item(0, "It runs to the end", "end"));
  }
  function doneOptions(q, record) {
    if (q.type === "order") {
      return h("ol", { class: "order done" }, q.answer.map((id) => h("li", {}, h("span", { html: q.items.find((item) => item.id === id).label }))));
    }
    if (q.type !== "choice") return null;
    return h("div", { class: "opts done" }, q.options.map((html, i) =>
      h("div", { class: "opt" + (i === q.answer ? " is-right" : record.pick === i ? " is-wrong" : "") },
        h("span", {}, h("span", { html }), q.whys && q.whys[i] ? h("span", { class: "why", html: q.whys[i] }) : null),
        i === q.answer ? h("span", { class: "mark" }, "the answer") : record.pick === i ? h("span", { class: "mark" }, "your pick") : null)));
  }
  function feedback(q, record) {
    const tone = toneOf(record);
    const said = KC.saidRight(q);
    const yours = record.right === false && (q.type === "line" || q.type === "number") ? (q.type === "line" ? (record.pick ? "line " + record.pick : "it runs to the end") : record.pick) : null;
    return h("div", { class: "fb fade " + tone },
      h("p", { class: "lead display" }, { right: "Right.", wrong: "Not quite.", shown: "Here it is." }[tone]),
      said ? h("p", {}, said) : null,
      yours !== null ? h("p", { class: "yours" }, "You said " + yours + ".") : null);
  }

  // How a run went, in one line.
  function headline(facts) {
    const o = KC.outcome(facts);
    const n = facts.requests.length;
    return h("p", { class: "now" }, h("span", { class: "n display" }, n), h("span", {}, n === 1 ? "request" : "requests"),
      h("span", { class: o.ok ? "ok" : "bad" }, o.ok ? "returns " + o.value : "fails with " + o.type));
  }

  const opened = new Set();   // long values the reader asked to see whole
  const folds = new Map();    // folds the reader opened or closed; a redraw must not undo them
  const LIMIT = 8;
  const escapeHtml = (text) => String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  // Property names a shade stronger than their values: enough to scan a schema, and no new colour.
  const block = (text, json) => (json
    ? h("pre", { class: "json", html: escapeHtml(text || " ").replace(/("(?:[^"\\]|\\.)*")(\s*:)/g, '<span class="k">$1</span>$2') })
    : h("pre", {}, text || " "));
  const toggle = (key, label) => h("button", { class: "more", type: "button", "data-key": "more:" + key, onclick: () => { opened.has(key) ? opened.delete(key) : opened.add(key); draw(); } }, label);
  // A value, cut to its first lines when it is long.
  function long(text, key, json) {
    const lines = text.split("\n");
    const isLong = lines.length > LIMIT + 2 || text.length > 1400;
    if (!isLong) return block(text, json);
    if (opened.has(key)) return [block(text, json), toggle(key, "Show less")];
    const head = lines.length > LIMIT + 2 ? lines.slice(0, LIMIT).join("\n") : text.slice(0, 700) + "…";
    return [block(head, json), toggle(key, lines.length > LIMIT + 2 ? "Show all " + lines.length + " lines" : "Show all of it")];
  }
  function lineDiff(a, b) {
    const t = Array.from({ length: a.length + 1 }, () => new Array(b.length + 1).fill(0));
    for (let i = a.length - 1; i >= 0; i -= 1) for (let j = b.length - 1; j >= 0; j -= 1) t[i][j] = a[i] === b[j] ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
    const rows = [];
    let i = 0, j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) { rows.push({ mark: "same", text: a[i] }); i += 1; j += 1; }
      else if (j >= b.length || (i < a.length && t[i + 1][j] >= t[i][j + 1])) { rows.push({ mark: "removed", text: a[i] }); i += 1; }
      else { rows.push({ mark: "added", text: b[j] }); j += 1; }
    }
    return rows;
  }
  // A value a change altered: the base program's lines out, this change's lines in.
  function change(before, after, key, json) {
    // A side that is absent (no schema before, or none now) contributes no lines.
    let rows = lineDiff(before === null ? [] : before.split("\n"), after === null ? [] : after.split("\n"));
    const isLong = rows.length > LIMIT + 4;
    if (isLong && !opened.has(key)) {   // only the lines around what moved, and not too many of those
      const all = rows;
      rows = [];
      all.forEach(function (row, i) {
        if (all.some((other, k) => other.mark !== "same" && Math.abs(i - k) <= 1)) rows.push(row);
        else if (!rows.length || rows[rows.length - 1].mark !== "gap") rows.push({ mark: "gap", text: "⋯" });
      });
      if (rows.length > LIMIT + 4) rows = rows.slice(0, LIMIT).concat([{ mark: "gap", text: "⋯" }]);
    }
    return [h("div", { class: "diff" }, rows.map(function (row) {
      const text = block(row.text, json && row.mark !== "gap");
      if (row.mark === "added" || row.mark === "removed") text.prepend(h("span", { class: "sr" }, row.mark === "added" ? "now: " : "was: "));
      return h("div", { class: "diff-row " + row.mark }, h("span", { class: "sg", "aria-hidden": "true" }, row.mark === "added" ? "+" : row.mark === "removed" ? "−" : ""), text);
    })), isLong ? toggle(key, opened.has(key) ? "Show only what changed" : "Show the whole value") : null];
  }

  // What each instruction part is, in a few words, beside its id. None of them holds a
  // template's own sentence: that is always a message.
  const PARTS = {
    "template.instructions": "Kedi's rules for filling a template, the same for every template",
    "profile.instructions": "your instructions",
    "artifacts.instructions": "Kedi's, for reading large results",
    "grounding.instructions": "Kedi's, for calling tools",
    "runtime.claim": "Kedi's, for judging a claim",
    "skills.instructions": "Kedi's list of the skills on offer",
    "media_output.instructions": "Kedi's, for answering with media",
  };
  const whose = (part) => PARTS[part] || (/^capability:/.test(part) ? "a capability's instructions, yours" : "Kedi's");

  // The four parts the model receives, always all four and always in this order.
  function seen(lab, runId, i, req, old, s, partPick) {
    const r = KC.request(req, old);
    const key = (name) => lab.id + ":" + runId + ":" + i + ":" + name;
    const part = function (name, label, body, empty) {
      const index = partPick ? partPick.parts.indexOf(name) : -1;
      return h("section", { class: "part" + (r[name].changed ? " changed" : "") + (empty ? " is-empty" : "") },
        h("div", { class: "part-head" },
          index >= 0 ? h("button", { class: "pick-part", type: "button", "data-key": "part:" + name, "aria-pressed": String(s.pick === index), onclick: () => setPick(index) }, label) : h("span", {}, label),
          r[name].changed ? h("span", { class: "tag" }, "changed") : null),
        h("div", { class: "part-body" }, body));
    };

    const foldAt = function (name, openByDefault) {
      const k = key("fold:" + name);
      return { class: "fold", open: folds.has(k) ? folds.get(k) : openByDefault, ontoggle: (event) => folds.set(k, event.target.open) };
    };
    const was = old ? old.system : [];
    const instructions = r.system.items.map(function (p) {
      const prior = was.find((x) => x.part === p.part);
      const status = !old ? "" : !prior ? "new" : prior.text !== p.text ? "changed" : "";
      return h("details", foldAt("sys:" + p.part, status === "changed" || (p.text.length <= 1000 && window.innerWidth > 900)),
        h("summary", {}, h("span", { class: "mono" }, p.part), ", " + whose(p.part) + ", " + p.text.length.toLocaleString("en") + " characters", status ? h("span", { class: "tag" }, status) : null),
        h("div", { class: "scroll" }, status === "changed" ? change(prior.text, p.text, key("sys:" + p.part), false) : h("pre", {}, p.text)));
    }).concat(was.filter((x) => !r.system.items.some((p) => p.part === x.part)).map((x) =>
      h("details", { class: "fold gone" }, h("summary", { onclick: (event) => event.preventDefault() }, h("span", { class: "mono" }, x.part), h("span", { class: "sr" }, " no longer sent")))));

    const before = old ? old.messages : null;
    const messages = r.messages.items.map(function (m, k) {
      const raw = req.messages[k];
      const isNew = !!before && (!before[k] || before[k].role !== raw.role || before[k].text !== raw.text);
      return h("div", { class: "msg" + (isNew ? " new" : "") },
        h("div", { class: "role " + m.role.replace(" ", "-") }, m.role + (m.name ? " " + m.name : ""),
          m.by ? h("span", { class: "by" }, "in " + m.by + "'s words") : null, isNew ? h("span", { class: "tag" }, "new") : null),
        long(m.text, key("msg" + k), m.role === "tool call" || m.role === "tool result"));
    }).concat((before || []).slice(req.messages.length).map((m) =>
      h("div", { class: "msg gone" }, h("div", { class: "role" }, m.role === "tool" ? "tool result" : m.role, h("span", { class: "sr" }, " no longer sent")), h("pre", {}, clip(m.text, 160)))));

    const text = r.schema.text;
    const oldText = old ? (old.schema ? KC.json(old.schema) : null) : undefined;
    const textMoved = !!old && oldText !== text;
    const shape = textMoved ? change(oldText, text, key("schema"), true) : text ? long(text, key("schema"), true) : null;

    const openTool = r.tools.items.find((t) => t.name === s.tool);
    const tools = r.tools.items.length || r.tools.dropped.length
      ? [h("div", { class: "tools" },
          r.tools.items.map((t) => h("button", { type: "button", class: "tool" + (r.tools.added.includes(t.name) ? " added" : ""), "data-key": "tool:" + t.name, "aria-expanded": String(t.name === s.tool),
            onclick: () => { s.tool = s.tool === t.name ? null : t.name; draw(); } }, t.name, r.tools.added.includes(t.name) ? h("span", { class: "sr" }, " new") : null)),
          r.tools.dropped.map((name) => h("span", { class: "tool dropped" }, name, h("span", { class: "sr" }, " no longer offered")))),
        openTool ? h("div", { class: "tool-doc" }, h("p", {}, openTool.description), long(KC.json(openTool.parameters), key("tool:" + openTool.name), true)) : null]
      : null;

    return h("div", { class: "seen", role: "group", "aria-label": "What the model receives in request " + (i + 1) },
      part("system", "Instructions", instructions.length ? instructions : "none", !instructions.length),
      part("messages", "Messages", messages, false),
      part("schema", "Answer must fit", shape || "any text", !shape),
      part("tools", "Tools offered", tools || "none", !tools));
  }
  // What the model sends back. It is not something the model sees, so it sits outside the box.
  function reply(lab, runId, i, req, old, isOpen) {
    const a = KC.request(req, old).answer;
    if (a.kind === "none") return null;
    const failed = a.kind === "fail";
    const who = failed ? "the provider answers HTTP " + a.status + (a.after ? ", after sending " + JSON.stringify(a.after) : "")
      : a.kind === "tool" ? "the model calls " + a.name : "the model answers";
    const text = (a.said ? a.said + "\n" : "") + a.text;
    if (!isOpen) return h("div", { class: "reply" + (failed ? " failed" : "") }, h("span", { class: "reply-who" }, who), h("pre", {}, clip(text, 140)));
    const prior = old ? KC.request(old, null).answer : null;
    const key = lab.id + ":" + runId + ":" + i + ":reply";
    return h("div", { class: "reply" + (failed ? " failed" : "") },
      h("div", { class: "reply-who" }, who, a.changed ? h("span", { class: "tag" }, "changed") : null),
      a.changed && prior ? change((prior.said ? prior.said + "\n" : "") + prior.text, text, key, a.kind !== "text") : long(text, key, a.kind !== "text"));
  }
  // How big a request is and how much of it an earlier request already held. It sits outside the
  // box: the model does not see it.
  const STOPS = { tools: "Its tools differ", "answer schema": "Its answer schema differs", instructions: "Its instructions differ" };
  function meter(req, old, alone) {
    const size = req.size;
    const rep = req.repeat;
    const parts = [["instructions", size.system], ["tools", size.tools], ["answer schema", size.schema], ["messages", size.messages]].filter((p) => p[1]);
    const kept = rep && rep.stops === "messages";
    const line = alone ? null
      : !rep ? null
      : kept ? "Prefix kept from request " + (rep.of + 1) + ": " + num(rep.chars) + " of " + num(size.total) + " characters (" + Math.floor(rep.share * 100) + "%) repeat it word for word"
          + (rep.whole ? ", all of request " + (rep.of + 1) + "." : ", up to message " + (rep.messages + 1) + ".")
      : STOPS[rep.stops] + " from request " + (rep.of + 1) + "'s, so " + (rep.stops === "instructions" ? "the prefix breaks before the first message." : "a provider's cache can reuse nothing of request " + (rep.of + 1) + ".");
    return h("div", { class: "meter" },
      h("p", { class: "meter-size" }, h("b", {}, num(size.total) + " characters"), parts.length > 1 ? ": " + parts.map((p) => p[0] + " " + num(p[1])).join(", ") + "." : ".",
        old && old.size.total !== size.total ? h("span", { class: "was" }, " Base program: " + num(old.size.total) + ".") : null),
      kept ? h("div", { class: "bar", "aria-hidden": "true" }, h("span", { style: "width:" + Math.min(100, rep.share * 100).toFixed(1) + "%" })) : null,
      line ? h("p", { class: "meter-repeat" + (rep && !kept ? " broken" : "") }, line) : null);
  }

  // The home and progress pages' theme button.
  function themeButton() {
    const button = document.getElementById("theme");
    const label = () => { button.textContent = document.documentElement.dataset.theme === "dark" ? "Light" : "Dark"; };
    button.addEventListener("click", () => { KC.toggleTheme(); label(); });
    label();
  }

  // ---- the progress page
  function progress() {
    themeButton();
    document.getElementById("progress").replaceChildren(KC.progressView(KC.data.course, KC.data.version, null, ""));
  }

  // ---- the home page: go on where the reader left off, show how far each lesson got, and
  // let one real lab be tried on the page. Its answer stays here; the lab itself is untouched.
  function home() {
    const HOME = KC.data;
    themeButton();
    // What the reader's browser kept for an older course (other lab numbers) is not theirs any more.
    const savedFor = (key) => { const saved = KC.load(key); return saved && saved.version === HOME.version ? saved : null; };
    const last = savedFor("last");
    if (last && document.querySelector('[data-lesson="' + last.lesson + '"]')) {
      const start = document.getElementById("start");
      start.textContent = "Continue lesson " + last.lesson.slice(1);
      start.href = last.lesson + "/index.html#" + last.lab;
    }
    for (const item of document.querySelectorAll("[data-lesson]")) {
      const labs = Object.entries((savedFor(item.dataset.lesson) || { labs: {} }).labs).filter(([id]) => !id.endsWith(".R") && !id.endsWith(".results")).map(([, lab]) => lab);
      const done = labs.filter((lab) => lab.done).length;
      if (labs.length) item.querySelector(".progress").textContent = done ? done + " of " + item.dataset.labs + " done" : "started";
    }

    const lab = HOME.sample;
    const q = KC.baseQuestion(lab);
    const s = { pick: null, tool: null };
    let record = null;
    const answer = function (shown) {
      if (!shown && s.pick === null) return;
      record = { pick: shown ? null : s.pick, right: shown ? null : s.pick === q.answer };
      s.pick = null;
      draw();
    };
    const program = () => h("ol", { class: "code" }, lab.lines.map((html, i) =>
      h("li", { class: "row", "data-mark": "same" }, h("span", { class: "ln", "aria-hidden": "true" }, i + 1), h("span", { class: "sign" }), h("code", { html: html || "&nbsp;" }))));
    function run() {
      const o = KC.outcome(lab.facts);
      const requests = lab.facts.requests;
      return h("div", { class: "fade" },
        h("div", { class: "strip" }, headline(lab.facts)),
        requests.map((req, i) => [meter(req, null, requests.length === 1), seen(lab, "base", i, req, null, s, null), reply(lab, "base", i, req, null, true)]),
        o.ok ? null : h("div", { class: "end" }, h("p", { class: "head" }, o.type + (o.line ? ", line " + o.line : "")), h("pre", {}, o.message)),
        h("p", { class: "foot" }, "Computed offline by Kedi " + HOME.kedi + " with a scripted model."));
    }
    setPick = function (value) { s.pick = value; draw(); };
    draw = KC.mount(document.getElementById("try"), function () {
      const frag = document.createDocumentFragment();
      frag.append(
        h("div", { class: "try-left" },
          h("p", { class: "kicker" }, "Lab " + lab.id.slice(1) + ", from lesson " + HOME.lesson.number),
          h("h3", { html: lab.title }), h("div", { class: "prose", html: lab.intro }),
          h("div", { class: "code-box" }, program()),
          h("p", { class: "ask", html: q.prompt }),
          record
            ? [feedback(q, record), doneOptions(q, record),
              h("div", { class: "prose explain", html: "<p>" + lab.prediction.explain + "</p>" }),
              h("div", { class: "after" }, h("p", {}, "The lab goes on from here. It changes one thing at a time and asks what each change does:"),
                h("ul", {}, lab.variants.map((variant) => h("li", { html: variant.label }))),
                h("div", { class: "acts" }, h("a", { class: "btn go", "data-key": "on", href: HOME.lesson.id + "/index.html#" + lab.id }, "Go on in lesson " + HOME.lesson.number)))]
            : h("form", { onsubmit: (event) => { event.preventDefault(); answer(false); } }, control(lab, q, s, null),
                h("div", { class: "acts" },
                  h("button", { class: "btn alt", type: "button", "data-key": "alt", onclick: () => answer(true) }, "Show me"),
                  h("button", { class: "btn go", type: "submit", "data-key": "go", disabled: s.pick === null }, "Check")))),
        h("div", { class: "try-right" }, h("p", { class: "pane-title" }, "What the model sees"),
          record ? run() : h("div", { class: "locked" }, h("b", { class: "display", "aria-hidden": "true" }, "?"), "Answer first. Then the request this program sends appears here.")));
      return frag;
    });
    draw();
  }
  if (KC.data.page === "progress") return progress();
  const LESSON = KC.data.labs ? KC.data : null;
  if (!LESSON) return home();
  const LABS = LESSON.labs.map((lab) => ({ id: lab.id, lesson: LESSON, lab }));
  if (LESSON.reverse) {
    // The closing lab works backwards: one change's run is on show, and the question is which
    // change it was. It is the lab it borrows, with that run open and no changes of its own.
    const from = LESSON.labs.find((lab) => lab.id === LESSON.reverse.lab);
    const reverse = LESSON.reverse;
    LABS.push({ id: LESSON.id + ".R", lesson: LESSON, reverse: true, lab: Object.assign({}, from, {
      id: LESSON.id + ".R", title: "Work backwards", hash: from.hash + ":r", variants: [], shown: from.variants[reverse.answer],
      questions: reverse.questions,
      // Where the requests tell that change from the ones that send as many and end the same way.
      evidence: reverse.evidence ? { kind: "evidence", type: "choice", parts: ["system", "messages", "schema", "tools"],
        options: ["The instructions", "The messages", "The answer schema", "The tools offered", "The model's answer"],
        answer: ["system", "messages", "schema", "tools", "answer"].indexOf(reverse.evidence),
        whys: reverse.evidence_whys,
        prompt: "Which part of the requests tells you it was that change, and not another?" } : null,
      evidenceExplain: reverse.evidence_explain,
      intro: "<p>The requests on the right came from lab " + from.id.slice(1) + "'s program after one of its changes. The program shown is the base one. Read the requests, then say which change it was.</p>",
      prediction: { kind: "choice", question: reverse.question, choices: reverse.choices.map((text) => ({ text })), answer: reverse.answer, explain: reverse.explain },
      predictions: null,
    }) });
  }
  // An assessment lesson holds every verdict and run back until its end: its results, after
  // the last program. Until then the reader's answers wait in `hold`.
  const ASSESSMENT = !!LESSON.assessment;
  if (ASSESSMENT) {
    LABS.push({ id: LESSON.id + ".results", lesson: LESSON, results: true, lab: Object.assign({}, LESSON.labs[0], {
      id: LESSON.id + ".results", title: "Results", hash: "results", results: true, variants: [], questions: 0 }) });
  }
  const no = (id) => id.slice(1);
  const put = (parent, ...kids) => parent.append(...kids.filter((kid) => kid !== null && kid !== undefined));

  // ---- state: one record per lab. The answers are kept in the reader's browser, for the lab as built.
  const was = KC.load(LESSON.id);
  const kept = was && was.version === LESSON.version ? was : { labs: {} };
  const asked = LABS.find((e) => e.id === location.hash.slice(1));
  let current = asked ? asked.id : LABS.some((e) => e.id === kept.current) ? kept.current : LABS[0].id;
  let pane = "program";    // small screens show one workspace pane at a time
  let sheet = true;        // small screens: is the coach open
  let cursorAt = { key: "", at: null };   // where the keyboard is in the program
  const store = {};
  for (const e of LABS) {
    const before = kept.labs[e.id];
    if (before && before.hash === e.lab.hash) store[e.id] = { step: before.step, pick: null, base: before.base, seen: before.seen, hold: before.hold || {}, browse: undefined, tab: null, tool: null };
  }
  const stateOf = (id) => store[id] || (store[id] = { step: 0, pick: null, base: null, seen: {}, hold: {}, browse: undefined, tab: null, tool: null });
  function keptLabs() {
    const labs = {};
    for (const e of LABS) {
      const s = store[e.id];
      if (s) labs[e.id] = { hash: e.lab.hash, step: s.step, base: s.base, seen: s.seen, hold: s.hold, done: s.step === stepsOf(e.lab).length - 1 };
    }
    return labs;
  }
  function keep() {
    KC.save(LESSON.id, { version: LESSON.version, current, labs: keptLabs() });
    KC.save("last", { version: LESSON.version, lesson: LESSON.id, lab: current });
  }
  const INDEX = LESSON.course.find((lesson) => lesson.id === LESSON.id);
  const lessonTally = () => KC.lessonTally(INDEX, LESSON.version, keptLabs());

  // Each step with questions carries them. A change asks one, or each of a list its lab wrote:
  // all before its run is on show, then their verdicts together.
  function stepsOf(lab) {
    if (lab.results) return [{ t: "results" }];
    return [{ t: "read" }, { t: "predict", qs: (lab.predictions || [lab.prediction]).map(KC.predictionQuestion) }].concat(
      lab.evidence ? [{ t: "evidence", qs: [lab.evidence] }] : [],
      lab.variants.map((v, k) => ({ t: "change", k, v, qs: KC.questions(lab)[k] })),
      [{ t: "keep" }]);
  }
  // Where a question's record is kept: the prediction in `base`, the rest in `seen`, a change's
  // under its id and then id:1, id:2 for the questions after the first. Answers to a change
  // whose run is not on show yet wait in `hold`, where no count reads them, so no verdict shows
  // before its run does.
  const keyOf = (step, i) => (step.t === "predict" ? (i ? "base:" + i : "base") : step.t === "evidence" ? "evidence" : i ? step.v.id + ":" + i : step.v.id);
  const keptAt = (s, step, i) => (step.t === "predict" && !i ? s.base : s.seen[keyOf(step, i)]) || null;
  const recordsOf = (s, step) => (step.qs || []).map((q, i) => keptAt(s, step, i) || s.hold[keyOf(step, i)] || null);
  // Every answer of the step is past `hold`: its verdicts and its run are on show.
  const committed = (s, step) => !!step.qs && step.qs.every((q, i) => keptAt(s, step, i));
  function commit(s, step) {
    step.qs.forEach(function (q, i) {
      const key = keyOf(step, i);
      if (!s.hold[key]) return;
      if (step.t === "predict" && !i) s.base = s.hold[key]; else s.seen[key] = s.hold[key];
      delete s.hold[key];
    });
  }
  // A step's record: its one answer, or all of a change's together; null until every one is in.
  const recordOf = function (s, step) {
    const all = recordsOf(s, step);
    if (!all.length || all.some((r) => !r)) return null;
    if (all.length === 1) return all[0];
    return { pick: null, right: all.some((r) => r.right === false) ? false : all.every((r) => r.right === null) ? null : true };
  };
  // The question on screen: the first not answered yet, else the first.
  const questionOf = function (s, step) {
    if (!step.qs) return null;
    const i = recordsOf(s, step).findIndex((r) => !r);
    return step.qs[i < 0 ? 0 : i];
  };
  const answered = (s, lab, v) => committed(s, stepsOf(lab).find((step) => step.v === v));
  // An assessment: how many answers wait, and whether the results are out (every answer past `hold`).
  const peek = (id) => store[id] || { base: null, seen: {}, hold: {} };
  const programs = () => LABS.filter((e) => !e.results);
  const heldCount = () => programs().reduce((n, e) => n + Object.keys(peek(e.id).hold).length, 0);
  const unanswered = () => programs().reduce((n, e) => n + stepsOf(e.lab).reduce((m, st) => m + recordsOf(peek(e.id), st).filter((r) => !r).length, 0), 0);
  const resultsOut = () => programs().every((e) => stepsOf(e.lab).every((st) => !st.qs || committed(peek(e.id), st)));
  const isOpen = (s, step) => step.t === "read" || step.t === "keep" || !!recordOf(s, step);
  // The panel is linear: no step past the first unanswered question.
  const reach = (lab, s) => { const list = stepsOf(lab); const i = list.findIndex((step) => !isOpen(s, step)); return i < 0 ? list.length - 1 : i; };

  function go(entry, index) {
    const s = stateOf(entry.id);
    s.step = Math.max(0, Math.min(reach(entry.lab, s), index));
    s.pick = null; s.browse = undefined; s.tab = null; s.tool = null;
    pane = "program"; sheet = true;
    draw();
  }
  setPick = function (value) { stateOf(current).pick = value; draw(); };
  function answer(entry, shown) {
    const s = stateOf(entry.id);
    const step = stepsOf(entry.lab)[s.step];
    const all = recordsOf(s, step);
    const i = all.findIndex((r) => !r);
    if (i < 0) return;
    const q = step.qs[i];
    if (q.type === "order" && s.pick === null) s.pick = q.items.map((item) => item.id);
    if (!shown && s.pick === null) return;
    s.hold[keyOf(step, i)] = { pick: shown ? null : s.pick, right: shown ? null : JSON.stringify(s.pick) === JSON.stringify(q.answer) };
    if (recordOf(s, step) && !ASSESSMENT) commit(s, step);
    s.pick = null; s.tab = null; s.tool = null; s.browse = undefined;
    if (committed(s, step)) pane = "model";   // the last answer shows its own run
    draw();
  }

  // ---- which program and which run the workspace shows
  function showing(lab, s, step) {
    const byId = (id) => (id === "base" ? null : lab.variants.find((v) => v.id === id));
    if (lab.shown) return { edit: null, run: lab.shown, open: true, banner: false, browsing: false };
    if (s.browse !== undefined) return { edit: byId(s.browse), run: byId(s.browse), open: true, banner: false, browsing: true };
    if (step.t === "change") {
      const done = committed(s, step);
      const open = done || !ASSESSMENT || !!s.base;   // on your own, no run before the results
      return { edit: step.v, run: done ? step.v : null, open, banner: open && !done, browsing: false };
    }
    return { edit: null, run: null, open: !!s.base, banner: false, browsing: false };
  }

  // ---- top bar
  function bar(entry, s, list) {
    const t = lessonTally();
    const answered = t.right + t.wrong;
    const step = list[s.step];
    const far = reach(entry.lab, s);
    const seg = (label, record, target, here) => h("button", { class: "seg " + (record ? toneOf(record) : ""), type: "button", "aria-label": label, "aria-current": here ? "step" : null, disabled: target > far, onclick: () => go(entry, target) });
    return h("header", { class: "bar" },
      h("div", { class: "bar-row" },
        h("a", { class: "brand", href: "../index.html", title: "All lessons" }, h("img", { src: "../assets/kedi-logo.svg", alt: "Kedi" }), h("span", {}, "course")),
        h("nav", { class: "labs", "aria-label": "Labs of lesson " + LESSON.number }, LABS.map((e) =>
          h("button", { class: "lab-pick" + (e.lab.optional ? " optional" : ""), type: "button", "data-key": "lab:" + e.id, "aria-current": e.id === current ? "true" : null,
            title: e.lab.title + (e.lab.optional ? " (optional)" : ""),
            onclick: () => { current = e.id; go(e, stateOf(e.id).step); } }, h("b", {}, e.results ? "Results" : e.reverse ? "Backwards" : no(e.id)), e.reverse || e.results ? null : h("span", { html: e.lab.title })))),
        h("div", { class: "bar-end" },
          ASSESSMENT && !resultsOut()
            ? [h("p", { class: "pct" }, h("b", {}, Math.round((100 * heldCount()) / INDEX.questions) + "%"), h("span", { class: "word" }, " answered")),
              h("p", { class: "score" }, h("span", { class: "word" }, "Results at the end"))]
            : [h("p", { class: "pct" }, h("b", {}, KC.percent(t) + "%"), h("span", { class: "word" }, " done")),
              h("p", { class: "score", "aria-live": "polite" }, answered ? [h("b", {}, t.right + " of " + answered), h("span", { class: "word" }, " right")] : h("span", { class: "word" }, "No answers yet"))],
          h("button", { class: "theme", type: "button", "data-key": "theme", onclick: () => { KC.toggleTheme(); draw(); } }, document.documentElement.dataset.theme === "dark" ? "Light" : "Dark"))),
      h("div", { class: "segs", role: "group", "aria-label": "Steps of " + (entry.reverse ? "the closing lab" : "lab " + no(entry.id)) },
        list.map((st, at) => (st.t === "read" ? null : seg(
          st.t === "predict" ? "Prediction" : st.t === "evidence" ? "Evidence" : st.t === "change" ? "Change " + (st.k + 1) : st.t === "results" ? "Results" : "Takeaway",
          st.qs && committed(s, st) ? recordOf(s, st) : null, at, st === step || (st.t === "predict" && step.t === "read"))))));
  }

  // ---- the coach
  function coach(entry, s, list) {
    const lab = entry.lab;
    const step = list[s.step];
    const q = questionOf(s, step);
    const record = recordOf(s, step);
    const asking = !!q && !record;
    const several = step.qs && step.qs.length > 1 ? step.qs : null;
    const nth = several ? recordsOf(s, step).findIndex((r) => !r) : -1;
    const at = LABS.indexOf(entry);
    const next = LABS[at + 1] || null;
    let body, primary, alt = null;
    const land = { tabindex: "-1", "data-land": true, class: "display keep-on-peek" };

    if (step.t === "read") {
      body = at === 0
        ? [h("p", { class: "kicker keep-on-peek" }, "Lesson " + LESSON.number),
          h("h1", land, LESSON.title), h("div", { class: "prose", html: LESSON.intro }),
          h("h2", { class: "display" }, "Lab " + no(lab.id) + ": ", h("span", { html: lab.title })), h("div", { class: "prose", html: lab.intro })]
        : [h("p", { class: "kicker keep-on-peek" }, "Lesson " + LESSON.number + ", " + LESSON.title + (lab.optional ? ". Optional lab" : "")),
          h("h1", Object.assign({}, land, { html: lab.title })), h("div", { class: "prose", html: lab.intro })];
      primary = h("button", { class: "btn go", type: "button", "data-key": "go", onclick: () => go(entry, s.step + 1) }, "Start");
    } else if (step.t === "results") {
      ({ body, primary } = results(land));
    } else if (step.t === "keep" && ASSESSMENT && !resultsOut()) {
      body = [h("p", { class: "kicker keep-on-peek" }, "Lab " + no(lab.id)), h("h1", land, "Answers kept"),
        h("p", { class: "tally" }, "Your answers wait for the results, after the last program, with every run.")];
      primary = h("button", { class: "btn go", type: "button", "data-key": "go", onclick: () => { current = next.id; go(next, stateOf(next.id).step); } }, next.results ? "Results" : "Lab " + no(next.id));
    } else if (step.t === "keep") {
      const labTally = KC.tally([s.base].concat(Object.values(s.seen)), lab.questions);
      body = entry.reverse
        ? [h("p", { class: "kicker keep-on-peek" }, "Lesson " + LESSON.number + ": what it showed"),
          h("h1", land, LESSON.title), h("div", { class: "prose", html: LESSON.outro }),
          h("p", { class: "tally" }, KC.tallyText(lessonTally(), "in this lesson")),
          // The last lesson's close is the end of the course: how all of it went.
          LESSON.next ? null : [h("h2", { class: "display course-end" }, "The whole course"),
            KC.progressView(LESSON.course, LESSON.version, { id: LESSON.id, labs: keptLabs() }, "../")]]
        : [h("p", { class: "kicker keep-on-peek" }, "Lab " + no(lab.id) + ": keep this"),
          h("h1", Object.assign({}, land, { html: lab.takeaway.replace(/^<p>|<\/p>\s*$/g, ""), style: "font-size:22px;line-height:1.25" })),
          h("p", { class: "tally" }, KC.tallyText(labTally, "in this lab")),
          h("p", { class: "prose" }, "The workspace stays open: use the tabs above the program to look at any run again.")];
      primary = next
        ? h("button", { class: "btn go", type: "button", "data-key": "go", onclick: () => { current = next.id; go(next, stateOf(next.id).step); } }, next.reverse ? "Work backwards" : next.results ? "Results" : "Lab " + no(next.id))
        : LESSON.next
          ? h("a", { class: "btn go", "data-key": "go", href: "../" + LESSON.next.id + "/index.html" }, "Lesson " + (LESSON.number + 1))
          : h("a", { class: "btn go", "data-key": "go", href: "../index.html" }, "All lessons");
    } else {
      const isChange = step.t === "change";
      const head = [h("p", { class: "kicker keep-on-peek" }, (isChange ? "Change " + (step.k + 1) + " of " + lab.variants.length : step.t === "evidence" ? "What shows it?" : entry.reverse ? "Which change was it?" : "Predict")
          + (several && asking ? ", question " + (nth + 1) + " of " + several.length : "")),
        h("h1", Object.assign({}, land, { html: isChange ? step.v.label : several && !asking ? lab.title : q.prompt }))];
      if (!asking && ASSESSMENT && !committed(s, step)) {
        body = head.concat([h("p", { class: "prose" }, "Your answer is kept. You see how you did at the end, with the run.")]);
        primary = h("button", { class: "btn go", type: "button", "data-key": "go", onclick: () => go(entry, s.step + 1) }, "Continue");
      } else if (asking) {
        body = head.concat([
          isChange ? h("p", { class: "ask", html: q.prompt }) : null,
          h("form", { id: "ask", onsubmit: (event) => { event.preventDefault(); answer(entry); } }, control(lab, q, s, step.v || null)),
          q.type === "line" ? h("p", { class: "hint" }, "You can also click the line in the program.") : null,
          q.parts ? h("p", { class: "hint" }, lab.shown ? "You can also click the part in a request on the right." : "You can also click the part in the base program's request.") : null,
          h("p", { class: "hint keys" }, q.type === "line" || q.type === "order" ? null : [h("kbd", {}, "1"), "–", h("kbd", {}, "9"), " answer, "], h("kbd", {}, "Enter"), " check")]);
        // Before a list's last question, and anywhere in a lesson on your own, nothing is on show
        // yet: the button passes the question by.
        alt = h("button", { class: "btn alt", type: "button", "data-key": "alt", onclick: () => answer(entry, true) }, ASSESSMENT || (several && nth < several.length - 1) ? "Skip" : "Show me");
        primary = h("button", { class: "btn go", type: "submit", form: "ask", "data-key": "go", disabled: s.pick === null && q.type !== "order" }, "Check");
      } else {
        const sw = isChange ? KC.swap(lab, step.v) : null;
        body = head.concat([
          ...(several
            ? several.map((one, k) => h("div", { class: "one" }, h("p", { class: "ask", html: one.prompt }), feedback(one, recordsOf(s, step)[k]), doneOptions(one, recordsOf(s, step)[k]),
                step.t === "predict" && one.explain ? h("div", { class: "prose", html: "<p>" + one.explain + "</p>" }) : null))
            : [isChange ? h("p", { class: "ask", html: q.prompt }) : null, feedback(q, record), doneOptions(q, record)]),
          sw ? h("p", { class: "swap" }, sw.same
            ? [h("span", {}, h("b", {}, "Still: "), sw.now), h("span", {}, h("b", {}, "Changed: "), sw.changed.length ? sw.changed.join("; ") : "nothing in the requests")]
            : [h("span", {}, h("b", {}, "Before: "), sw.before), h("span", {}, h("b", {}, "Now: "), sw.now)]) : null,
          several && step.t === "predict" ? null : h("div", { class: "prose", html: "<p>" + (isChange ? step.v.explain : step.t === "evidence" ? lab.evidenceExplain : lab.prediction.explain) + "</p>" })]);
        primary = h("button", { class: "btn go", type: "button", "data-key": "go", onclick: () => go(entry, s.step + 1) }, "Continue");
      }
    }
    return h("aside", { class: "coach" + (asking ? " turn" : "") + (sheet ? "" : " peek"), "aria-label": "Challenge", "data-lab": lab.id, "data-step": s.step, "data-asking": String(asking), "data-held": String(ASSESSMENT && !resultsOut()) },
      h("button", { class: "sheet-toggle", type: "button", "data-key": "sheet", "aria-label": sheet ? "Shrink the question" : "Open the question", "aria-expanded": String(sheet), onclick: () => { sheet = !sheet; draw(); } }),
      h("div", { class: "coach-body", "data-scroll": "coach:" + entry.id + ":" + s.step + ":" + !!record }, body),
      h("div", { class: "coach-foot" },
        h("button", { class: "btn back", type: "button", "data-key": "back", disabled: s.step === 0, onclick: () => go(entry, s.step - 1) }, "Back"),
        alt, primary));
  }

  // ---- the program, with Kedi's own hover text and diagnostics
  function editor(entry, s, step, view) {
    const lab = entry.lab;
    const variant = view.edit;
    const runId = variant ? variant.id : "base";
    const notes = lab.editor[runId];
    const rows = KC.rows(lab, variant);
    const q = questionOf(s, step);
    const record = recordOf(s, step);
    const here = !view.browsing && q && q.type === "line";         // this program is the one the line question is about
    const picking = here && !record;
    const revealed = variant ? answered(s, lab, variant) : !!s.base;     // diagnostics wait for the run to be seen
    const diags = revealed ? notes.diags : [];
    const diagsOn = (line) => diags.filter((d) => line >= d.l1 && line <= (d.c2 === 0 ? d.l2 - 1 : d.l2));

    const card = h("div", { class: "card", hidden: true, role: "status" });
    const list = h("ol", { class: "code" + (picking ? " picking" : ""), tabindex: "0", "data-key": "code",
      "aria-label": "Program. Arrow keys move through it and show Kedi's note on each part." + (picking ? " Enter picks the line." : "") },
      rows.map(function (row) {
        const line = row.n ? row.n - 1 : null;
        const found = line === null ? [] : diagsOn(line);
        const code = row.html !== undefined ? h("code", { html: row.html || "&nbsp;" }) : h("code", {}, row.text);
        if (line !== null) decorate(code, notes.lines[line].segs);
        let cls = "row";
        if (found.length) cls += " diag-" + (found.some((d) => d.severity === "error") ? "error" : "warning");
        if (here && row.n) {
          if (!record && s.pick === row.n) cls += " is-picked";
          if (record && q.answer === row.n) cls += " is-right";
          if (record && record.right === false && record.pick === row.n) cls += " is-wrong";
        }
        return h("li", { class: cls, "data-mark": row.mark, "data-n": row.n || null, "data-h": line !== null && notes.lines[line].stmt !== null ? notes.lines[line].stmt : null },
          h("span", { class: "ln", "aria-hidden": "true" }, row.n || ""),
          h("span", { class: "sign" }, row.mark === "added" ? "+" : row.mark === "removed" ? "−" : found.length ? "!" : "",
            row.mark === "same" ? null : h("span", { class: "sr" }, row.mark === "added" ? " added line: " : " removed line: ")),
          code);
      }));

    // hover text: pointer, keyboard and tap share one card
    const body = h("div", { class: "pane-body", "data-scroll": "editor:" + lab.id + ":" + runId }, list);
    const paneEl = h("section", { class: "pane editor", "data-off": String(pane !== "program"), "aria-label": "Program" });
    const cursorKey = lab.id + ":" + runId;
    if (cursorAt.key !== cursorKey) cursorAt = { key: cursorKey, at: null };
    let cursor = cursorAt.at;                                       // the keyboard's place survives a redraw
    const floats = () => !picking && matchMedia("(hover: hover) and (pointer: fine)").matches && paneEl.clientWidth >= 420;
    function show(target) {
      list.querySelectorAll(".is-cursor").forEach((node) => node.classList.remove("is-cursor"));
      const row = target && target.closest(".row");
      const id = target && target.dataset.h !== undefined ? target.dataset.h : row && row.dataset.h;
      const found = row && row.dataset.n ? diagsOn(Number(row.dataset.n) - 1) : [];
      if (!target || (id === undefined && !found.length)) { card.hidden = true; return; }
      target.classList.add("is-cursor");
      card.replaceChildren(
        ...found.map((d) => h("div", { class: "card-diag " + d.severity }, h("b", {}, d.severity + " " + d.code), d.message)),
        ...(id !== undefined ? [h("div", { class: "card-doc", html: notes.texts[Number(id)] })] : []),
        h("div", { class: "card-from" }, "Kedi's language server, as your editor shows it"));
      card.hidden = false;
      if (!floats()) { card.className = "card dock"; card.style.cssText = ""; return; }
      card.className = "card float";
      const box = paneEl.getBoundingClientRect();
      const at = target.getBoundingClientRect();
      const rowBox = row.getBoundingClientRect();
      const left = Math.max(8, Math.min(at.left - box.left, box.width - card.offsetWidth - 8));
      const below = rowBox.bottom - box.top + 6;
      const top = below + card.offsetHeight > box.height - 8 ? Math.max(8, rowBox.top - box.top - card.offsetHeight - 6) : below;
      card.style.cssText = "left:" + left + "px;top:" + top + "px";
    }
    const targetsOf = (row) => [row].concat([...row.querySelectorAll(".hv")]);
    list.addEventListener("mouseover", (event) => show(event.target.closest(".hv") || event.target.closest(".row")));
    list.addEventListener("mouseleave", () => { if (document.activeElement !== list) show(null); });
    list.addEventListener("blur", () => show(null));
    list.addEventListener("click", function (event) {
      const row = event.target.closest(".row");
      if (picking && row && row.dataset.n) return setPick(Number(row.dataset.n));
      show(event.target.closest(".hv") || row);
    });
    list.addEventListener("keydown", function (event) {
      const all = [...list.querySelectorAll(".row")];
      if (!cursor) cursor = cursorAt.at = { r: 0, i: 0 };
      cursor.r = Math.min(cursor.r, all.length - 1);
      const move = { ArrowDown: [1, 0], ArrowUp: [-1, 0], ArrowRight: [0, 1], ArrowLeft: [0, -1] }[event.key];
      if (move) {
        event.preventDefault(); event.stopPropagation();
        cursor.r = Math.max(0, Math.min(all.length - 1, cursor.r + move[0]));
        if (move[0]) cursor.i = 0;
        const targets = targetsOf(all[cursor.r]);
        cursor.i = Math.max(0, Math.min(targets.length - 1, cursor.i + move[1]));
        show(targets[cursor.i]);
        targets[cursor.i].scrollIntoView({ block: "nearest", inline: "nearest" });
      } else if ((event.key === "Enter" || event.key === " ") && picking && all[cursor.r].dataset.n) {
        event.preventDefault(); event.stopPropagation();
        setPick(Number(all[cursor.r].dataset.n));
      } else if (event.key === "Escape") show(null);
    });
    list.addEventListener("focus", function () {
      if (!list.matches(":focus-visible")) return;
      const all = list.querySelectorAll(".row");
      if (!cursor) cursor = cursorAt.at = { r: 0, i: 0 };
      cursor.r = Math.min(cursor.r, all.length - 1);
      const targets = targetsOf(all[cursor.r]);
      show(targets[Math.min(cursor.i, targets.length - 1)]);
    });

    const tab = (id, label, enabled) => h("button", { class: "run", type: "button", "data-key": "run:" + id, "aria-pressed": String(runId === id), disabled: !enabled,
      title: id === "base" ? "The base program" : KC.plain(lab.variants.find((v) => v.id === id).label),
      onclick: () => { const natural = step.t === "change" ? step.v.id : "base"; s.browse = id === natural ? undefined : id; s.tab = null; s.tool = null; draw(); } }, label);
    put(paneEl,
      h("div", { class: "pane-head" }, h("h2", {}, "program.kedi"),
        h("div", { class: "runs", role: "group", "aria-label": "Runs you have seen" },
          tab("base", "base", !!s.base || step.t !== "change"),
          lab.variants.map((v, k) => tab(v.id, KC.letter(k), answered(s, lab, v) || (step.t === "change" && step.v === v))))),
      body,
      variant && variant.model_only ? h("p", { class: "pane-note" }, "The program is the same. Only the model's answers change.") : null,
      diags.length ? h("div", { class: "problems" }, h("h3", {}, "Problems, as your editor lists them"),
        diags.map((d) => h("button", { class: "problem " + d.severity, type: "button", onclick: () => { const row = list.querySelector('.row[data-n="' + (d.l1 + 1) + '"]'); if (row) { row.scrollIntoView({ block: "nearest" }); show(row); } } },
          h("span", { class: "where" }, "line " + (d.l1 + 1)), h("span", {}, d.message), h("span", { class: "code-id" }, d.severity + " " + d.code)))) : null,
      card);
    return paneEl;
  }
  // Wrap the character ranges Kedi gave a hover for; a range may cross highlight spans.
  function decorate(code, segs) {
    if (!segs.length) return;
    const walker = document.createTreeWalker(code, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    let offset = 0;
    for (const node of nodes) {
      const start = offset;
      const end = (offset += node.data.length);
      const hits = segs.filter(([s, e]) => s < end && e > start);
      if (!hits.length) continue;
      const parts = [];
      let pos = start;
      for (const [s, e, id] of hits) {
        const a = Math.max(s, start), b = Math.min(e, end);
        if (a > pos) parts.push(node.data.slice(pos - start, a - start));
        parts.push(h("span", { class: "hv", "data-h": id }, node.data.slice(a - start, b - start)));
        pos = b;
      }
      if (pos < end) parts.push(node.data.slice(pos - start));
      node.replaceWith(...parts);
    }
  }

  // ---- what the model sees: the run in order, one request open at a time
  function inspector(entry, s, step, view) {
    const lab = entry.lab;
    const q = questionOf(s, step);
    const asking = !!q && !recordOf(s, step);
    const head = h("div", { class: "pane-head" }, h("h2", {}, "What the model sees"));
    const paneEl = h("section", { class: "pane inspect", "data-off": String(pane !== "model"), "aria-label": "What the model sees" });
    if (!view.open) {
      paneEl.append(head, h("div", { class: "locked" }, h("b", { class: "display", "aria-hidden": "true" }, "?"), "Answer first. Then every request this program sends appears here."));
      return paneEl;
    }
    const variant = view.run;
    const runId = variant ? variant.id : "base";
    const facts = variant ? variant.facts : lab.facts;
    const cmp = variant ? KC.compare(lab.facts, facts) : null;
    const o = KC.outcome(facts);
    const n = facts.requests.length;
    const sw = variant ? KC.swap(lab, variant) : null;
    const partPick = asking && q.parts && (view.banner || lab.shown) ? q : null;
    // Open the first request a change touched; the reader may open another, or close them all.
    let openAt = s.tab === null ? (cmp ? Math.max(0, cmp.requests.findIndex((c) => c.status !== "same")) : 0) : s.tab;
    if (openAt >= n || (partPick && openAt < 0)) openAt = 0;
    const items = facts.requests.map(function (req, i) {
      const c = cmp ? cmp.requests[i] : null;
      const old = variant && c.status !== "new" ? lab.facts.requests[c.from] : null;
      const isOpen = i === openAt;
      const last = req.messages[req.messages.length - 1];
      const together = facts.requests.filter((other) => other.group === req.group).length > 1;
      return h("li", { class: "rq" + (isOpen ? " open" : "") },
        h("button", { class: "rq-head", type: "button", "data-key": "rq:" + i, "aria-expanded": String(isOpen),
          onclick: () => { s.tab = isOpen && !partPick ? -1 : i; s.tool = null; draw(); } },
          h("span", { class: "rq-n" }, i + 1),
          h("span", { class: "rq-title" }, "Request " + (i + 1), c && c.status !== "same" ? h("span", { class: "tag" }, c.status) : null,
            c && c.from !== null && c.from !== i && !KC.concurrent(lab.facts, facts) ? h("span", { class: "tag plain" }, "was request " + (c.from + 1)) : null,
            together ? h("span", { class: "tag plain" }, "sent together") : null),
          isOpen ? h("span", { class: "rq-brief mono" }, "to " + req.model)
                 : h("span", { class: "rq-brief" }, h("b", {}, (last.role === "tool" ? "tool result" : last.role) + ": "), clip(last.text, 90)),
          h("span", { class: "rq-chev", "aria-hidden": "true" })),
        isOpen ? meter(req, old, n === 1) : null,
        isOpen ? seen(lab, runId, i, req, old, s, partPick) : null,
        reply(lab, runId, i, req, old, isOpen));
    });
    for (let i = 0; cmp && i < cmp.gone; i += 1) items.push(h("li", { class: "ghost" }, "Request " + (n + i + 1) + " ", h("span", { class: "tag gone" }, "not sent")));
    if (!n) items.push(h("li", { class: "nothing" }, o.ok ? "This program sends nothing to a model." : "Nothing was sent. Kedi stopped the program first."));
    if (!o.ok) items.push(h("li", { class: "end" }, h("p", { class: "head" }, o.type + (o.line ? ", line " + o.line : "")), h("pre", {}, o.message)));
    if (facts.stdout) items.push(h("li", { class: "end printed" }, h("p", { class: "head" }, "Printed"), h("pre", {}, facts.stdout.trimEnd())));
    paneEl.append(head,
      h("div", { class: "pane-body fade", "data-scroll": "inspect:" + lab.id + ":" + runId + ":" + view.banner },
        view.banner ? h("p", { class: "banner" }, "This is the base program's run. Answer, and the run with this change replaces it.") : null,
        h("div", { class: "strip" },
          headline(facts),
          n > 1 ? h("p", { class: "was" }, num(facts.requests.reduce((sum, r) => sum + r.size.total, 0)) + " characters sent in all, "
            + num(facts.requests.reduce((sum, r) => sum + (r.repeat && r.repeat.chars || 0), 0)) + " of them a repeat of an earlier request.") : null,
          facts.max_in_flight ? h("p", { class: "was" }, facts.max_in_flight > 1
            ? "At most " + facts.max_in_flight + " requests were in flight at once. Requests sent together are listed in a fixed order, not the order they left in."
            : "One request at a time: each left after the one before had its answer.") : null,
          sw ? h("p", { class: "was" }, !sw.same ? "Base program: " + sw.before : sw.changed.length ? "Same count and result as the base program. Changed: " + sw.changed.join("; ") + "." : "Same as the base program: nothing in the requests changed.") : null),
        h("ol", { class: "run-list", "aria-label": "The run, in order" }, items),
        h("p", { class: "foot" }, "Computed offline by Kedi " + entry.lesson.kedi + " with a scripted model. Each request is shown as Kedi builds it, your text and Kedi's own. "
          + "A prefix that repeats word for word is what a provider's cache can reuse; whether it does depends on the provider and on the size. "
          + "A provider reads the tools and the answer schema before the instructions, so the measure compares them first, though the box lists the instructions first."
          + (facts.requests.some((r) => r.answer && r.answer.fail !== undefined) ? " A failed request shows a typical error body, not a recorded one." : ""))));
    return paneEl;
  }

  // ---- an assessment's results: they open once every question has an answer, and then show
  // each answer's verdict here and its run in its lab
  function results(land) {
    const head = h("p", { class: "kicker keep-on-peek" }, "Lesson " + LESSON.number + ": results");
    if (!resultsOut()) {
      const left = unanswered();
      return {
        body: [head, h("h1", land, left ? KC.count(left, "question") + " still to answer" : "Every answer is in"),
          h("p", { class: "prose" }, left
            ? "Answer every question of the " + programs().length + " programs; then the results show each verdict, and each lab its runs."
            : "Your verdicts and the runs are one click away. They count as your own score, apart from the guided lessons.")],
        primary: h("button", { class: "btn go", type: "button", "data-key": "go", disabled: left > 0,
          onclick: () => { programs().forEach((e) => stepsOf(e.lab).forEach((st) => { if (st.qs) commit(stateOf(e.id), st); })); draw(); } }, "Show results"),
      };
    }
    const t = lessonTally();
    return {
      body: [head, h("h1", land, t.right + " of " + KC.count(t.questions, "question") + " right"),
        h("p", { class: "tally" }, KC.tallyText(t, "on your own", true)),
        h("div", { class: "prose", html: LESSON.outro }),
        LESSON.next ? null : [h("h2", { class: "display course-end" }, "The whole course"),
          KC.progressView(LESSON.course, LESSON.version, { id: LESSON.id, labs: keptLabs() }, "../")]],
      primary: LESSON.next
        ? h("a", { class: "btn go", "data-key": "go", href: "../" + LESSON.next.id + "/index.html" }, "Lesson " + (LESSON.number + 1))
        : h("a", { class: "btn go", "data-key": "go", href: "../index.html" }, "All lessons"),
    };
  }
  function resultsPane() {
    const paneEl = h("section", { class: "pane results-pane", "aria-label": "Your answers" }, h("div", { class: "pane-head" }, h("h2", {}, "Your answers")));
    if (!resultsOut()) {
      paneEl.append(h("div", { class: "locked" }, h("b", { class: "display", "aria-hidden": "true" }, "?"), "Every verdict shows here once all the questions have an answer."));
      return paneEl;
    }
    paneEl.append(h("div", { class: "pane-body fade" }, programs().map(function (e) {
      const s = stateOf(e.id);
      return h("article", { class: "result" },
        h("h3", { class: "display" }, "Lab " + no(e.id) + ": ", h("span", { html: e.lab.title })),
        stepsOf(e.lab).filter((st) => st.qs).map((st) => [
          st.t === "change" ? h("p", { class: "result-change" }, h("b", {}, "Change: "), h("span", { html: st.v.label })) : null,
          st.qs.map((one, k) => h("div", { class: "one" }, h("p", { class: "ask", html: one.prompt }), feedback(one, recordsOf(s, st)[k]), doneOptions(one, recordsOf(s, st)[k])))]),
        h("button", { class: "btn back", type: "button", "data-key": "runs:" + e.id, onclick: () => { current = e.id; go(e, 1); } }, "See the runs of lab " + no(e.id)));
    })));
    return paneEl;
  }

  // ---- draw
  const app = document.getElementById("app");
  const paint = KC.mount(app, function () {
    const entry = LABS.find((e) => e.id === current);
    const s = stateOf(current);
    const list = stepsOf(entry.lab);
    const step = list[s.step];
    const view = showing(entry.lab, s, step);
    const wsTab = (id, label) => h("button", { class: "ws-tab", type: "button", "data-key": "ws:" + id, "aria-pressed": String(pane === id), onclick: () => { pane = id; draw(); } }, label);
    const frag = document.createDocumentFragment();
    if (entry.results) {
      frag.append(bar(entry, s, list), h("div", { class: "body results-body" }, coach(entry, s, list), resultsPane()));
      return frag;
    }
    frag.append(bar(entry, s, list),
      h("div", { class: "body" },
        coach(entry, s, list),
        h("div", { class: "ws-tabs", role: "group", "aria-label": "Workspace" }, wsTab("program", "Program"), wsTab("model", "What the model sees")),
        editor(entry, s, step, view), inspector(entry, s, step, view)));
    return frag;
  });
  // When a run first appears, bring the first thing a change touched into view, inside the pane.
  let lastRun = "";
  draw = function () {
    paint();
    keep();
    if (location.hash.slice(1) !== current) history.replaceState(null, "", "#" + current);
    const body = document.querySelector(".pane.inspect .pane-body");
    if (!body || !body.clientHeight || body.dataset.scroll === lastRun) return;
    lastRun = body.dataset.scroll;
    const mark = body.querySelector(".diff-row.added, .diff-row.removed, .msg.new, .tool.added, .tool.dropped");
    if (!mark) return;
    const top = mark.getBoundingClientRect().top - body.getBoundingClientRect().top + body.scrollTop;
    if (top + 70 > body.clientHeight) body.scrollTop = Math.max(0, top - 96);
  };
  draw();
  addEventListener("hashchange", function () {
    const entry = LABS.find((e) => e.id === location.hash.slice(1));
    if (entry && entry.id !== current) { current = entry.id; go(entry, stateOf(entry.id).step); }
  });

  document.addEventListener("keydown", function (event) {
    if (event.metaKey || event.ctrlKey || event.altKey || event.defaultPrevented) return;
    const entry = LABS.find((e) => e.id === current);
    const s = stateOf(current);
    const step = stepsOf(entry.lab)[s.step];
    const q = questionOf(s, step);
    const asking = !!q && !recordOf(s, step);
    const el = event.target;
    const inControl = el instanceof HTMLElement && el.matches("button, a, summary, input, .code");
    if (asking && /^[0-9]$/.test(event.key) && !(el instanceof HTMLElement && el.matches(".code"))) {
      const n = Number(event.key);
      if (q.type === "number" && n <= q.max) setPick(n);
      else if (q.type === "choice" && n >= 1 && n <= q.options.length) setPick(n - 1);
    } else if (event.key === "Enter" && !inControl) {
      if (asking) answer(entry); else go(entry, s.step + 1);
    }
  });
})();
