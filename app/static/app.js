"use strict";
// Small DOM helper. Dynamic text always goes through textContent (job titles, question labels
// and logs come from third-party pages, so they are never parsed as HTML).
const h = (tag, attrs = {}, ...kids) => {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
};
const $app = document.getElementById("app");
const TERMINAL = ["submitted", "not_submitted", "failed", "cancelled"];
const LABEL = {
  queued: "Queued", running: "Running", awaiting_verification: "Waiting for email verification",
  awaiting_answer: "Needs your answer", awaiting_confirmation: "Ready to submit - your call",
  submitted: "Submitted", not_submitted: "Not submitted (draft saved)", failed: "Failed", cancelled: "Cancelled",
};
const S = { user: null, view: "home", tab: "personal", profile: null, settings: null, runId: null, ws: null, apps: [], poll: null };

async function api(method, path, body, isForm) {
  const opt = { method, credentials: "same-origin", headers: {} };
  if (body !== undefined) { if (isForm) opt.body = body; else { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); } }
  const r = await fetch(path, opt);
  if (r.status === 401 && S.user) { S.user = null; render(); throw new Error("Please sign in again."); }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : null;
  if (!r.ok) throw new Error(errorText(data?.detail) || `Request failed (${r.status})`);
  return data;
}
// FastAPI sends a string for our own errors, but a list of {loc, msg} objects for validation failures (422)
function errorText(detail) {
  if (Array.isArray(detail)) {
    return detail.map(d => {
      const field = Array.isArray(d.loc) ? d.loc.filter(x => x !== "body").join(" ") : "";
      const msg = /at least 1 character|should have at least|Field required/i.test(d.msg || "") ? "is required" : (d.msg || "is not valid");
      return field ? `${field.replace(/_/g, " ")} ${msg}` : msg;
    }).join("; ");
  }
  return typeof detail === "string" ? detail : "";
}
const fmt = (iso) => iso ? new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
const chip = (status) => h("span", { class: `chip ${status}` }, LABEL[status] || status);
const note = (kind, text) => h("div", { class: `msg ${kind}` }, text);

// Line icons (24x24 paths), drawn as inline SVG so they follow the theme colours.
const ICONS = {
  bolt: "M13 3L4 14h7l-1 7 9-11h-7z", home: "M4 11l8-7 8 7v9H4zM10 20v-6h4v6", profile: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0",
  all: "M4 6h16M4 12h16M4 18h16", clock: "M12 7v5l3 2M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z", alert: "M12 8v5M12 17h.01M12 3l10 18H2z",
  check: "M5 13l4 4L19 7", inbox: "M3 13l3-8h12l3 8v6H3zM3 13h5l1 3h6l1-3h5",
  sun: "M12 4V2M12 22v-2M4 12H2M22 12h-2M5.6 5.6 4.2 4.2M19.8 19.8l-1.4-1.4M5.6 18.4l-1.4 1.4M19.8 4.2l-1.4 1.4M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z",
  expand: "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5", shrink: "M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5",
  moon: "M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z", out: "M9 4H5v16h4M16 8l4 4-4 4M20 12H9",
};
function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.9", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" })) s.setAttribute(k, v);
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path"); p.setAttribute("d", ICONS[name]); s.append(p); return s;
}
const isLight = () => document.documentElement.getAttribute("data-theme") === "light";
function toggleTheme() {
  const next = isLight() ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", next);
  try { localStorage.setItem("theme", next); } catch { /* private mode: the choice just isn't remembered */ }
  const b = document.getElementById("theme"); if (b) b.replaceChildren(icon(isLight() ? "moon" : "sun"));
}
const brand = () => h("div", { class: "brand" }, h("span", { class: "logo" }, icon("bolt")), "Workday Auto-Apply");

// ---------------------------------------------------------------------------------------- auth
function renderAuth() {
  let mode = "login";
  const msg = h("div"); const email = h("input", { type: "email", placeholder: "you@example.com", autocomplete: "username" });
  const pw = h("input", { type: "password", autocomplete: "current-password" });
  const btn = h("button", { class: "btn primary", type: "submit" }, "Sign in");
  const toggle = h("a", { href: "#", onclick: (e) => { e.preventDefault(); mode = mode === "login" ? "register" : "login"; sync(); } });
  const hint = h("div", { class: "small muted" }); const heading = h("h2");
  const sync = () => {
    heading.textContent = mode === "login" ? "Welcome back" : "Create your account";
    btn.textContent = mode === "login" ? "Sign in" : "Create account";
    toggle.textContent = mode === "login" ? "New here? Create an account" : "Have an account? Sign in";
    hint.textContent = mode === "register" ? "Use at least 10 characters. This is your dashboard login - not a Workday password." : "";
    pw.autocomplete = mode === "login" ? "current-password" : "new-password";
  };
  const form = h("form", { onsubmit: async (e) => {
    e.preventDefault(); msg.replaceChildren(); btn.disabled = true;
    try { S.user = await api("POST", `/api/auth/${mode}`, { email: email.value, password: pw.value }); await boot(); }
    catch (err) { msg.append(note("err", err.message)); } finally { btn.disabled = false; }
  } },
    heading, h("p", { class: "sub" }, "Fill your details once; apply to Workday jobs with one link."),
    h("label", { class: "f" }, "Email", email), h("label", { class: "f", style: "margin-top:12px" }, "Password", pw), hint, msg,
    h("div", { class: "row", style: "margin-top:14px" }, btn, toggle));
  sync();
  $app.replaceChildren(h("div", { class: "authpage" }, h("div", { class: "authbox" }, brand(), h("div", { class: "card" }, form))));
}

