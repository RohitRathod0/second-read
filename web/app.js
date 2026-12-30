"use strict";
// Contract and model text only ever reaches the page as text nodes, never as HTML.

const $ = (id) => document.getElementById(id);
const ROUTES = {
  ready: { name: "Ready to accept", tag: "Ready", blurb: "Sure, and the rule is routine" },
  escalate: { name: "Escalate", tag: "Escalate", blurb: "Sure, but a senior person must approve" },
  needs_call: { name: "Needs your call", tag: "Your call", blurb: "Not sure, and says why" },
  meets: { name: "Meets the playbook", tag: "Meets", blurb: "" },
};
const TO_DECIDE = ["ready", "escalate", "needs_call"];

let samples = [], rules = {}, filter = null, busy = false;
const sessions = {}; // one per contract source, so switching back keeps your decisions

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
const current = () => sessions[$("source").value];
const say = (id, text) => { $(id).replaceChildren(...(text ? [text] : [])); };

// ---------- understanding a review ----------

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
  const items = review.findings.map((f) => ({
    ...f, clause: clauses[f.clause_id], span: f.clause_id ? locate(clauses[f.clause_id].text, f.quote) : null,
    wording: f.replacement, decision: null, twin: null,
  }));
  for (const i of items.filter((x) => !x.rule_id && x.span)) {
    const near = items.filter((r) => r.rule_id && r.clause_id === i.clause_id && overlap(r.span, i.span) > 0);
    i.twin = near.sort((a, b) => overlap(b.span, i.span) - overlap(a.span, i.span))[0] || null;
  }
  for (const i of items) i.editable = Boolean(i.span) && !i.twin && i.route !== "meets";
  return { review, items, ...extra };
}
const titleOf = (i) => (i.twin ? "Also check in this clause" : i.title);
const whereOf = (i) => (i.clause ? `Clause ${i.clause_id}` : "Not found in the contract");

/** Why this wording cannot be accepted, or "". */
function blocked(s, i) {
  const w = i.wording.trim();
  if (!w) return "Write the new wording before you accept.";
  if (w.includes("[")) return "Fill in the blank in [brackets] before you accept.";
  if (w === i.quote.trim()) return "This is the same as the contract. Change it, or keep the original.";
  const clash = s.items.find((o) => o !== i && o.decision === "accept" && o.clause_id === i.clause_id && overlap(o.span, i.span) > 0);
  return clash ? `You already accepted an edit to the same words, under ${titleOf(clash)}. Undo that one first.` : "";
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

// ---------- moving between the two panes ----------

function goTo(id) {
  let target = $(id);
  if (!target) return;
  if (target.closest("[hidden]")) setFilter(null);
  target = $(id);
  const box = target.closest("details");
  if (box) box.open = true;
  document.querySelectorAll(".active").forEach((n) => n.classList.remove("active"));
  target.classList.add("active");
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: target.offsetHeight > innerHeight / 2 ? "start" : "center", behavior: still ? "auto" : "smooth" });
}
const jump = (id) => (e) => { e.preventDefault(); goTo(id); };

// ---------- drawing ----------

function drawContract(s) {
  const home = {}; // finding id -> id of the element that shows it in the contract
  $("clauses").replaceChildren(...s.review.clauses.map((c) => {
    const here = s.items.filter((i) => i.clause_id === c.id);
    const spans = here.filter((i) => i.span).sort((a, b) => Boolean(a.twin) - Boolean(b.twin));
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
      const id = home[owner.id] ? null : (home[owner.id] = `term-${owner.id}`);
      p.append(el("a", { class: `term ${owner.route}`, id, href: `#card-${owner.id}`, onclick: jump(`card-${owner.id}`) },
        words, pieces.slice(n + 1).some((o) => o.owner === owner) ? null : el("span", { class: "tag" }, ROUTES[owner.route].tag)));
    }
    const outcome = here.length ? here.map((i) => `${titleOf(i)}: ${ROUTES[i.route].name}`).join("; ") : "No playbook rule applies";
    return el("section", { "aria-label": c.id === "0" ? "Opening" : `Clause ${c.id}` }, p, el("p", { class: "outcome" }, outcome));
  }));
  for (const i of s.items) i.home = home[i.id] || (i.twin && home[i.twin.id]) || null;
}

