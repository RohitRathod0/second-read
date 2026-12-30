"use strict";
// Contract and model text only ever reaches the page as text nodes, never as HTML.

const $ = (id) => document.getElementById(id);
const ROUTES = {
  ready: { group: "Simple fixes", tag: "Simple fix", count: (n) => (n === 1 ? "1 simple fix" : `${n} simple fixes`) },
  escalate: { group: "Needs senior approval", tag: "Senior approval", count: (n) => `${n} need${n === 1 ? "s" : ""} senior approval` },
  needs_call: { group: "Needs your decision", tag: "Your decision", count: (n) => `${n} need${n === 1 ? "s" : ""} your decision` },
  meets: { group: "Meets the rules", tag: "Meets the rule" },
};
const TO_DECIDE = ["ready", "escalate", "needs_call"];
const PHASES = ["Reading the clauses", "Checking against the rules", "Looking for risks no rule covers", "Writing safer wording",
  "Getting a second opinion from another AI"];
const PHASE_OF = { Reviewer: 1, "Gap check": 2, Drafter: 3, "Second opinion": 4 };
const DONE = { accept: "Done: change accepted", keep: "Done: original kept", checked: "Done: checked" };

let samples = [], rules = {}, session = null;

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k === "onclick" || k === "oninput") node[k] = v;
    else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v === true ? "" : v);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const sentence = (t) => (/[.!?]$/.test(t.trim()) ? t : `${t}.`);
const say = (id, text) => { $(id).textContent = text; };
const motion = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");
const stacked = () => matchMedia("(max-width: 959px)").matches;

function goToStep(n) {
  for (const k of [1, 2, 3]) $(`step${k}`).hidden = k !== n;
  document.querySelectorAll("#stepper li").forEach((li) => {
    if (li.dataset.step === String(n)) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
  });
  document.body.classList.toggle("deciding", n === 3);
  $("bar").hidden = n !== 3;
  scrollTo(0, 0);
  $(`title${n}`).focus({ preventScroll: true });
}

// ---------- step 1: choose ----------

const source = () => document.querySelector('input[name="source"]:checked').value;
const sampleOf = (id) => samples.find((s) => s.id === id);

function drawChoice() {
  const which = source(), sample = sampleOf(which);
  $("panel-sample").hidden = ["upload", "paste"].includes(which);
  $("panel-upload").hidden = which !== "upload";
  $("panel-paste").hidden = which !== "paste";
  $("privacy").hidden = !["upload", "paste"].includes(which);
  $("preview").textContent = sample ? sample.text.trim() : "";
  $("preview").scrollTop = 0;
  say("choose-error", "");
}

/** The form to send, or an Error that says what is missing. */
function buildForm() {
  const which = source(), form = new FormData(), file = $("file").files[0], text = $("text").value;
  form.set("role", "Customer");
  if (which === "upload") {
    if (!file) throw new Error("Choose a Word or PDF file first.");
    if (file.size > 2 * 1024 * 1024) throw new Error("This file is larger than 2 MB.");
    form.set("file", file);
  } else if (which === "paste") {
    if (!text.trim()) throw new Error("Paste the contract text first.");
    form.set("text", text);
  } else form.set("sample", which);
  return { form, file: which === "upload" ? file : null };
}

function startOver() {
  if (session && session.items.some((i) => i.decision) && !confirm("Start over? Your decisions on this contract will be lost.")) return;
  session = null;
  goToStep(1);
}

function showSaved() {
  const sample = sampleOf(source());
  const s = sample && sample.review ? sample : sampleOf("northwind");
  if (!s || !s.review) return;
  decide(s.review, { saved: true, text: s.text, file: null, notices: [] });
}

// ---------- step 2: review ----------

let phase = 0;
function setPhase(n) {
  phase = n;
  $("phases").replaceChildren(...PHASES.map((name, k) => {
    const state = k < n ? "done" : k === n ? "now" : "next";
    return el("li", { class: state }, el("span", {}, name), el("span", {}, { done: "Done", now: "Working…", next: "" }[state]));
  }));
  if (n < PHASES.length) say("phase-now", `${PHASES[n]}, step ${n + 1} of ${PHASES.length}`);
}

