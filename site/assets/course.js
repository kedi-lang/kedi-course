/* Kedi course: predict, reveal, change one thing. No dependencies; the data is in the page. */
(function () {
  "use strict";

  const dataNode = document.getElementById("course-data");
  const root = document.getElementById("lesson");
  if (!dataNode || !root) return;
  const lesson = JSON.parse(dataNode.textContent);

  // ------------------------------------------------------------------ helpers

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "html") node.innerHTML = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  const LETTERS = "ABCDEFGH";
  const store = {
    key: (lab) => `kedi-course:v1:${lab.id}:${lab.hash}`,
    load(lab) {
      try { return JSON.parse(localStorage.getItem(store.key(lab))) || {}; } catch (e) { return {}; }
    },
    save(lab, state) {
      try { localStorage.setItem(store.key(lab), JSON.stringify(state)); } catch (e) { /* private mode */ }
    },
  };

  function put(node, ...children) {
    // replaceChildren without the "null" text a skipped child would leave.
    node.replaceChildren(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  }

  function plain(htmlText) {
    // The text of build-time markdown, for screen-reader announcements.
    const box = document.createElement("div");
    box.innerHTML = htmlText;
    return box.textContent;
  }

  const LONG = 1200; // Longer messages fold, showing their start.

  // ------------------------------------------------------------------ the panel: what the model sees

  function panelLines(facts) {
    // The panel as lines, for the diff against the base. The model id is shown, not compared.
    const lines = [`requests sent: ${facts.requests.length}`];
    if (facts.max_in_flight !== undefined && facts.max_in_flight !== null) lines.push(`requests in flight at once: ${facts.max_in_flight}`);
    for (const warning of facts.warnings || []) lines.push(`editor warning ${warning.code} at line ${warning.line}`);
    facts.requests.forEach((request, i) => {
      lines.push(`request ${i + 1} (${request.kind || "?"})`);
      for (const part of request.system) {
        lines.push(`  instruction part ${part.part}`);
        for (const line of part.text.split("\n")) lines.push(`    ${line}`);
      }
      for (const message of request.messages) {
        const text = message.text.split("\n");
        lines.push(`  ${message.role}${message.name ? " " + message.name : ""}: ${text[0]}`);
        for (const line of text.slice(1)) lines.push(`    ${line}`);
      }
      for (const tool of request.tools) {
        lines.push(`  tool offered: ${tool.name}: ${tool.description}`);
        for (const line of JSON.stringify(tool.parameters, null, 2).split("\n")) lines.push(`    ${tool.name} parameters ${line}`);
      }
      if (request.schema) for (const line of JSON.stringify(request.schema, null, 2).split("\n")) lines.push(`  schema ${line}`);
      if (request.answer_schema) for (const line of JSON.stringify(request.answer_schema, null, 2).split("\n")) lines.push(`  answer as sent ${line}`);
      if (request.answer !== null && request.answer !== undefined) for (const line of JSON.stringify(request.answer, null, 2).split("\n")) lines.push(`  its answer ${line}`);
    });
    if (facts.stdout) for (const line of facts.stdout.trimEnd().split("\n")) lines.push(`printed: ${line}`);
    const outcome = facts.outcome;
    if (outcome.kind === "value") lines.push(`value: ${outcome.value}`);
    else {
      lines.push(`error: ${outcome.type}${outcome.line ? ` at line ${outcome.line}` : ""}`);
      for (const line of outcome.message.split("\n")) lines.push(`  ${line}`);
    }
    return lines;
  }

  function diffLines(a, b) {
    // Longest common subsequence: lines only in b are added, lines only in a are removed.
    const n = a.length, m = b.length;
    const table = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
      table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
    const out = [];
    let i = 0, j = 0;
    while (i < n && j < m) {
      if (a[i] === b[j]) { i++; j++; }
      else if (table[i + 1][j] >= table[i][j + 1]) out.push({ kind: "del", text: a[i++] });
      else out.push({ kind: "add", text: b[j++] });
    }
    while (i < n) out.push({ kind: "del", text: a[i++] });
    while (j < m) out.push({ kind: "add", text: b[j++] });
    return out;
  }

  function renderRequest(request, index) {
    const box = el("section", { class: "request", "aria-label": `Request ${index + 1}` },
      el("div", { class: "request-head" },
        el("h3", {}, `Request ${index + 1}`),
        el("span", { class: "tag", title: "The model id the program named" }, request.model),
        request.kind ? el("span", { class: "tag", title: "Kedi's prompt kind and call kind" }, request.kind) : null));
    box.append(el("h4", {}, request.system.length ? "Instruction parts Kedi wrote" : "Instruction parts: none"));
    for (const part of request.system) {
      box.append(el("details", {},
        el("summary", {}, part.part, el("span", { class: "size" }, `${part.text.length} characters`)),
        el("pre", {}, part.text)));
    }
    box.append(el("h4", {}, "Messages, as the model receives them"));
    for (const message of request.messages) {
      const text = message.text.length > LONG
        ? el("details", { class: "long" }, el("summary", {}, `${message.text.slice(0, 280)}…`, el("span", { class: "size" }, ` ${message.text.length} characters`)), el("div", { class: "msg-text" }, message.text))
        : el("div", { class: "msg-text" }, message.text);
      box.append(el("div", { class: "msg" },
        el("span", { class: "role" }, message.name ? `${message.role}\n${message.name}` : message.role),
        el("div", {}, text, message.wrapped ? el("p", { class: "note" }, "The framework wraps this in its own retry notice; the words above are Kedi's.") : null)));
    }
    if (request.tools.length) {
      box.append(el("h4", {}, "Tools the model may call"),
        ...request.tools.map((tool) => el("details", {},
          el("summary", {}, tool.name),
          tool.description ? el("p", { class: "msg-text" }, tool.description) : null,
          el("pre", {}, JSON.stringify(tool.parameters, null, 2)))));
    }
    if (request.schema) {
      box.append(el("details", {},
        el("summary", {}, "Answer schema", el("span", { class: "size" }, "the shape the answer must fit")),
        el("pre", {}, JSON.stringify(request.schema, null, 2))));
    } else {
      box.append(el("h4", {}, "Answer schema: none, the answer is plain text"));
    }
    if (request.answer !== null && request.answer !== undefined) {
      box.append(el("h4", {}, "Its answer, as this lab scripts it"),
        el("pre", { class: "answer" }, typeof request.answer === "string" ? request.answer : JSON.stringify(request.answer, null, 2)));
    }
    if (request.answer_schema) {
      const added = Object.keys(request.answer_schema.properties || {}).filter((key) => !((request.schema || {}).properties || {})[key] && key !== "response");
      box.append(el("details", {},
        el("summary", {}, "The answer's schema as sent", el("span", { class: "size" }, added.length ? `Kedi adds ${added.join(", ")}` : "Kedi changes a field")),
        el("pre", {}, JSON.stringify(request.answer_schema, null, 2))));
    }
    return box;
  }

  function renderFacts(facts, base) {
    const frag = el("div", { class: "opened" });
    const count = facts.requests.length;
    frag.append(el("p", { class: "count" },
      el("span", { class: "big" }, String(count)),
      el("span", { class: "label" }, count === 1 ? "request reached the model" : "requests reached the model")));
    if (!count) frag.append(el("p", { class: "nothing" }, facts.outcome.kind === "error"
      ? "Nothing was sent. Kedi stopped the program first."
      : "Nothing was sent: no statement needed the model."));
    if (facts.max_in_flight !== undefined && facts.max_in_flight !== null) {
      frag.append(el("p", { class: "inflight" }, facts.max_in_flight === 1
        ? "One request at a time: each went out after the one before had its answer."
        : `At most ${facts.max_in_flight} requests were in flight at once. Requests sent together are shown in a fixed order.`));
    }
    facts.requests.forEach((request, i) => frag.append(renderRequest(request, i)));
    if (facts.stdout) frag.append(el("div", { class: "outcome" }, el("p", { class: "kind" }, "Printed"), el("pre", {}, facts.stdout.trimEnd())));
    const outcome = facts.outcome;
    if (outcome.kind === "value") {
      frag.append(el("div", { class: "outcome" }, el("p", { class: "kind" }, "The program's value"), el("pre", {}, outcome.value === null ? "None" : outcome.value)));
    } else {
      frag.append(el("div", { class: "outcome error" },
        el("p", { class: "kind" }, `${outcome.type}${outcome.line ? `, line ${outcome.line}` : ""}`),
        outcome.code ? el("p", { class: "tag" }, outcome.code) : null,
        el("pre", {}, outcome.message)));
    }
    if (base) {
      const changes = diffLines(panelLines(base), panelLines(facts));
      const box = el("div", { class: "diff" }, el("h4", {}, "What changed from the base program"));
      if (!changes.length) box.append(el("p", { class: "none" }, "Nothing. Kedi sent the same request and got the same result."));
      else box.append(el("ol", {}, changes.slice(0, 80).map((c) => el("li", { class: c.kind }, c.text.trim()))));
      if (changes.length > 80) box.append(el("p", { class: "none" }, `and ${changes.length - 80} more changed lines`));
      frag.append(box);
    }
    frag.append(el("p", { class: "provenance" },
      `Computed offline by Kedi ${lesson.kedi} with a scripted model. This is Kedi's part of the request; how a provider's library packages it depends on the model.`,
      facts.synthetic ? " Some answers were synthetic placeholders." : ""));
    return frag;
  }

  // ------------------------------------------------------------------ the program pane

  function renderProgram(lab, variant, onSpot, pick) {
    const pre = el("div", { class: "code", role: "group", "aria-label": variant ? `Program with the change: ${plain(variant.label)}` : "Base program" });
    const lines = variant ? variant.lines : lab.lines;
    const spots = new Map();
    if (!variant) for (const v of lab.variants) {
      const list = spots.get(v.diff.spot) || [];
      list.push(v);
      spots.set(v.diff.spot, list);
    }
    const removedBefore = new Map();
    if (variant) for (const r of variant.diff.removed) {
      const list = removedBefore.get(r.before) || [];
      list.push(r.line);
      removedBefore.set(r.before, list);
    }
    const addRemoved = (index) => {
      for (const text of removedBefore.get(index) || []) {
        pre.append(el("div", { class: "ln removed", "aria-label": `removed line: ${text}` }, el("span", { class: "n" }, ""), el("span", { class: "c" }, text)));
      }
    };
    lines.forEach((htmlLine, i) => {
      addRemoved(i);
      const classes = ["ln"];
      if (variant && variant.diff.marks[i] === "added") classes.push("added");
      const spot = !variant && spots.get(i);
      if (spot && onSpot) classes.push("spot");
      if (pick) classes.push("pickable");
      const row = el("div", { class: classes.join(" ") }, el("span", { class: "n" }, String(i + 1)), el("span", { class: "c", html: htmlLine || " " }));
      if (spot && onSpot) {
        row.setAttribute("role", "button");
        row.setAttribute("tabindex", "0");
        row.setAttribute("aria-label", `Line ${i + 1}: change it (${spot.length} way${spot.length === 1 ? "" : "s"})`);
        const go = () => onSpot(spot, row);
        row.addEventListener("click", go);
        row.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
      }
      if (pick) {
        row.setAttribute("role", "button");
        row.setAttribute("tabindex", "0");
        row.setAttribute("aria-label", `Pick line ${i + 1}`);
        const choose = () => pick(i + 1, row);
        row.addEventListener("click", choose);
        row.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(); } });
      }
      pre.append(row);
    });
    if (variant) addRemoved(lines.length);
    return pre;
  }

  // ------------------------------------------------------------------ a lab

  function buildLab(lab, number) {
    const state = store.load(lab);
    state.guesses = state.guesses || {};
    const live = el("div", { class: "sr-only", "aria-live": "polite" });
    const section = el("section", { class: "lab", id: `lab-${lab.id}`, "aria-labelledby": `title-${lab.id}` });
    section.append(el("div", { class: "lab-head" },
      el("h2", { id: `title-${lab.id}` }, el("span", { class: "lab-id" }, `Lab ${lab.id}`), el("span", { html: lab.title })),
      el("div", { class: "lab-intro", html: lab.intro })));

    const predict = el("div", { class: "predict" });
    const programBox = el("div", { class: "program" });
    const wire = el("div", { class: "wire", role: "region", "aria-label": "What the model sees" });
    const chips = el("div", { class: "chips", role: "group", "aria-label": "Change one thing" });
    const changes = el("div", { class: "changes" }, el("p", { class: "changes-title" }, "Change one thing"), chips);
    const guessBox = el("div");
    const note = el("div", { "aria-live": "polite" });
    let current = null; // the variant shown, or null for the base
    let picked = state.picked ?? null;

    const left = el("div", {}, el("p", { class: "pane-title" }, "The program"), programBox, changes, guessBox, note);
    const right = el("div", {}, el("p", { class: "pane-title" }, "What the model sees"), wire);
    section.append(predict, el("div", { class: "bench" }, left, right), live);
    if (lab.takeaway) section.append(el("div", { class: "takeaway", html: lab.takeaway }));

    function showProgram(pick) {
      // Warnings are part of the reveal: before it, they would answer the prediction.
      const warnings = state.revealed ? (current ? current.facts : lab.facts).warnings || [] : [];
      put(programBox, [
        renderProgram(lab, current && !current.model_only ? current : null, state.revealed && !current ? spotChosen : null, pick),
        current && current.model_only ? el("p", { class: "same-program" }, "The program is the same; only the model's answers change.") : null,
        ...warnings.map((warning) => el("p", { class: "warning" },
          el("strong", {}, `Kedi's editor warns, line ${warning.line}`), ` (${warning.code}): `, warning.message)),
      ]);
    }

    function showWire(animate) {
      wire.classList.toggle("opening", Boolean(animate));
      if (!state.revealed) {
        wire.replaceChildren(el("div", { class: "sealed" }, el("div", {}, el("strong", {}, "Predict first"), "The request appears here once you answer, or skip.")));
        return;
      }
      wire.replaceChildren(renderFacts(current ? current.facts : lab.facts, current ? lab.facts : null));
    }

    function spotChosen(variants) {
      if (variants.length === 1) return choose(variants[0]);
      chips.querySelectorAll(".chip").forEach((chip) => chip.classList.toggle("suggest", variants.some((v) => v.id === chip.dataset.id)));
      const first = chips.querySelector(`.chip[data-id="${variants[0].id}"]`);
      if (first) first.focus();
      live.textContent = `This line can change ${variants.length} ways; they are highlighted in Change one thing.`;
    }

    function renderChips() {
      chips.replaceChildren(
        el("button", { class: "chip", type: "button", "aria-pressed": current === null ? "true" : "false", disabled: !state.revealed, onclick: () => choose(null) }, "Base program"),
        ...lab.variants.map((variant) => el("button", {
          class: "chip", type: "button", "data-id": variant.id, "aria-pressed": current && current.id === variant.id ? "true" : "false",
          disabled: !state.revealed, onclick: () => choose(variant),
        }, el("span", { html: variant.label }),
        state.guesses[variant.id] ? el("span", { class: "seen", "aria-label": "seen" }, "✓") : null)));
    }

    const GUESS_TEXT = { same: "The same result", different: "A different result", fails: "It fails before anything is sent" };

    function choose(variant) {
      guessBox.replaceChildren();
      if (variant && !state.guesses[variant.id]) {
        guessBox.append(el("div", { class: "guess" },
          el("p", {}, el("strong", {}, "Before you look: "), "what will this change do?"),
          el("div", { class: "actions" },
            ...Object.entries(GUESS_TEXT).map(([key, text]) => el("button", { class: "btn small", type: "button", onclick: () => { state.guesses[variant.id] = key; store.save(lab, state); apply(variant, key); } }, text)),
            el("button", { class: "btn quiet small", type: "button", onclick: () => { state.guesses[variant.id] = "skipped"; store.save(lab, state); apply(variant, "skipped"); } }, "Just show me"))));
        guessBox.querySelector("button").focus();
        return;
      }
      apply(variant, null);
    }

    function apply(variant, fresh) {
      current = variant;
      guessBox.replaceChildren();
      showProgram(null);
      showWire(true);
      renderChips();
      note.replaceChildren();
      if (!variant) { live.textContent = "Showing the base program."; return; }
      const said = state.guesses[variant.id];
      const actual = variant.guess;
      const parts = [];
      if (said && said !== "skipped") {
        const right = said === actual || (variant.also || []).includes(said);
        parts.push(el("p", { class: right ? "verdict right" : "verdict wrong" },
          right ? `You said: ${GUESS_TEXT[said].toLowerCase()}. Right.` : `You said: ${GUESS_TEXT[said].toLowerCase()}. It was: ${GUESS_TEXT[actual].toLowerCase()}.`));
      } else {
        parts.push(el("p", { class: "verdict" }, `${GUESS_TEXT[actual]}.`));
      }
      parts.push(el("div", { class: "explain", html: `<p>${variant.explain}</p>` }));
      note.replaceChildren(el("div", { class: "change-note" }, ...parts));
      live.textContent = `Changed: ${plain(variant.label)}. ${GUESS_TEXT[actual]}.`;
      if (fresh) renderChips();
    }

    // ---- the prediction
    const p = lab.prediction;
    const revealBtn = el("button", { class: "btn", type: "button", disabled: picked === null }, "Reveal");
    const skipBtn = el("button", { class: "btn quiet", type: "button" }, "Skip and show me");
    const verdict = el("div", { "aria-live": "polite" });
    let pickControl;

    function setPicked(value) {
      picked = value;
      revealBtn.disabled = picked === null || state.revealed;
    }

    if (p.kind === "choice") {
      pickControl = el("ul", { class: "choices" }, p.choices.map((choice, i) => el("li", {},
        el("button", { class: "choice", type: "button", "aria-pressed": picked === i ? "true" : "false", "data-i": i,
          onclick: (e) => { pickControl.querySelectorAll(".choice").forEach((b) => b.setAttribute("aria-pressed", "false")); e.currentTarget.setAttribute("aria-pressed", "true"); setPicked(i); } },
          el("span", { class: "key" }, LETTERS[i]), el("span", {}, el("span", { html: choice.text }), el("span", { class: "why", hidden: true, html: choice.why }))))));
    } else if (p.kind === "number") {
      const input = el("input", { type: "number", min: "0", max: "99", inputmode: "numeric", value: picked ?? "", "aria-label": "Your answer" });
      input.addEventListener("input", () => setPicked(input.value === "" ? null : Number(input.value)));
      const step = (d) => { input.value = String(Math.max(0, Number(input.value || 0) + d)); setPicked(Number(input.value)); };
      pickControl = el("div", { class: "number-pick" },
        el("button", { class: "btn small", type: "button", "aria-label": "One less", onclick: () => step(-1) }, "−"), input,
        el("button", { class: "btn small", type: "button", "aria-label": "One more", onclick: () => step(1) }, "+"));
    } else if (p.kind === "order") {
      let order = picked || p.items.map((item) => item.id);
      const label = (id) => p.items.find((item) => item.id === id).label;
      const draw = () => {
        pickControl.replaceChildren(...order.map((id, i) => el("li", {},
          el("span", {}, `${i + 1}. `, el("span", { html: label(id) })),
          el("button", { class: "btn small", type: "button", "aria-label": `Move ${plain(label(id))} up`, disabled: i === 0 || state.revealed, onclick: () => { [order[i - 1], order[i]] = [order[i], order[i - 1]]; draw(); setPicked(order.slice()); } }, "↑"),
          el("button", { class: "btn small", type: "button", "aria-label": `Move ${plain(label(id))} down`, disabled: i === order.length - 1 || state.revealed, onclick: () => { [order[i + 1], order[i]] = [order[i], order[i + 1]]; draw(); setPicked(order.slice()); } }, "↓"))));
      };
      pickControl = el("ol", { class: "order-list", "aria-label": "Put these in order" });
      draw();
    } else {
      pickControl = el("p", { class: "hint" }, "Click the line in the program where Kedi stops.");
    }

    function grade() {
      if (picked === null) return null;
      if (p.kind === "order") return JSON.stringify(picked) === JSON.stringify(p.answer);
      return picked === p.answer;
    }

    function answerText() {
      if (p.kind === "choice") return `${LETTERS[p.answer]}`;
      if (p.kind === "order") return p.answer.map((id) => plain(p.items.find((item) => item.id === id).label)).join(", then ");
      if (p.kind === "line") return `line ${p.answer}`;
      return String(p.answer);
    }

    function reveal(skipped, animate) {
      state.revealed = true;
      state.picked = skipped ? null : picked;
      state.skipped = Boolean(skipped);
      store.save(lab, state);
      revealBtn.disabled = true;
      skipBtn.hidden = true;
      if (p.kind === "choice") pickControl.querySelectorAll(".choice").forEach((button) => {
        const i = Number(button.dataset.i);
        button.disabled = true;
        if (i === p.answer) button.classList.add("is-answer");
        else if (i === state.picked) button.classList.add("is-wrong");
        const why = button.querySelector(".why");
        if (why && why.innerHTML) why.hidden = false;
      });
      if (p.kind === "number") pickControl.querySelectorAll("input, button").forEach((n) => (n.disabled = true));
      const right = state.skipped ? null : grade();
      put(verdict,
        el("p", { class: right === null ? "verdict" : right ? "verdict right" : "verdict wrong" },
          right === null ? `You skipped. The answer: ${answerText()}.` : right ? `Right: ${answerText()}.` : `Not quite. The answer: ${answerText()}.`),
        p.explain ? el("div", { class: "explain", html: `<p>${p.explain}</p>` }) : null,
        el("p", { class: "hint" }, "Now change one thing: click an underlined line or a chip, and guess before you look."));
      showProgram(null);
      showWire(animate);
      renderChips();
    }

    revealBtn.addEventListener("click", () => reveal(false, true));
    skipBtn.addEventListener("click", () => reveal(true, true));
    predict.append(el("p", { class: "predict-q" }, el("span", { html: p.question })), pickControl, el("div", { class: "actions" }, revealBtn, skipBtn), verdict);

    if (p.kind === "line" && !state.revealed) {
      showProgram((line, row) => {
        programBox.querySelectorAll(".ln").forEach((r) => r.classList.remove("picked"));
        row.classList.add("picked");
        setPicked(line);
      });
    } else {
      showProgram(null);
    }
    showWire(false);
    renderChips();
    if (state.revealed) {
      picked = state.picked ?? null;
      reveal(state.skipped, false);
    }
    return section;
  }

  // ------------------------------------------------------------------ the reverse lab

  function buildReverse(spec) {
    const lab = lesson.labs.find((l) => l.id === spec.lab);
    const key = { id: `${lesson.id}-reverse`, hash: lab.hash };
    const state = store.load(key);
    const verdict = el("div", { "aria-live": "polite" });
    const list = el("ul", { class: "choices" });
    const section = el("section", { class: "lab", "aria-labelledby": "reverse-title" },
      el("div", { class: "lab-head" }, el("h2", { id: "reverse-title" }, el("span", { class: "lab-id" }, "Work backwards"), "Which change did this?"),
        el("p", { html: spec.question })));
    const wire = el("div", { class: "wire", role: "region", "aria-label": "The requests to explain" }, renderFacts(spec.facts, null));
    const predict = el("div", { class: "predict" }, list, verdict);
    section.append(el("div", { class: "bench" }, predict, wire));
    const show = (pick) => {
      list.querySelectorAll(".choice").forEach((b) => {
        const i = Number(b.dataset.i);
        b.disabled = true;
        if (i === spec.answer) b.classList.add("is-answer");
        else if (i === pick) b.classList.add("is-wrong");
      });
      put(verdict, el("p", { class: pick === spec.answer ? "verdict right" : "verdict wrong" },
        pick === spec.answer ? "Right." : `Not quite: it was "${plain(spec.choices[spec.answer])}".`),
        spec.explain ? el("div", { class: "explain", html: `<p>${spec.explain}</p>` }) : null);
    };
    spec.choices.forEach((choice, i) => list.append(el("li", {}, el("button", {
      class: "choice", type: "button", "data-i": i,
      onclick: () => { state.picked = i; store.save(key, state); show(i); },
    }, el("span", { class: "key" }, LETTERS[i]), el("span", { html: choice })))));
    if (state.picked !== undefined) show(state.picked);
    return section;
  }

  // ------------------------------------------------------------------ the lesson

  root.append(
    el("header", { class: "lesson-head" },
      el("span", { class: "lesson-num", "aria-hidden": "true" }, String(lesson.number)),
      el("div", {}, el("h1", {}, el("span", { class: "sr-only" }, `Lesson ${lesson.number}: `), lesson.title), el("p", { class: "summary", html: lesson.summary }))),
    el("div", { class: "prose", html: lesson.intro }));
  lesson.labs.filter((lab) => !lab.optional).forEach((lab, i) => root.append(buildLab(lab, i + 1)));
  const optional = lesson.labs.filter((lab) => lab.optional);
  if (optional.length) {
    const fold = el("details", { class: "prose more" }, el("summary", {}, `More what-ifs (${optional.length})`));
    optional.forEach((lab, i) => fold.append(buildLab(lab, i + 1)));
    root.append(fold);
  }
  if (lesson.reverse) root.append(buildReverse(lesson.reverse));
  if (lesson.outro) root.append(el("div", { class: "prose lesson-outro", html: lesson.outro }));
  root.append(el("nav", { class: "lesson-nav", "aria-label": "Lessons" },
    lesson.previous ? el("a", { href: `../${lesson.previous.id}/index.html` }, `Previous: ${lesson.previous.title}`) : el("span"),
    el("a", { href: "../index.html" }, "All lessons"),
    lesson.next ? el("a", { href: `../${lesson.next.id}/index.html` }, `Next: ${lesson.next.title}`) : el("span")));
})();