function drawCard(s, i) {
  const title = titleOf(i), id = `card-${i.id}`;
  const card = el("article", { class: `card ${i.route}`, id, tabindex: "-1", "aria-labelledby": `${id}-title` });
  const link = i.home ? el("a", { href: `#${i.home}`, onclick: jump(i.home) }, `${whereOf(i)}, show in contract`) : el("span", {}, whereOf(i));
  card.append(el("p", { class: "meta" }, el("span", { class: "route" }, ROUTES[i.route].name), link),
    el("h4", { id: `${id}-title` }, title), el("p", {}, sentence(i.reason)));
  if (i.twin) card.append(el("p", {}, `This wording overlaps the ${i.twin.title} finding in the same clause. Read both${i.twin.editable ? ", and make any change there" : " before you decide"}.`));
  else if (i.why_route !== i.reason) card.append(el("p", {}, el("strong", {}, "Why it is here: "), sentence(i.why_route)));

  if (i.editable) drawEditor(s, i, card, title);
  else {
    if (i.quote) card.append(el("p", { class: "caption" }, i.span ? "Contract says" : "The agent quoted"), el("p", { class: "diff" }, i.quote));
    if (i.route !== "meets") drawActions(s, i, card, title);
  }
  if (i.checks.length || rules[i.rule_id]) {
    const word = (c) => (c.passed === true ? "Passed" : c.passed === false ? "Failed" : "Does not apply");
    card.append(el("details", {}, el("summary", {}, "Why the agent decided this"),
      el("ul", {}, ...i.checks.map((c) => el("li", {}, el("strong", {}, `${word(c)}: `), `${c.name}. ${c.note}.`))),
      rules[i.rule_id] ? el("p", { class: "rule" }, `Playbook rule: ${rules[i.rule_id]}`) : null));
  }
  card.addEventListener("click", (e) => {
    if (i.home && !e.target.closest("a, button, textarea, label, details") && !String(getSelection())) goTo(i.home);
  });
  return card;
}

function drawEditor(s, i, card, title) {
  const caption = el("p", { class: "caption" }), view = el("p", { class: "diff" });
  const box = el("textarea", { id: `new-${i.id}`, rows: "3", placeholder: "The agent proposes no wording here. Write your own if you want a change." });
  box.value = i.wording;
  const redraw = () => {
    caption.textContent = i.wording.trim() ? "Change to the contract" : "Contract says";
    view.replaceChildren(...(i.wording.trim() ? diff(i.quote, i.wording) : [i.quote]));
  };
  redraw();
  card.append(caption, view,
    el("div", {}, el("label", { for: `new-${i.id}` }, "New wording (you can edit it)", el("span", { class: "vh" }, ` for ${title}`)), box));
  const refresh = drawActions(s, i, card, title, box);
  box.oninput = () => { i.wording = box.value; redraw(); refresh(); };
}

/** The decision buttons. Returns a function that updates them after the wording changes. */
function drawActions(s, i, card, title, box) {
  const note = el("p", { class: "note", id: `note-${i.id}` }), row = el("div", { class: "actions" });
  const forCard = () => el("span", { class: "vh" }, ` for ${title}, ${whereOf(i)}`);
  const decide = (choice) => () => {
    if (choice === "accept" && blocked(s, i)) return refresh();
    i.decision = choice;
    s.items.forEach((o) => o.refresh && o.refresh());
    drawBar(s);
    row.querySelector("button").focus();
  };
  const refresh = () => {
    const why = i.editable && i.decision !== "accept" ? blocked(s, i) : "";
    // An empty box is normal when the agent proposes nothing, so the reason stays quiet once you keep the original.
    note.textContent = i.decision ? "" : why;
    if (box) box.readOnly = Boolean(i.decision);
    const kind = `${i.decision}|${Boolean(why)}`;
    if (row.dataset.kind === kind) return;
    row.dataset.kind = kind;
    if (i.decision) {
      const done = { accept: "Accepted", keep: "Keeping the original", checked: "Checked" }[i.decision];
      row.replaceChildren(el("span", { class: "decision" }, done), el("button", { type: "button", onclick: decide(null) }, "Undo", forCard()));
    } else if (i.editable) {
      const accept = i.route === "escalate" ? "Accept, senior approval given" : "Accept";
      row.replaceChildren(
        el("button", { type: "button", class: "primary", "aria-disabled": why ? "true" : null, "aria-describedby": note.id, onclick: decide("accept") }, accept, forCard()),
        el("button", { type: "button", onclick: decide("keep") }, "Keep original", forCard()));
    } else row.replaceChildren(el("button", { type: "button", onclick: decide("checked") }, "Mark as checked", forCard()));
  };
  i.refresh = refresh;
  card.append(note, row);
  refresh();
  return refresh;
}