// ---------------------------------------------------------------------------------------- shell
const HEAD = {
  home: ["Home", "Paste a Workday job link and watch it get filled in"],
  profile: ["Profile", "What the automation answers on your behalf"],
};
function shell(content) {
  const tab = (id, text) => h("button", { class: S.view === id ? "active" : "", onclick: () => { S.view = id; render(); } }, icon(id), h("span", {}, text));
  const [title, sub] = HEAD[S.view];
  const mail = S.user.email || "";
  $app.replaceChildren(h("div", { class: "app" },
    h("aside", {}, brand(), h("div", { class: "navlabel" }, "Menu"), h("nav", {}, tab("home", "Home"), tab("profile", "Profile")), h("span", { class: "spacer" }),
      h("div", { class: "side-card" },
        h("div", { class: "who" }, h("span", { class: "avatar" }, (mail.replace(/[^A-Za-z0-9]/g, "").slice(0, 2) || "?").toUpperCase()), h("span", { class: "mail", title: mail }, mail)),
        h("button", { class: "btn small", onclick: async () => { await api("POST", "/api/auth/logout"); closeWs(); S.user = null; render(); } }, "Sign out"))),
    h("div", { class: "content" },
      h("div", { class: "pagehead" }, h("div", {}, h("h1", {}, title), h("div", { class: "sub" }, sub)), h("span", { class: "spacer" }),
        h("button", { class: "iconbtn", id: "theme", title: "Switch light / dark", "aria-label": "Toggle dark mode", onclick: toggleTheme }, icon(isLight() ? "moon" : "sun"))),
      h("main", {}, content))));
}
function render() {
  if (!S.user) { renderAuth(); return; }
  if (S.view === "home") renderHome(); else renderProfile();
}
async function boot() {
  try { S.user = await api("GET", "/api/me"); } catch { S.user = null; }
  if (S.user) { [S.profile, S.settings] = await Promise.all([api("GET", "/api/profile"), api("GET", "/api/settings")]); }
  render();
}

// ---------------------------------------------------------------------------------------- home
function closeWs() { if (S.ws) { S.ws.onclose = null; S.ws.close(); S.ws = null; } clearInterval(S.poll); S.poll = null; }