function onStep(line) {
  const at = PHASE_OF[line.agent];
  // Never step backwards: a second draft counts as part of the second opinion.
  if (at !== undefined) setPhase(Math.max(phase === PHASES.length ? PHASES.length - 1 : phase, at + (line.done ? 1 : 0)));
}

async function post(url, form) {
  let r;
  try { r = await fetch(url, { method: "POST", body: form }); }
  catch { throw new Error("The server could not be reached. Check your connection and try again."); }
  if (r.ok) return r;
  let message = "Something went wrong. Please try again.";
  try { message = (await r.json()).error || message; } catch { /* not JSON */ }
  throw new Error(message);
}

async function readReview(form) {
  const r = await post("/api/review", form);
  const reader = r.body.getReader(), decoder = new TextDecoder();
  let rest = "", result = null;
  const take = (raw) => {
    if (!raw.trim()) return;
    const line = JSON.parse(raw);
    if (line.type === "step") onStep(line);
    else if (line.type === "error") throw new Error(line.message);
    else result = line;
  };
  try {
    for (;;) {
      const { value, done } = await reader.read();
      rest += decoder.decode(value, { stream: !done });
      const lines = rest.split("\n");
      rest = lines.pop();
      lines.forEach(take);
      if (done) break;
    }
    take(rest);
  } catch (e) {
    if (e instanceof TypeError || e instanceof SyntaxError) throw new Error("The connection dropped before the review finished.");
    throw e;
  }
  if (!result) throw new Error("The review stopped before it finished.");
  return result;
}

let running = false;
async function runReview() {
  if (running) return;
  let job;
  say("choose-error", "");
  try { job = buildForm(); } catch (e) { goToStep(1); say("choose-error", e.message); return; }
  running = true;
  session = null;
  say("title2", "Reviewing the contract");
  say("review-error", "");
  $("working").hidden = false;
  $("failed").hidden = true;
  setPhase(0);
  goToStep(2);
  try {
    const result = await readReview(job.form);
    decide(result.review, { saved: false, text: result.text, file: job.file, notices: result.notices });
  } catch (e) {
    say("title2", "The review did not finish");
    $("working").hidden = true;
    $("failed").hidden = false;
    say("review-error", e.message);
    $("again").focus();
  } finally { running = false; }
}

// ---------- step 3: understanding a review ----------

const plain = (s) => s.replace(/[\u2018\u2019]/g, "'").replace(/[\u201c\u201d]/g, '"').replace(/[\u00a0\n\t]/g, " ").replace(/[\u2011\u2013]/g, "-").toLowerCase();

function locate(text, quote) {
  if (!quote.trim()) return null;
  let at = text.indexOf(quote);
  if (at < 0) at = plain(text).indexOf(plain(quote));
  return at < 0 ? null : [at, at + quote.length];
}
const overlap = (a, b) => (a && b ? Math.min(a[1], b[1]) - Math.max(a[0], b[0]) : 0);

function makeSession(review, extra) {
  const clauses = Object.fromEntries(review.clauses.map((c) => [c.id, c]));
  const items = review.findings.map((f) => {
    const clause = clauses[f.clause_id], span = clause ? locate(clause.text, f.quote) : null;
    return { ...f, clause, span, also: f.also || [], template: f.replacement || "", fills: {}, decision: null,
      name: f.rule_id ? f.title : "Risk no rule covers", editable: Boolean(span) && f.route !== "meets" };
  });
  const order = [...TO_DECIDE, "meets"];
  items.sort((a, b) => order.indexOf(a.route) - order.indexOf(b.route)); // stable, so each group keeps its order
  return { review, items, todo: items.filter((i) => i.route !== "meets"), ...extra };
}
const whereOf = (i) => (i.clause ? `Clause ${i.clause_id}` : "Not in the contract");