function drawCards(s) {
  const groups = TO_DECIDE.map((route) => {
    const mine = s.items.filter((i) => i.route === route);
    return el("section", { class: "group", "data-route": route, "aria-label": ROUTES[route].name },
      el("h3", {}, `${ROUTES[route].name} (${mine.length})`),
      ...(mine.length ? mine.map((i) => drawCard(s, i)) : [el("p", { class: "quiet" }, "Nothing here.")]));
  });
  const fine = s.items.filter((i) => i.route === "meets");
  if (fine.length) groups.push(el("details", { class: "group", "data-route": "meets" },
    el("summary", {}, `Meets the playbook (${fine.length})`), ...fine.map((i) => drawCard(s, i))));
  $("cards").replaceChildren(...groups);
}

function setFilter(route) {
  filter = route;
  document.querySelectorAll("#counts button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.route === route)));
  document.querySelectorAll("#cards > .group").forEach((g) => { g.hidden = Boolean(route) && g.dataset.route !== route; });
  $("filter-note").hidden = !route;
  if (route) $("filter-note").replaceChildren(`Showing only “${ROUTES[route].name}”. `, el("button", { type: "button", onclick: () => { setFilter(null); $("findings").focus(); } }, "Show all"));
}

function drawCounts(s) {
  $("counts").replaceChildren(...TO_DECIDE.map((route) => el("button", {
    type: "button", class: route, "data-route": route, "aria-pressed": "false",
    onclick: () => {
      setFilter(filter === route ? null : route);
      $("findings").scrollTop = 0;
      if (matchMedia("(max-width: 959px)").matches) $("findings").scrollIntoView();
    },
  }, el("span", { class: "n" }, String(s.items.filter((i) => i.route === route).length)),
  el("span", { class: "name" }, ROUTES[route].name), el("span", { class: "blurb" }, ROUTES[route].blurb))));
}

function drawBar(s) {
  const all = s.items.filter((i) => TO_DECIDE.includes(i.route)), accepted = all.filter((i) => i.decision === "accept").length;
  $("decided").replaceChildren(all.length ? `${all.filter((i) => i.decision).length} of ${all.length} decided` : "Nothing to decide",
    el("span", {}, accepted ? ` · ${plural(accepted, "edit")} accepted`
      : all.some((i) => i.editable) ? " · accept an edit to download the Word file" : " · there are no edits to download"));
  $("download").setAttribute("aria-disabled", String(!accepted));
  say("bar-note", "");
}

function drawStatus(s) {
  const { review } = s;
  const what = s.saved ? [el("strong", {}, "Saved run"), ` from ${review.created}. This is not a live review.`]
    : [el("strong", {}, "Live review"), ` of ${s.name}, finished in ${Math.round(review.seconds)} seconds.`];
  $("status").replaceChildren(...what, ` Reviewed by ${review.models.main}, checked by ${review.models.check}.`);
  const notes = [...(s.notices || []), ...review.warnings];
  if (review.role !== $("role").value) notes.push(`These results are for Zycus as the ${review.role}. Press Review contract to run it with Zycus as the ${$("role").value}.`);
  $("notices").replaceChildren(...notes.map((n) => el("li", {}, n)));
}

function draw() {
  const source = $("source").value, s = current();
  $("upload").hidden = source !== "upload";
  $("paste").hidden = source !== "paste";
  $("privacy").hidden = !["upload", "paste"].includes(source);
  $("results").hidden = $("bar").hidden = !s;
  $("notices").replaceChildren();
  if (!s) {
    say("status", source === "upload" ? "Choose a Word file, then press Review contract."
      : source === "paste" ? "Paste the contract text, then press Review contract." : "There is no saved run for this contract. Press Review contract.");
    return;
  }
  drawStatus(s);
  drawCounts(s);
  drawContract(s);
  drawCards(s);
  setFilter(null);
  drawBar(s);
}

// ---------- talking to the server ----------

async function post(url, form) {
  let r;
  try { r = await fetch(url, { method: "POST", body: form }); }
  catch { throw new Error("The server could not be reached. Check your connection and try again."); }
  if (r.ok) return r;
  let message = "Something went wrong. Please try again.";
  try { message = (await r.json()).error || message; } catch { /* not JSON */ }
  throw new Error(message);
}

function addStep(line) {
  const text = `${line.agent} ${line.text}`, last = $("steps").lastElementChild;
  if (last && last.dataset.text === text) return;
  const li = el("li", {}, text);
  li.dataset.text = text;
  $("steps").append(li);
}

async function runReview() {
  const source = $("source").value, form = new FormData();
  const file = $("file").files[0], text = $("text").value;
  form.set("role", $("role").value);
  if (source === "upload") {
    if (!file) throw new Error("Choose a Word file first.");
    if (file.size > 2 * 1024 * 1024) throw new Error("This file is larger than 2 MB.");
    form.set("file", file);
  } else if (source === "paste") {
    if (!text.trim()) throw new Error("Paste the contract text first.");
    form.set("text", text);
  } else form.set("sample", source);

  setBusy(true);
  const r = await post("/api/review", form);
  const reader = r.body.getReader(), decoder = new TextDecoder();
  let rest = "", result = null;
  const take = (raw) => {
    if (!raw.trim()) return;
    const line = JSON.parse(raw);
    if (line.type === "step") addStep(line);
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
    if (e instanceof TypeError || e instanceof SyntaxError) throw new Error("The connection dropped before the review finished. Please try again.");
    throw e;
  }
  if (!result) throw new Error("The review stopped before it finished. Please try again.");
  const name = source === "upload" ? file.name : source === "paste" ? "the pasted text" : samples.find((s) => s.id === source).name;
  sessions[source] = makeSession(result.review, { saved: false, text: result.text, file: source === "upload" ? file : null, notices: result.notices, name });
}

function setBusy(on) {
  busy = on;
  $("review").setAttribute("aria-disabled", String(on));
  $("review").textContent = on ? "Reviewing…" : "Review contract";
  $("source").disabled = $("role").disabled = $("file").disabled = $("text").disabled = on;
  $("progress").hidden = !on;
  if (on) {
    $("steps").replaceChildren();
    $("results").hidden = $("bar").hidden = true;
    $("notices").replaceChildren();
    say("status", "");
  }
}

$("controls").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (busy) return;
  say("alert", "");
  let problem = "";
  try { await runReview(); } catch (err) { problem = err.message; }
  setBusy(false);
  draw();
  say("alert", problem);
});