async function renderHome() {
  const url = h("input", { type: "url", placeholder: "https://company.wd5.myworkdayjobs.com/en-US/Careers/job/City/Job-Title_R12345", style: "flex:1;min-width:320px" });
  const auto = h("input", { type: "checkbox" });
  const msg = h("div");
  const go = h("button", { class: "btn primary" }, "Apply");
  go.onclick = async () => {
    msg.replaceChildren(); go.disabled = true;
    try {
      const r = await api("POST", "/api/applications", { url: url.value.trim(), auto_submit: auto.checked ? true : null });
      S.runId = r.id; renderHome();
    } catch (e) {
      msg.append(note("err", e.message));
      const m = /in progress|already submitted/.test(e.message);
      if (m) loadApps().then(() => { const dup = S.apps.find(a => a.url && url.value.includes(a.url.split("/job/")[1] || "~")); if (dup) { S.runId = dup.id; renderHome(); } });
    } finally { go.disabled = false; }
  };
  const mode = S.settings.auto_submit
    ? note("warn", "Auto-submit is ON: applications are submitted as soon as the form is complete. Change this under Profile → Settings.")
    : note("info", "Safe mode: the automation fills everything, then stops at the Review page and waits for your confirmation.");
  const runBox = h("div", { id: "runbox" }); const table = h("div", { id: "apps" }); const stats = h("div", { id: "stats", class: "stats" });
  shell([
    h("div", { class: "card hero" }, h("h2", {}, "Apply to a job"),
      h("p", { class: "sub" }, "Paste a Workday job link (…myworkdayjobs.com/…/job/…). A private browser will do the application using your profile."),
      h("div", { class: "row" }, url, go), h("label", { class: "toggle small", style: "margin-top:12px" }, auto, h("span", {}, "Submit automatically for this run (skip the confirmation step)")),
      mode, msg),
    stats, runBox,
    h("div", { class: "card" }, h("h2", {}, "Your applications"), h("p", { class: "sub" }, "Click a row to open its log. Jobs marked Submitted were sent to the company."), table)]);
  if (S.runId) openRun(S.runId, runBox);
  await loadApps(); drawApps(table);
  clearInterval(S.poll); S.poll = setInterval(async () => { await loadApps(); drawApps(document.getElementById("apps")); }, 4000);
}
async function loadApps() { try { S.apps = await api("GET", "/api/applications"); } catch { /* signed out */ } }
function drawStats(box) {
  if (!box) return;
  const n = (f) => S.apps.filter(f).length;
  const tiles = [
    ["lead", "all", "All applications", S.apps.length],
    ["", "clock", "In progress", n(a => a.status === "queued" || a.status === "running")],
    ["", "alert", "Needs you", n(a => a.status.startsWith("awaiting_"))],
    ["", "check", "Submitted", n(a => a.status === "submitted")],
  ];
  box.replaceChildren(...tiles.map(([cls, ic, label, val]) => h("div", { class: `stat ${cls}` }, h("div", { class: "ico" }, icon(ic)), h("div", { class: "lbl" }, label), h("div", { class: "val" }, val))));
}
function drawApps(box) {
  drawStats(document.getElementById("stats"));
  if (!box) return;
  if (!S.apps.length) { box.replaceChildren(h("div", { class: "empty" }, h("div", { class: "ico" }, icon("inbox")), "Nothing yet - paste a link above.")); return; }
  box.replaceChildren(h("div", { class: "tablewrap" }, h("table", {}, h("thead", {}, h("tr", {}, ["Company", "Job", "Status", "Started"].map(t => h("th", {}, t)))),
    h("tbody", {}, S.apps.map(a => h("tr", { class: "click", onclick: () => { S.runId = a.id; renderHome(); window.scrollTo(0, 0); } },
      h("td", {}, a.company || "-"), h("td", {}, a.job_title || a.url), h("td", {}, chip(a.status)), h("td", { class: "muted small" }, fmt(a.started_at))))))));
}