// A blank looks like [JURISDICTION]. Each one becomes a question with its own field.
const BLANK = /\[([^[\]]+)\]/g;
function blanksIn(template) {
  const seen = {}, out = [];
  for (const m of template.matchAll(BLANK)) {
    const name = m[1].toLowerCase().replace(/_/g, " ").trim(), after = template.slice(m.index + m[0].length);
    const number = /^number\b/.test(name);
    if (!number && seen[name]) { seen[name].at.push(m.index); continue; }
    const unit = (name.match(/^number (?:of )?(.+)/) || after.match(/^\s*((?:business |calendar )?(?:days?|weeks?|months?|years?))\b/) || [])[1];
    const label = number ? (/^\s*(%|per\s?cent)/.test(after) ? "What percentage?" : unit ? `How many ${unit}?` : "What number?")
      : `${/^(amount|rate|percentage|price|date|period|fee|cap)\b/.test(name) ? "What" : "Which"} ${name}?`;
    out.push(seen[name] = { label, at: [m.index] });
  }
  return out;
}
/** The wording with every answered blank filled in. */
function wordingOf(i) {
  const values = {};
  blanksIn(i.template).forEach((b, n) => b.at.forEach((at) => { values[at] = (i.fills[n] || "").trim(); }));
  return i.template.replace(BLANK, (blank, _, at) => values[at] || blank).trim();
}

/** Why this change cannot be accepted, or "". */
function blocked(s, i) {
  const w = wordingOf(i);
  if (!w) return "There is no suggested wording. Choose Edit wording to write your own.";
  if (blanksIn(w).length) return blanksIn(i.template).length > 1 ? "Answer the questions above to accept this change." : "Answer the question above to accept this change.";
  if (w.includes("[")) return "Remove the [ bracket from the wording to accept this change.";
  if (w === i.quote.trim()) return "This is the same as the contract. Edit it, or keep the original.";
  const clash = s.items.find((o) => o !== i && o.decision === "accept" && o.clause_id === i.clause_id && overlap(o.span, i.span) > 0);
  return clash ? `You already accepted a change to the same words, under ${clash.name}. Undo that one first.` : "";
}

/** Word-by-word difference as text, <del> and <ins> nodes. */
function diff(before, after) {
  const a = before.match(/\S+\s*/g) || [], b = after.match(/\S+\s*/g) || [];
  const same = (x, y) => x.trim() === y.trim();
  if (a.length * b.length > 1e6) return [el("del", {}, before), " ", el("ins", {}, after)];
  const t = Array.from({ length: a.length + 1 }, () => new Uint32Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      t[i][j] = same(a[i], b[j]) ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
  const out = [];
  let gone = "", added = "", i = 0, j = 0;
  const flush = () => {
    for (const [tag, words] of [["del", gone], ["ins", added]])
      if (words) out.push(el(tag, {}, el("span", { class: "vh" }, tag === "del" ? "removed: " : "added: "), words.trimEnd()), " ");
    gone = added = "";
  };
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && same(a[i], b[j])) { flush(); out.push(b[j].trimEnd() + " "); i++; j++; }
    else if (j >= b.length || (i < a.length && t[i + 1][j] >= t[i][j + 1])) gone += a[i++].trimEnd() + " ";
    else added += b[j++].trimEnd() + " ";
  }
  flush();
  return out;
}

// ---------- step 3: the two panes ----------