$("download").addEventListener("click", async () => {
  const s = current(), accepted = s.items.filter((i) => i.decision === "accept");
  if (!accepted.length) return say("bar-note", "Accept at least one edit first.");
  const form = new FormData();
  if (s.file) form.set("file", s.file); else form.set("text", s.text);
  form.set("edits", JSON.stringify(accepted.map((i) => ({ id: i.id, clause_id: i.clause_id, quote: i.quote, replacement: i.wording.trim() }))));
  say("bar-note", "");
  try {
    const r = await post("/api/export", form);
    const missed = (r.headers.get("X-Not-Placed") || "").split(",").filter(Boolean);
    const url = URL.createObjectURL(await r.blob());
    const a = el("a", { href: url, download: "redlined-contract.docx" });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    if (missed.length) say("bar-note", `Downloaded, but ${plural(missed.length, "edit")} could not be placed: `
      + missed.map((id) => s.items.find((i) => i.id === id)).filter(Boolean).map((i) => `${titleOf(i)} (${whereOf(i)})`).join(", ") + ".");
  } catch (err) { say("bar-note", err.message); }
});

$("source").addEventListener("change", () => { say("alert", ""); draw(); });
$("role").addEventListener("change", () => { if (current()) drawStatus(current()); });

(async () => {
  try {
    const r = await fetch("/api/samples");
    if (!r.ok) throw new Error();
    ({ samples, rules } = await r.json());
  } catch { say("alert", "The page could not load its samples. Please reload."); }
  $("source").replaceChildren(...samples.map((s) => el("option", { value: s.id }, s.name)),
    el("option", { value: "upload" }, "Upload a Word file"), el("option", { value: "paste" }, "Paste text"));
  for (const s of samples) if (s.review) sessions[s.id] = makeSession(s.review, { saved: true, text: s.text, file: null, name: s.name });
  draw();
})();