// ---------------------------------------------------------------------------------------- run view
async function openRun(id, box) {
  closeWs();
  let d; try { d = await api("GET", `/api/applications/${id}`); } catch (e) { box.replaceChildren(note("err", e.message)); return; }
  const titleEl = h("h2", {}, d.job_title || "Application"), subEl = h("p", { class: "sub" }, [d.company, d.location].filter(Boolean).join(" · "));
  const statusEl = h("span"), stepEl = h("span", { class: "muted small" });
  const img = h("img", { alt: "Live view of the automated browser", tabindex: "0" });
  const ph = h("div", { class: "ph" }, d.live ? "Waiting for the browser…" : "No live view (this run has finished)");
  const screen = h("div", { class: "screen" }, ph, img);
  if (document.fullscreenEnabled) {  // full-screen view of the browser preview (Esc leaves it; control mode keeps working)
    const fsBtn = h("button", { class: "fsbtn", type: "button", title: "Full screen", "aria-label": "Full screen" }, icon("expand"));
    fsBtn.onclick = () => { if (document.fullscreenElement) document.exitFullscreen(); else screen.requestFullscreen().catch(() => {}); };
    screen.addEventListener("fullscreenchange", () => {
      const on = document.fullscreenElement === screen;
      fsBtn.replaceChildren(icon(on ? "shrink" : "expand")); fsBtn.title = fsBtn.ariaLabel = on ? "Exit full screen" : "Full screen";
    });
    screen.append(fsBtn);
  }
  const log = h("div", { class: "log" }); const actions = h("div", { class: "actions" }); let control = false;
  const ctl = h("button", { class: "btn small" }, "Take control of the browser");
  ctl.onclick = () => { control = !control; screen.classList.toggle("control", control); ctl.textContent = control ? "Release control" : "Take control of the browser"; if (control) img.focus(); };
  const cancel = h("button", { class: "btn danger small" }, "Cancel run");
  cancel.onclick = async () => { if (confirm("Cancel this run? Nothing will be submitted.")) await api("POST", `/api/applications/${id}/cancel`); };
  const close = h("button", { class: "btn small", onclick: () => { closeWs(); S.runId = null; renderHome(); } }, "Close");

  const addLog = (e) => {
    const near = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    log.append(h("div", { class: `l ${e.level || ""}` }, h("span", { class: "t" }, (e.ts || "").slice(11, 19) + "  "), e.message));
    if (near) log.scrollTop = log.scrollHeight;
  };
  let status = d.status;
  const setStatus = async (st, step, error) => {
    status = st; statusEl.replaceChildren(chip(st)); stepEl.textContent = step ? ` ${step}` : "";
    cancel.style.display = TERMINAL.includes(st) ? "none" : ""; ctl.style.display = TERMINAL.includes(st) ? "none" : "";
    actions.replaceChildren();
    if (st === "awaiting_answer") { const fresh = await api("GET", `/api/applications/${id}`); if (fresh.question) actions.append(questionForm(id, fresh.question)); }
    if (st === "awaiting_verification") actions.append(note("warn", "Workday emailed you a verification link. Open it, then come back."),
      h("button", { class: "btn primary", onclick: async (ev) => { ev.target.disabled = true; try { await api("POST", `/api/applications/${id}/verified`); } catch (e) { alert(e.message); } } }, "I've verified my email"));
    if (st === "awaiting_confirmation") actions.append(note("warn", "The form is filled in. Look it over in the live view; nothing has been sent yet."),
      h("div", { class: "row" },
        h("button", { class: "btn ok", onclick: async (ev) => { if (confirm("Submit this application to the company? This cannot be undone.")) { ev.target.disabled = true; await api("POST", `/api/applications/${id}/decision`, { decision: "submit" }); } } }, "Submit application"),
        h("button", { class: "btn", onclick: async () => { await api("POST", `/api/applications/${id}/decision`, { decision: "discard" }); } }, "Don't submit")));
    if (st === "failed") actions.append(note("err", error || d.error || "The run failed."));
    if (st === "submitted") actions.append(note("ok", "Submitted. A confirmation email may follow from the company."));
    if (st === "not_submitted") actions.append(note("info", "Not submitted. Your draft stays in your Workday account."));
  };
  box.replaceChildren(h("div", { class: "card" }, h("div", { class: "row", style: "justify-content:space-between" }, h("div", {}, titleEl, subEl),
    h("div", { class: "row" }, h("div", {}, statusEl, stepEl), close)),
    h("div", { class: "run" }, h("div", {}, screen, h("div", { class: "row", style: "margin-top:10px" }, ctl, cancel)), h("div", {}, actions, h("h2", { class: "logh" }, "Log"), log))));
  setStatus(d.status, d.current_step, d.error);
  if (!d.live) { // finished run: show stored log and its last screenshot, no socket needed
    (await api("GET", `/api/applications/${id}/events`)).forEach(addLog);
    // try the screenshot this kind of run is most likely to have first, so a miss (404) is the exception
    const likely = { submitted: ["submitted", "review"], not_submitted: ["review", "submit_failed"], failed: ["failed", "submit_failed", "review"] }[d.status];
    for (const n of likely || ["review", "failed", "submitted", "submit_failed"]) {
      const r = await fetch(`/api/applications/${id}/screenshot/${n}`, { credentials: "same-origin" });
      if (r.ok) { img.src = URL.createObjectURL(await r.blob()); ph.remove(); break; }
    }
    return;
  }
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/applications/${id}`);
  ws.binaryType = "blob"; S.ws = ws; let lastUrl = null;
  ws.onmessage = (m) => {
    if (typeof m.data !== "string") {
      const u = URL.createObjectURL(m.data); img.src = u; ph.remove(); if (lastUrl) URL.revokeObjectURL(lastUrl); lastUrl = u; return;
    }
    const e = JSON.parse(m.data);
    if (e.type === "history") { log.replaceChildren(); e.events.forEach(addLog); }
    else if (e.type === "log") addLog(e);
    else if (e.type === "status") setStatus(e.status, e.step, e.error);
    else if (e.type === "end") { loadApps(); }
  };
  ws.onclose = () => { if (!TERMINAL.includes(status)) addLog({ level: "warn", message: "Live connection lost - reopen this run from the list." }); };
  const send = (o) => { if (control && ws.readyState === 1) ws.send(JSON.stringify(o)); };
  img.addEventListener("click", (ev) => {
    if (!control) return; const r = img.getBoundingClientRect();
    // the image is letter-boxed (object-fit: contain) inside a fixed 1280x800 browser viewport
    const scale = Math.min(r.width / 1280, r.height / 800), offX = (r.width - 1280 * scale) / 2, offY = (r.height - 800 * scale) / 2;
    const x = (ev.clientX - r.left - offX) / scale, y = (ev.clientY - r.top - offY) / scale;
    if (x >= 0 && y >= 0 && x <= 1280 && y <= 800) send({ type: "click", x, y });
  });
  img.addEventListener("wheel", (ev) => { if (control) { ev.preventDefault(); send({ type: "scroll", dy: ev.deltaY }); } }, { passive: false });
  img.addEventListener("keydown", (ev) => {
    if (!control || ev.metaKey || ev.ctrlKey) return; ev.preventDefault();
    if (ev.key.length === 1) send({ type: "text", text: ev.key }); else send({ type: "key", key: ev.key });
  });
}
function questionForm(id, q) {
  const label = h("div", { class: "qlabel" }, q.label);
  const real = (q.options || []).filter(o => !/^\s*(select one|no items\.?|no matches( found)?|loading\.*)\s*$/i.test(o));  // placeholders are not choices
  let input;
  if (real.length) {
    input = h("select", {}, h("option", { value: "" }, "Choose…"), real.map(o => h("option", { value: o }, o)));
  } else if (q.widget === "textarea") input = h("textarea", {});
  else if (q.widget === "checkbox") input = h("select", {}, h("option", { value: "true" }, "Yes / checked"), h("option", { value: "false" }, "No / unchecked"));
  else if (q.widget === "date") input = h("input", { type: "date" });  // ISO YYYY-MM-DD
  else if (q.widget === "multiselect" || q.widget === "dropdown")  // a searchable list with no choices to show: the user types search words
    input = h("input", { type: "text", placeholder: "Search by name (try fewer words)" });
  else input = h("input", { type: "text", placeholder: "" });
  const err = h("div"); const save = h("button", { class: "btn primary" }, "Answer and continue");
  save.onclick = async () => {
    err.replaceChildren(); if (!input.value.trim()) { err.append(note("err", "Please provide an answer.")); return; }
    save.disabled = true;
    try { await api("POST", `/api/applications/${id}/questions/${q.id}`, { answer: input.value.trim() }); }
    catch (e) { err.append(note("err", e.message)); save.disabled = false; }
  };
  const buttons = [save];
  if (q.skippable) {
    const skip = h("button", { class: "btn" }, "Skip this entry");
    skip.onclick = async () => {
      if (!confirm("Skip this entry? It is removed from this application form and nothing from your profile is entered for it.")) return;
      skip.disabled = save.disabled = true; err.replaceChildren();
      try { await api("POST", `/api/applications/${id}/questions/${q.id}`, { skip: true }); }
      catch (e) { err.append(note("err", e.message)); skip.disabled = save.disabled = false; }
    };
    buttons.push(skip);
  }
  return h("div", { class: "card ask" },
    note("warn", "The company asks something your profile doesn't answer yet. Your answer is saved for next time."), label, input,
    q.skippable ? h("div", { class: "small muted", style: "margin-top:8px" }, "If this isn't in the company's list, you can skip the entry. Your résumé is uploaded in the same step and still lists it.") : null,
    err, h("div", { class: "row", style: "margin-top:10px" }, buttons));
}

// ---------------------------------------------------------------------------------------- profile
const TABS = [["personal", "Personal & contact"], ["experience", "Experience"], ["education", "Education"], ["extras", "Skills, links & languages"],
  ["questions", "Common questions"], ["voluntary", "Voluntary disclosures"], ["resume", "Resume"], ["answers", "Answer bank"], ["settings", "Settings"], ["accounts", "Workday accounts"]];

function renderProfile() {
  const body = h("div");
  shell([h("div", { class: "tabs" }, TABS.map(([id, t]) => h("button", { class: S.tab === id ? "active" : "", onclick: () => { S.tab = id; renderProfile(); } }, t))), body]);
  ({ personal: tabPersonal, experience: tabExperience, education: tabEducation, extras: tabExtras, questions: tabQuestions,
     voluntary: tabVoluntary, resume: tabResume, answers: tabAnswers, settings: tabSettings, accounts: tabAccounts })[S.tab](body);
}
const inp = (label, obj, key, o = {}) => {
  const el = o.options ? h("select", {}, o.options.map(v => h("option", { value: v, selected: obj[key] === v }, v || "(not set)")))
    : o.area ? h("textarea", {}) : h("input", { type: o.type || "text", placeholder: o.ph || "" });
  if (!o.options) el.value = obj[key] ?? "";
  el.addEventListener("input", () => { obj[key] = el.value; });
  return h("label", { class: `f ${o.wide ? "wide" : ""}` }, label, el, o.help ? h("span", { class: "small" }, o.help) : null);
};
const yn = (label, obj, key, help, allowAsk) => {
  // allowAsk: a third choice, "ask me", stored as null; the run then pauses instead of answering for the user
  const opts = [];
  if (allowAsk) opts.push(h("option", { value: "ask", selected: obj[key] === null || obj[key] === undefined }, "Ask me when it comes up"));
  opts.push(h("option", { value: "yes", selected: obj[key] === true }, "Yes"), h("option", { value: "no", selected: obj[key] === false || (!allowAsk && !obj[key]) }, "No"));
  const el = h("select", {}, ...opts);
  el.addEventListener("input", () => { obj[key] = el.value === "ask" ? null : el.value === "yes"; });
  return h("label", { class: "f" }, label, el, help ? h("span", { class: "small" }, help) : null);
};
function saveBar() {
  const msg = h("span", { class: "small" }); const b = h("button", { class: "btn primary" }, "Save profile");
  b.onclick = async () => { b.disabled = true; try { S.profile = await api("PUT", "/api/profile", S.profile); msg.textContent = "Saved ✓"; msg.style.color = "var(--ok)"; } catch (e) { msg.textContent = e.message; msg.style.color = "var(--bad)"; } b.disabled = false; setTimeout(() => msg.textContent = "", 3000); };
  return h("div", { class: "row", style: "margin-top:6px" }, b, msg);
}
const card = (title, sub, ...kids) => h("div", { class: "card" }, h("h2", {}, title), sub ? h("p", { class: "sub" }, sub) : null, ...kids);

function tabPersonal(box) {
  const p = S.profile;
  box.append(
    card("Name", "Exactly as it should appear on applications.", h("div", { class: "grid" },
      inp("Prefix", p.personal, "prefix", { options: ["", "Mr", "Ms", "Mrs", "Mx", "Dr"] }), inp("First name", p.personal, "first_name"), inp("Middle name", p.personal, "middle_name"),
      inp("Last name", p.personal, "last_name"), inp("Preferred name", p.personal, "preferred_name"))),
    card("Contact", "This email is used for the Workday account at every company, so their updates and recruiter messages reach you.", h("div", { class: "grid" },
      inp("Email", p.contact, "email", { type: "email" }), inp("Phone type", p.contact, "phone_type", { options: ["Mobile", "Home", "Work"] }),
      inp("Country phone code", p.contact, "phone_country_code", { ph: "India (+91)", help: "As Workday lists it, e.g. United States of America (+1)" }),
      inp("Phone number", p.contact, "phone_number"), inp("Extension", p.contact, "phone_extension"))),
    card("Address", null, h("div", { class: "grid" }, inp("Country", p.address, "country"), inp("Address line 1", p.address, "line1"), inp("Address line 2", p.address, "line2"),
      inp("Address line 3", p.address, "line3"), inp("City", p.address, "city"), inp("State / region", p.address, "state"), inp("Postal code", p.address, "postal_code"))),
    card("Application basics", null, h("div", { class: "grid" }, inp("How did you hear about us?", p.application, "how_did_you_hear", { help: "Matched against each company's list, e.g. LinkedIn, Job Board, Company Website" }),
      yn("Worked for the company before?", p.application, "previously_worked", "Answered the same for every company"))), saveBar());
}
function listEditor(arr, makeItem, fields, addLabel, empty) {
  const wrap = h("div"); const draw = () => {
    wrap.replaceChildren(...arr.map((item, i) => h("div", { class: "entry" }, h("button", { class: "btn danger rm small", onclick: () => { arr.splice(i, 1); draw(); } }, "Remove"),
      h("div", { class: "grid" }, fields(item)))), arr.length ? null : h("p", { class: "muted" }, empty),
      h("button", { class: "btn", onclick: () => { arr.push(makeItem()); draw(); } }, addLabel));
  }; draw(); return wrap;
}
function tabExperience(box) {
  const p = S.profile;
  box.append(card("Work experience", "Newest first. Dates as YYYY-MM. Leave 'End' empty if you still work there.",
    listEditor(p.work_experience, () => ({ title: "", company: "", location: "", start: "", end: "", current: false, description: "" }),
      (e) => [inp("Job title", e, "title"), inp("Company", e, "company"), inp("Location", e, "location"), inp("Start (YYYY-MM)", e, "start", { ph: "2022-01" }),
        inp("End (YYYY-MM)", e, "end", { ph: "2024-06" }), yn("Currently work here", e, "current"), inp("Description", e, "description", { area: true, wide: true })],
      "Add job", "No jobs added. Some companies require at least one."), saveBar()));
}
function tabEducation(box) {
  const p = S.profile;
  box.append(card("Education", "Degree wording is matched flexibly (e.g. B.Tech ↔ Bachelor's).",
    listEditor(p.education, () => ({ school: "", degree: "", field_of_study: "", gpa: "", start_year: "", end_year: "" }),
      (e) => [inp("School / university", e, "school"), inp("Degree", e, "degree", { ph: "B.Tech" }), inp("Field of study", e, "field_of_study"), inp("GPA / result", e, "gpa"),
        inp("From (year)", e, "start_year"), inp("To (year)", e, "end_year")], "Add education", "No education added."), saveBar()));
}
function tabExtras(box) {
  const p = S.profile; const pills = h("div", { class: "pill-list" });
  const draw = () => pills.replaceChildren(...p.skills.map((s, i) => h("span", { class: "pill" }, s, h("button", { onclick: () => { p.skills.splice(i, 1); draw(); } }, "×"))));
  const add = h("input", { type: "text", placeholder: "Type a skill and press Enter" });
  add.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); const v = add.value.trim(); if (v && !p.skills.includes(v)) p.skills.push(v); add.value = ""; draw(); } });
  draw();
  box.append(card("Skills", null, add, pills),
    card("Links", "Added as 'Websites' where a company allows them.", h("div", { class: "grid" }, inp("LinkedIn", p.links, "linkedin", { type: "url" }), inp("GitHub", p.links, "github", { type: "url" }),
      inp("Portfolio / website", p.links, "portfolio", { type: "url" }), inp("Other", p.links, "other", { type: "url" }))),
    card("Languages", null, listEditor(p.languages, () => ({ language: "", proficiency: "" }), (e) => [inp("Language", e, "language"), inp("Proficiency", e, "proficiency", { options: ["", "Beginner", "Intermediate", "Advanced", "Fluent/Native"] })], "Add language", "None added.")),
    card("Certifications", null, listEditor(p.certifications, () => ({ name: "", number: "", issued: "", expires: "" }), (e) => [inp("Certification", e, "name"), inp("Number", e, "number"), inp("Issued (YYYY-MM-DD)", e, "issued"), inp("Expires (YYYY-MM-DD)", e, "expires")], "Add certification", "None added.")), saveBar());
}
function tabQuestions(box) {
  const q = S.profile.questions;
  box.append(card("Questions companies commonly ask", "Used to answer 'Application Questions' automatically. Anything not covered pauses the run and asks you once.", h("div", { class: "grid roomy" },
    yn("Legally authorised to work in the job's country?", q, "work_authorized", null, true), yn("Will you need visa sponsorship?", q, "requires_sponsorship", null, true),
    yn("Willing to relocate?", q, "willing_to_relocate", null, true), yn("Are you 18 or older?", q, "over_18", null, true),
    inp("Notice period", q, "notice_period", { ph: "e.g. 30 days" }), inp("Expected salary / CTC", q, "expected_salary"), inp("Current salary / CTC", q, "current_salary"),
    inp("Years of experience", q, "years_experience", { ph: "e.g. 2" }))), saveBar());
}
function tabVoluntary(box) {
  const v = S.profile.voluntary;
  box.append(card("Voluntary disclosures", "Optional. If left blank, the automation picks 'I do not wish to answer' (or the closest option) wherever a company offers it.", h("div", { class: "grid" },
    inp("Gender", v, "gender", { ph: "e.g. Female / Male / Non-binary" }), inp("Ethnicity / race", v, "ethnicity"), inp("Hispanic or Latino", v, "hispanic_latino", { ph: "Yes / No" }),
    inp("Veteran status", v, "veteran_status"), inp("Disability status", v, "disability_status"))), saveBar());
}
function tabResume(box) {
  const info = h("div"); const msg = h("div");
  const load = async () => { const r = await api("GET", "/api/resume"); info.replaceChildren(r.filename ? h("p", {}, "Current resume: ", h("strong", {}, r.filename), ` (${Math.round(r.size / 1024)} KB, uploaded ${fmt(r.uploaded_at)}) `, h("a", { href: "/api/resume/file" }, "Download")) : h("p", { class: "muted" }, "No resume uploaded yet. One is required to apply.")); };
  const file = h("input", { type: "file", accept: ".pdf,.doc,.docx" });
  const up = h("button", { class: "btn primary" }, "Upload");
  up.onclick = async () => {
    msg.replaceChildren(); if (!file.files[0]) { msg.append(note("err", "Choose a file first.")); return; }
    const fd = new FormData(); fd.append("file", file.files[0]);
    try { await api("POST", "/api/resume", fd, true); msg.append(note("ok", "Resume saved.")); file.value = ""; load(); } catch (e) { msg.append(note("err", e.message)); }
  };
  box.append(card("Resume", "Stored in your account and uploaded to each company. PDF, DOC or DOCX, up to 5 MB.", info, h("div", { class: "row" }, file, up), msg)); load();
}
function tabAnswers(box) {
  const list = h("div"); const q = h("input", { type: "text", placeholder: "Question as the company words it" }); const a = h("input", { type: "text", placeholder: "Your answer" }); const msg = h("div");
  const load = async () => {
    const rows = await api("GET", "/api/answers");
    list.replaceChildren(rows.length ? h("table", {}, h("thead", {}, h("tr", {}, ["Question", "Answer", "Source", ""].map(t => h("th", {}, t)))), h("tbody", {}, rows.map(r =>
      h("tr", {}, h("td", {}, r.question), h("td", {}, r.answer), h("td", { class: "muted small" }, r.source === "asked" ? "asked during a run" : "added by you"),
        h("td", {}, h("button", { class: "btn danger small", onclick: async () => { await api("DELETE", `/api/answers/${r.id}`); load(); } }, "Delete")))))) : h("p", { class: "muted" }, "Empty. Answers you give during runs appear here."));
  };
  const add = h("button", { class: "btn primary", onclick: async () => { msg.replaceChildren(); try { await api("POST", "/api/answers", { question: q.value, answer: a.value }); q.value = a.value = ""; load(); } catch (e) { msg.append(note("err", e.message)); } } }, "Save answer");
  box.append(card("Answer bank", "Answers to company-specific questions. Matching is by wording, so a similar question next time reuses your answer.", h("div", { class: "row" }, h("div", { style: "flex:2;min-width:240px" }, q), h("div", { style: "flex:1;min-width:160px" }, a), add), msg, list)); load();
}
function tabSettings(box) {
  const s = { ...S.settings, imap_password: "" }; const msg = h("div");
  const toggle = (label, help, key) => { const c = h("input", { type: "checkbox", checked: !!s[key] }); c.onchange = () => { s[key] = c.checked; }; return h("label", { class: "toggle" }, c, h("span", {}, h("strong", {}, label), h("div", { class: "small muted" }, help))); };
  const save = h("button", { class: "btn primary" }, "Save settings");
  save.onclick = async () => { msg.replaceChildren(); try { S.settings = await api("PUT", "/api/settings", s); s.imap_password = ""; msg.append(note("ok", "Settings saved.")); } catch (e) { msg.append(note("err", e.message)); } };
  box.append(card("Submitting", null, toggle("Submit automatically", "Off (recommended): the run stops at the Review page and waits for you. On: it submits the moment the form is complete.", "auto_submit")),
    card("Email verification", "New companies send a verification link when your account is created. By default you click it yourself.",
      toggle("Verify automatically from my inbox", "Reads your inbox over IMAP, read-only, looking only at mail from Workday and only after you start a run. Your app password is stored encrypted. For Gmail, create an app password (needs 2-step verification).", "imap_auto_verify"),
      h("div", { class: "grid", style: "margin-top:12px" }, inp("IMAP server", s, "imap_host"), inp("Inbox email", s, "imap_user", { type: "email" }),
        inp("App password", s, "imap_password", { type: "password", ph: s.imap_password_set ? "(saved - leave blank to keep)" : "" }))), save, msg);
}
function tabAccounts(box) {
  const list = h("div"); const msg = h("div");
  const load = async () => {
    const rows = await api("GET", "/api/accounts");
    list.replaceChildren(rows.length ? h("table", {}, h("thead", {}, h("tr", {}, ["Company (Workday site)", "Email", "Verified", "Created", ""].map(t => h("th", {}, t)))), h("tbody", {}, rows.map(r => {
      const cell = h("td", {});
      cell.append(h("button", { class: "btn small", onclick: async () => {
        const pw = prompt("Enter your dashboard password to reveal this Workday password:"); if (!pw) return;
        try { const x = await api("POST", `/api/accounts/${r.id}/reveal`, { password: pw }); cell.replaceChildren(h("code", {}, x.password)); } catch (e) { alert(e.message); }
      } }, "Reveal password"), " ", h("button", { class: "btn danger small", onclick: async () => { if (confirm("Forget this saved account? You would need to reset its password on Workday to use it again.")) { await api("DELETE", `/api/accounts/${r.id}`); load(); } } }, "Forget"));
      return h("tr", {}, h("td", {}, r.tenant), h("td", {}, r.email), h("td", {}, r.verified ? "Yes" : "No"), h("td", { class: "small muted" }, fmt(r.created_at)), cell);
    }))) : h("p", { class: "muted" }, "None yet. An account is created automatically the first time you apply to a new company."));
  };
  const co = h("input", { type: "text", placeholder: "Paste a job link from that company" });
  const em = h("input", { type: "email", placeholder: "Email you use there", value: (S.profile && S.profile.contact && S.profile.contact.email) || "" });
  const pw = h("input", { type: "password", autocomplete: "new-password", placeholder: "Its password" });
  const add = h("button", { class: "btn primary", onclick: async () => {
    msg.replaceChildren();
    try { const r = await api("POST", "/api/accounts", { company: co.value, email: em.value, password: pw.value }); co.value = pw.value = "";
      msg.append(note("ok", `Saved for ${r.tenant}. Your next application there signs in with it.`)); load(); } catch (e) { msg.append(note("err", e.message)); } } }, "Save account");
  box.append(card("Workday accounts", "Each company has its own Workday login. Passwords are generated for you and stored encrypted so repeat applications sign in automatically.", list, msg),
    card("Already have a login at a company?", "Save it here and the app signs in with it instead of trying to create a new account (which Workday would refuse). Stored encrypted, like the others.",
      h("div", { class: "row" }, h("div", { style: "flex:2;min-width:240px" }, co), h("div", { style: "flex:1.4;min-width:200px" }, em), h("div", { style: "flex:1;min-width:160px" }, pw), add))); load();
}

boot();