function setView(view) {
  $("panes").dataset.view = view;
  document.querySelectorAll("#views button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
}

function inView(node, pane) {
  const a = node.getBoundingClientRect(), b = pane.getBoundingClientRect();
  return a.top >= b.top && a.bottom <= b.bottom;
}

/** Mark a finding's words in the contract. On a wide screen the contract scrolls to them if they are out of view. */
function markTerm(i, travel) {
  document.querySelectorAll(".term.active").forEach((n) => n.classList.remove("active"));
  const term = i.home && $(i.home);
  if (!term) return;
  document.querySelectorAll(`.term[data-id="${CSS.escape(i.id)}"]`).forEach((n) => n.classList.add("active"));
  if (stacked()) {
    if (!travel) return;
    setView("contract");
    term.scrollIntoView({ block: "center", behavior: motion() });
  } else if (!inView(term, $("contract"))) $("contract").scrollTo({ top: Math.max(0, term.offsetTop - $("contract").clientHeight / 3), behavior: motion() });
  if (travel) term.focus({ preventScroll: true });
}

/** Open one card and close the others. move: also bring it into view and focus it. */
function openCard(i, move) {
  for (const o of session.todo) o.setOpen(o === i);
  if (!i) return;
  setView(move ? "cards" : $("panes").dataset.view);
  markTerm(i, false);
  if (!move) return;
  i.head.focus({ preventScroll: true });
  i.card.scrollIntoView({ block: "start", behavior: motion() });
}

function drawContract(s) {
  $("clauses").replaceChildren(...s.review.clauses.map((c) => {
    const here = s.items.filter((i) => i.clause_id === c.id);
    const spans = here.filter((i) => i.span); // findings to decide come before ones that meet a rule
    const cuts = [...new Set([0, c.text.length, ...spans.flatMap((i) => i.span)])].sort((a, b) => a - b);
    const pieces = [];
    for (let n = 0; n + 1 < cuts.length; n++) {
      const owner = spans.find((i) => i.span[0] <= cuts[n] && cuts[n + 1] <= i.span[1]);
      const last = pieces[pieces.length - 1];
      if (last && last.owner === owner) last.end = cuts[n + 1];
      else pieces.push({ owner, start: cuts[n], end: cuts[n + 1] });
    }
    const p = el("p", { class: "clause" });
    for (const [n, { owner, start, end }] of pieces.entries()) {
      const words = c.text.slice(start, end);
      if (!owner || !words.trim()) { p.append(words); continue; }
      const id = owner.home ? null : (owner.home = `term-${owner.id}`), more = pieces.slice(n + 1).some((o) => o.owner === owner);
      p.append(el("a", { class: `term ${owner.route}`, id, "data-id": owner.id, href: `#card-${owner.id}`, onclick: (e) => { e.preventDefault(); showFinding(owner); } },
        words, more ? null : el("span", { class: "tag" }, ROUTES[owner.route].tag)));
    }
    const outcome = here.length ? here.map((i) => `${i.name}: ${ROUTES[i.route].tag}`).join("; ") : "No playbook rule applies";
    return el("section", { "aria-label": c.id === "0" ? "Opening" : `Clause ${c.id}` }, p, el("p", { class: "outcome" }, outcome));
  }));
}

function showFinding(i) {
  if (i.route !== "meets") return openCard(i, true);
  setView("cards");
  markTerm(i, false);
  $(`card-${i.id}`).focus({ preventScroll: true });
  $(`card-${i.id}`).scrollIntoView({ block: "center", behavior: motion() });
}

// ---------- step 3: one card ----------

function drawCard(s, i) {
  const id = `card-${i.id}`;
  const status = el("span", { class: "done" });
  const problem = i.reason.match(/^.*?[.!?](?=\s|$)/)?.[0] || i.reason;
  i.head = el("button", { type: "button", class: "head", "aria-expanded": "false", "aria-controls": `${id}-body`,
    onclick: () => openCard(i.head.getAttribute("aria-expanded") === "true" ? null : i) },
  el("span", { class: "where" }, el("span", {}, [whereOf(i), i.severity].filter(Boolean).join(" · ")), status),
  el("span", { class: "title" }, i.name), el("span", { class: "line" }, problem));
  const body = el("div", { class: "body", id: `${id}-body`, hidden: true });
  i.card = el("article", { class: `card ${i.route}`, id }, el("h4", {}, i.head), body);
  i.setOpen = (open) => {
    body.hidden = !open;
    i.head.setAttribute("aria-expanded", String(open));
    i.card.classList.toggle("open", open);
    if (open) drawBody(s, i, body);
  };
  i.showStatus = () => { status.textContent = i.decision ? DONE[i.decision] : ""; };
  return i.card;
}

function drawBody(s, i, body) {
  const about = el("div", {}, el("h5", {}, "Problem"), el("p", {}, sentence(i.reason)));
  if (i.also.length) about.append(el("p", {}, i.also.map(sentence).join(" ")));
  if (i.route === "needs_call" && i.why_route !== i.reason) about.append(el("p", {}, sentence(i.why_route)));
  if (i.home) about.append(el("a", { href: `#${i.home}`, onclick: (e) => { e.preventDefault(); markTerm(i, true); } }, "Show in the contract"));
  body.replaceChildren(about);
  if (i.editable) drawChange(s, i, body);
  else {
    if (i.quote) body.append(el("div", {}, el("h5", {}, "The AI quoted"), el("p", { class: "diff" }, i.quote)));
    body.append(i.decision ? decisionRow(s, i) : el("div", { class: "actions" },
      el("button", { type: "button", class: "primary", onclick: () => settle(s, i, "checked") }, "Mark as checked")));
  }
  body.append(drawReasons(s, i));
}

function drawChange(s, i, body) {
  const heading = el("h5"), view = el("p", { class: "diff" }), label = el("p", { class: "quiet" });
  const blanks = el("div", { class: "blanks" }), off = el("p", { class: "why-off", id: `off-${i.id}` });
  const accept = el("button", { type: "button", class: "primary", "aria-describedby": off.id, onclick: () => { if (!blocked(s, i)) settle(s, i, "accept"); } }, "Accept change");
  const refresh = () => {
    const w = wordingOf(i), why = i.decision ? "" : blocked(s, i);
    heading.textContent = w ? "Suggested change" : "The contract says";
    label.textContent = w && !i.rule_id ? "Suggestion, not backed by a playbook rule" : "";
    view.replaceChildren(...(w ? diff(i.quote, w) : [i.quote]));
    off.textContent = why;
    accept.setAttribute("aria-disabled", String(Boolean(why)));
  };
  const askBlanks = () => blanks.replaceChildren(...blanksIn(i.template).map((b, n) => {
    const field = el("input", { type: "text", id: `blank-${i.id}-${n}`, autocomplete: "off", oninput: () => { i.fills[n] = field.value; refresh(); } });
    field.value = i.fills[n] || "";
    return el("div", {}, el("label", { class: "label", for: field.id }, b.label), field);
  }));
  body.append(el("div", {}, heading, label, view));
  if (i.decision) { refresh(); body.append(decisionRow(s, i)); return; }

  const box = el("textarea", { id: `edit-${i.id}`, rows: "3", oninput: () => { i.template = box.value; i.fills = {}; askBlanks(); refresh(); } });
  const editor = el("div", { hidden: true }, el("label", { class: "label", for: box.id }, "New wording"), box);
  const edit = el("button", { type: "button", "aria-expanded": "false", "aria-controls": `editor-${i.id}`, onclick: () => {
    editor.hidden = !editor.hidden;
    edit.setAttribute("aria-expanded", String(!editor.hidden));
    if (editor.hidden) return;
    i.template = box.value = wordingOf(i) || i.quote; // start from what is on screen
    i.fills = {};
    askBlanks();
    refresh();
    box.focus();
  } }, "Edit wording");
  editor.id = `editor-${i.id}`;
  askBlanks();
  refresh();
  body.append(blanks, editor,
    i.route === "escalate" ? el("p", { class: "quiet" }, "Get senior approval before you accept this change.") : "",
    off, el("div", { class: "actions" }, accept, el("button", { type: "button", onclick: () => settle(s, i, "keep") }, "Keep original"), edit));
}

const decisionRow = (s, i) => el("div", { class: "actions" }, el("span", { class: "decision" }, DONE[i.decision]),
  el("button", { type: "button", onclick: () => { i.decision = null; i.showStatus(); drawBar(s); openCard(i, true); } }, "Undo"));

function drawReasons(s, i) {
  const word = (c) => (c.passed === true ? "Passed" : c.passed === false ? "Failed" : "Does not apply");
  const models = s.review.models, rows = i.checks.map((c) => el("li", {}, el("strong", {}, `${word(c)}: `), `${c.name}. ${sentence(c.note)}`));
  if (i.route !== "needs_call") rows.unshift(el("li", {}, sentence(i.why_route)));
  if (rules[i.rule_id]) rows.push(el("li", {}, el("strong", {}, "Playbook rule: "), rules[i.rule_id]));
  rows.push(el("li", {}, el("strong", {}, "AI models: "), `reviewed by ${models.main}, second opinion from ${models.check}.`));
  return el("details", {}, el("summary", {}, "Why the AI says this"), el("ul", { class: "reasons" }, ...rows));
}

function settle(s, i, choice) {
  i.decision = choice;
  i.showStatus();
  drawBar(s);
  const at = s.todo.indexOf(i), next = [...s.todo.slice(at + 1), ...s.todo.slice(0, at)].find((o) => !o.decision);
  if (next) return openCard(next, true);
  openCard(null);
  $("download").focus();
}

// ---------- step 3: the whole page ----------

function drawFindings(s) {
  const groups = TO_DECIDE.map((route) => [route, s.todo.filter((i) => i.route === route)]).filter(([, mine]) => mine.length)
    .map(([route, mine]) => el("section", { class: "group", "aria-label": ROUTES[route].group },
      el("h3", {}, `${ROUTES[route].group} (${mine.length})`), ...mine.map((i) => drawCard(s, i))));
  const fine = s.items.filter((i) => i.route === "meets");
  if (fine.length) groups.push(el("section", { class: "group", "aria-label": ROUTES.meets.group }, el("h3", {}, `${ROUTES.meets.group} (${fine.length})`),
    el("ul", { class: "fine" }, ...fine.map((i) => el("li", { id: `card-${i.id}`, tabindex: "-1" }, el("strong", {}, `${i.name}, ${whereOf(i)}. `), sentence(i.reason))))));
  $("findings").replaceChildren(...groups);
}

function drawBar(s, note) {
  const accepted = s.todo.filter((i) => i.decision === "accept").length;
  say("decided", s.todo.length ? `${s.todo.filter((i) => i.decision).length} of ${s.todo.length} decided` : "Nothing to decide");
  $("download").setAttribute("aria-disabled", String(!accepted));
  say("bar-note", note || (accepted ? `${plural(accepted, "change")} accepted`
    : s.todo.some((i) => i.editable) ? "Accept a change to turn on the download." : "There are no changes to download."));
}

function decide(review, extra) {
  const s = session = makeSession(review, extra);
  const parts = TO_DECIDE.map((r) => [r, s.todo.filter((i) => i.route === r).length]).filter(([, n]) => n).map(([r, n]) => ROUTES[r].count(n));
  say("title3", s.todo.length ? `${plural(s.todo.length, "thing")} to look at: ${parts.join(", ")}.` : "Nothing to change. Every rule we checked is met.");
  $("origin").replaceChildren(...(s.saved ? [el("strong", {}, "Saved example, not live"), `. Made on ${review.created}.`]
    : [`Live review, finished in ${plural(Math.round(review.seconds), "second")}.`]));
  $("notices").replaceChildren(...[...(s.notices || []), ...review.warnings].map((n) => el("li", {}, n)));
  setView("cards");
  drawContract(s);
  drawFindings(s);
  drawBar(s);
  goToStep(3);
  $("contract").scrollTop = $("findings").scrollTop = 0;
  if (s.todo.length) openCard(s.todo[0], false);
}

async function download() {
  const s = session, accepted = s.todo.filter((i) => i.decision === "accept");
  if (!accepted.length) return;
  const form = new FormData();
  if (s.file) form.set("file", s.file); else form.set("text", s.text);
  form.set("edits", JSON.stringify(accepted.map((i) => ({ id: i.id, clause_id: i.clause_id, quote: i.quote, replacement: wordingOf(i) }))));
  try {
    const r = await post("/api/export", form);
    const missed = (r.headers.get("X-Not-Placed") || "").split(",").filter(Boolean);
    const url = URL.createObjectURL(await r.blob());
    const a = el("a", { href: url, download: "redlined-contract.docx" });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    drawBar(s, missed.length ? `Downloaded, but ${plural(missed.length, "change")} could not be placed: `
      + missed.map((id) => s.items.find((i) => i.id === id)).filter(Boolean).map((i) => `${i.name} (${whereOf(i)})`).join(", ") + "."
      : `Downloaded with ${plural(accepted.length, "tracked change")}.`);
  } catch (e) { drawBar(s, e.message); }
}

// ---------- start ----------

$("choose").addEventListener("submit", (e) => { e.preventDefault(); runReview(); });
$("choose").addEventListener("change", (e) => { if (e.target.name === "source") drawChoice(); else say("choose-error", ""); });
$("again").addEventListener("click", runReview);
$("download").addEventListener("click", download);
document.querySelectorAll(".see-saved").forEach((b) => b.addEventListener("click", showSaved));
document.querySelectorAll(".start-over").forEach((b) => b.addEventListener("click", startOver));
document.querySelectorAll("#views button").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));

(async () => {
  document.querySelector("#stepper li").setAttribute("aria-current", "step");
  try {
    const r = await fetch("/api/samples");
    if (!r.ok) throw new Error();
    ({ samples, rules } = await r.json());
    drawChoice();
  } catch { say("choose-error", "The page could not load its samples. Please reload."); }
})();
