// Saint Pablo web UI: conversation over a WebSocket, mode switch, environment panel.
(() => {
  const $ = (sel) => document.querySelector(sel);
  const log = $("#log");
  const input = $("#composer-input");
  const form = $("#composer");
  const sendBtn = form.querySelector(".send");
  const statusText = $("#status-text");
  const conn = $("#conn");
  const MODES = ["online", "offline", "auto"];

  // Per-viewer convenience only (spec 5.3: each user's mode applies to their own session).
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode: ignore */ } },
  };
  let mode = MODES.includes(store.get("stpablo-mode")) ? store.get("stpablo-mode") : "auto";

  const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const escapeHtml = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // ---- Mode ----
  function setMode(next, announce) {
    if (!MODES.includes(next)) return;
    mode = next;
    store.set("stpablo-mode", mode);
    document.querySelectorAll(".mode-switch [role=radio]").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.mode === mode)));
    $("#prompt-label").textContent = mode === "offline" ? "st.pablo (offline) >" : "st.pablo >";
    if (announce) addStatus(mode === "offline" ? "Saint Pablo is now offline. Switching to local model." : `Saint Pablo is now in ${mode} mode.`, "done");
  }
  const radios = [...document.querySelectorAll(".mode-switch [role=radio]")];
  radios.forEach((b, i) => {
    b.addEventListener("click", () => { if (b.dataset.mode !== mode) setMode(b.dataset.mode, true); });
    b.addEventListener("keydown", (e) => { // arrow keys move within the radio group
      const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      const next = radios[(i + step + radios.length) % radios.length];
      next.focus(); next.click();
    });
  });
  setMode(mode, false);

  // ---- Theme ----
  const THEMES = ["midnight", "vampire", "green-light", "red-black", "terminal"];
  const themeBtns = [...document.querySelectorAll("[data-theme-choice]")];
  function setTheme(t) {
    if (!THEMES.includes(t)) t = "midnight";
    document.documentElement.dataset.theme = t;
    store.set("stpablo-theme", t);
    themeBtns.forEach((b) => {
      const on = b.dataset.themeChoice === t;
      b.setAttribute("aria-checked", String(on));
      b.tabIndex = on ? 0 : -1; // one Tab stop for the group; arrows move inside
      if (on) $("#theme-current").textContent = b.textContent.trim();
    });
  }
  // Collapsible sections remember whether they were open.
  function collapsible(btn, panel, key, openByDefault, onChange) {
    const apply = (open) => {
      btn.setAttribute("aria-expanded", String(open));
      if (panel) { panel.classList.toggle("open", open); panel.inert = !open; } // inert: closed items can't be tabbed to
      onChange?.(open);
    };
    const saved = store.get(key);
    apply(saved === null ? openByDefault : saved === "1");
    return (open) => { apply(open); store.set(key, open ? "1" : "0"); };
  }
  const setThemeOpen = collapsible($("#theme-toggle"), $("#theme-list"), "stpablo-theme-open", false);
  $("#theme-toggle").addEventListener("click", (e) => setThemeOpen(e.currentTarget.getAttribute("aria-expanded") !== "true"));
  themeBtns.forEach((b, i) => {
    b.addEventListener("click", () => setTheme(b.dataset.themeChoice));
    b.addEventListener("keydown", (e) => {
      const step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      const next = themeBtns[(i + step + themeBtns.length) % themeBtns.length];
      next.focus(); next.click();
    });
  });
  setTheme(store.get("stpablo-theme"));

  // ---- Conversation ----
  function hideWelcome() { $("#welcome")?.remove(); }
  function scrollDown() { log.scrollTop = log.scrollHeight; }
  function addMessage(text, who, mono = false) {
    hideWelcome();
    const el = document.createElement("div");
    el.className = `msg msg-${who}` + (mono ? " msg-mono" : "");   // reports with columns (scan, setup plan)
    el.textContent = text;
    log.append(el); scrollDown();
  }
  function addStatus(text, state = "idle") {
    hideWelcome();
    const el = document.createElement("div");
    el.className = `status-line ${state}`;
    const name = { done: "check", error: "alert", thinking: "dot" }[state] || "terminal";
    el.innerHTML = icon(name) + `<span>${escapeHtml(text)}</span>`;
    log.append(el); scrollDown();
    statusText.textContent = text;
  }

  // Questions (spec 3.3): one choice per question. A single question sends on click; several wait for
  // "Send answers". Typing an answer in the box still works.
  function addQuestions(items) {
    hideWelcome();
    const box = document.createElement("div");
    box.className = "questions";
    const picked = new Map();
    const done = () => box.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    items.forEach((q, i) => {
      const group = document.createElement("div");
      group.className = "question"; group.setAttribute("role", "group");
      const label = document.createElement("p");
      label.id = `q-${Date.now()}-${i}`; label.textContent = `${i + 1}. ${q.text}`;
      group.setAttribute("aria-labelledby", label.id);
      group.append(label);
      const row = document.createElement("div"); row.className = "choices";
      q.options.forEach((o) => {
        const b = document.createElement("button");
        b.type = "button"; b.className = "chip"; b.textContent = o; b.setAttribute("aria-pressed", "false");
        b.addEventListener("click", () => {
          if (items.length === 1) { done(); send(o); return; }
          row.querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
          picked.set(i, o);
          sendAll.disabled = false;
        });
        row.append(b);
      });
      group.append(row); box.append(group);
    });
    const sendAll = document.createElement("button");
    sendAll.type = "button"; sendAll.className = "send-answers"; sendAll.textContent = "Send answers"; sendAll.disabled = true;
    sendAll.addEventListener("click", () => {
      done();
      send(items.map((q, i) => picked.has(i) ? `${i + 1}. ${picked.get(i)}` : null).filter(Boolean).join("\n"));
    });
    if (items.length > 1) box.append(sendAll);
    log.append(box); scrollDown();
  }

  // Build progress (spec 3.3): one list per build, each file ticked when the next one starts or the build ends.
  let building = null;
  function finishFile(state) {
    const last = building?.lastElementChild;
    if (last) { last.className = state; last.querySelector("svg")?.remove(); last.insertAdjacentHTML("afterbegin", icon(state === "done" ? "check" : "alert")); }
  }
  function addProgress(ev) {
    hideWelcome();
    if (!building || ev.n === 1 && building.children.length) {
      building = document.createElement("ol"); building.className = "build-progress"; building.setAttribute("aria-label", "Files being written");
      log.append(building);
    } else finishFile("done");
    const li = document.createElement("li"); li.className = "working";
    li.innerHTML = icon("dot") + `<span>${escapeHtml(ev.file)}</span><small>${ev.n}/${ev.total}</small>`;
    building.append(li); scrollDown();
    statusText.textContent = `Saint Pablo is working on ${ev.file}...`;
  }

  // ---- Connection (reconnects with growing delay) ----
  let ws, retry = 0, answer = null;
  function setConn(ok, label) {
    conn.className = `conn ${ok ? "ok" : "down"}`;
    conn.querySelector("span").textContent = label;
    sendBtn.disabled = !ok;
  }
  function connect() {
    ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    ws.onopen = () => {
      retry = 0; setConn(true, "Connected"); statusText.textContent = "Saint Pablo is ready.";
      if (project) ws.send(JSON.stringify({ open: project, mode }));   // reopen this tab's project after a reload or reconnect
    };
    ws.onmessage = (e) => {
      let ev; try { ev = JSON.parse(e.data); } catch { return; }
      if (ev.type === "message") addMessage(ev.text, "bot", ev.mono === true);
      else if (ev.type === "delta") {   // an answer arriving piece by piece: grow one bubble
        if (!answer) { addMessage("", "bot"); answer = log.lastElementChild; }
        answer.textContent += ev.text; scrollDown();
      }
      else if (ev.type === "status") {
        answer = null;   // the next answer starts a new bubble
        if (building && (ev.state === "done" || ev.state === "error")) { finishFile(ev.state); building = null; }
        if (ev.state === "idle") statusText.textContent = ev.text; else addStatus(ev.text, ev.state);
      } else if (ev.type === "mode") setMode(ev.mode, false);
      else if (ev.type === "project") setProject(ev.project);
      else if (ev.type === "history") showHistory(ev.messages);
      else if (ev.type === "questions") addQuestions(ev.items);
      else if (ev.type === "progress") addProgress(ev);
    };
    ws.onclose = () => {
      setConn(false, "Reconnecting...");
      statusText.textContent = "Saint Pablo hit a problem: lost the connection to the server. Reconnecting...";
      setTimeout(connect, Math.min(1000 * 2 ** retry++, 15000));
    };
  }
  connect();

  function send(text) {
    text = text.trim();
    if (!text || ws?.readyState !== WebSocket.OPEN) return;
    addMessage(text, "user");
    ws.send(JSON.stringify({ text, mode }));
    input.value = ""; autosize();
  }
  form.addEventListener("submit", (e) => { e.preventDefault(); send(input.value); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(input.value); }
  });
  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight + 2, 200) + "px"; // +2 for the border, so one line shows no scrollbar
  }
  autosize();
  input.addEventListener("input", autosize);
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => { input.value = c.textContent; autosize(); input.focus(); }));

  // ---- Projects (each keeps its conversation and memory on the server) ----
  let project = store.get("stpablo-project") || "";
  const nameDlg = $("#name-dialog"), nameInput = $("#name-input"), nameErr = $("#name-error");
  let nameAction = null;
  function askName(title, okLabel, value, action) {
    $("#name-title").textContent = title; $("#name-ok").textContent = okLabel;
    nameInput.value = value; nameErr.textContent = ""; nameAction = action;
    nameDlg.showModal(); nameInput.select();
  }
  $("#name-cancel").addEventListener("click", () => nameDlg.close());
  $("#name-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = nameInput.value.trim();
    if (!name) { nameErr.textContent = "Type a name first."; return; }
    try { await nameAction(name); nameDlg.close(); }
    catch (err) { nameErr.textContent = err.message; }
  });
  function wsSend(msg) { if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ ...msg, mode })); else throw new Error("Not connected yet. Try again in a moment."); }
  function setProject(p) {
    project = p ? p.slug : "";
    store.set("stpablo-project", project);
    $("#project-name").textContent = p ? p.name : "none";
    $("#project-close").hidden = !p;
    loadProjects();
  }
  function showHistory(messages) {
    log.querySelectorAll(".msg, .status-line, .questions").forEach((el) => el.remove());
    if (messages.length) hideWelcome();
    messages.forEach((m) => { addMessage(m.text, m.role === "user" ? "user" : "bot"); log.lastElementChild.classList.add("from-history"); });
  }
  async function loadProjects() {
    try {
      const list = await (await fetch("/api/projects")).json();
      if (project && !list.some((p) => p.slug === project)) { setProject(null); return; }   // deleted elsewhere
      $("#project-list").innerHTML = list.map((p) => `<li${p.slug === project ? ' aria-current="true"' : ""}>
          <button class="open-project" type="button" data-open-project="${p.slug}" title="Last used ${p.updated.slice(0, 10)}">${escapeHtml(p.name)}</button>
          <button class="icon-btn" type="button" data-rename="${p.slug}" data-name="${escapeHtml(p.name)}" aria-label="Rename ${escapeHtml(p.name)}">${icon("pencil")}</button>
          <button class="icon-btn" type="button" data-delete="${p.slug}" data-name="${escapeHtml(p.name)}" aria-label="Delete ${escapeHtml(p.name)}">${icon("trash")}</button></li>`).join("");
    } catch { /* the list stays as it was; the conversation still works */ }
  }
  $("#new-project").addEventListener("click", () => {
    closeDrawers();
    askName("New project", "Create", "", async (name) => wsSend({ new: name }));
  });
  $("#project-close").addEventListener("click", () => wsSend({ open: "" }));
  $("#project-list").addEventListener("click", async (e) => {
    const open = e.target.closest("[data-open-project]"), ren = e.target.closest("[data-rename]"), del = e.target.closest("[data-delete]");
    if (open) { closeDrawers(); if (open.dataset.openProject !== project) wsSend({ open: open.dataset.openProject }); }
    else if (ren) askName("Rename project", "Rename", ren.dataset.name, async (name) => {
      const res = await fetch(`/api/projects/${ren.dataset.rename}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.detail || `error ${res.status}`);
      if (ren.dataset.rename === project) wsSend({ open: body.slug }); else loadProjects();
    });
    else if (del && confirm(`Delete ${del.dataset.name}, its conversation and its memory? This cannot be undone.`)) {
      const res = await fetch(`/api/projects/${del.dataset.delete}`, { method: "DELETE" });
      if (!res.ok) { addStatus(`Saint Pablo hit a problem: ${(await res.json().catch(() => ({}))).detail || res.status}`, "error"); return; }
      if (del.dataset.delete === project) wsSend({ open: "" }); else loadProjects();
      addStatus(`Saint Pablo deleted ${del.dataset.name}.`, "done");
    }
  });
  loadProjects();

  // ---- Environment panel ----
  const GROUPS = [["language", "Languages"], ["ide", "IDEs"], ["package manager", "Package managers"], ["server", "Servers and databases"], ["tool", "Tools"]];
  async function loadEnv(refresh) {
    const list = $("#env-list");
    list.setAttribute("aria-busy", "true");
    try {
      const res = await fetch(`/api/env${refresh ? "?refresh=1" : ""}`);
      if (!res.ok) throw new Error(res.status);
      const env = await res.json();
      $("#env-os").textContent = env.os;
      list.innerHTML = GROUPS.map(([key, title]) => {
        const items = env.tools.filter((t) => t.category === key);
        if (!items.length) return "";
        return `<section class="env-group"><h3>${title}</h3><ul>${items.map((t) =>
          `<li><span>${escapeHtml(t.name)}</span>${t.version ? `<span class="ver">${escapeHtml(t.version)}</span>` : ""}</li>`).join("")}</ul></section>`;
      }).join("") || `<p class="empty">No known development tools found.</p>`;
      if (refresh) addStatus("Saint Pablo is scanning your environment... Done.", "done");
    } catch {
      list.innerHTML = `<p class="empty">Saint Pablo hit a problem: could not scan the environment. Try again.</p>`;
    } finally {
      list.setAttribute("aria-busy", "false");
    }
  }
  $("#env-refresh").addEventListener("click", () => loadEnv(true));
  // Environment: a drawer on narrow screens, a panel that can be hidden on wide ones.
  const narrow = matchMedia("(max-width: 1180px)");
  const setEnvOpen = collapsible($("#env-open"), null, "stpablo-env-open", true, (open) => {
    $("#shell").classList.toggle("env-collapsed", !open);
    $("#env-hide").setAttribute("aria-expanded", String(open));
  });
  $("#env-hide").addEventListener("click", () => { setEnvOpen(false); $("#env-open").focus(); });
  $("#env-open").addEventListener("click", () => {
    if (narrow.matches) openDrawer("envpanel");
    else { setEnvOpen(true); $("#env-hide").focus(); }
  });
  loadEnv(false);
  fetch("/api/info").then((r) => r.json()).then((i) => { $("#version").textContent = `v${i.version}`; }).catch(() => {});

  // ---- AI providers (keys go to the server once and are never sent back) ----
  const dlg = $("#providers"), pform = $("#provider-form"), result = $("#pf-result");
  let provs = [];
  function say(text, kind) { result.textContent = text; result.className = `form-result ${kind || ""}`; }
  async function api(path, opts = {}) {
    const res = await fetch(path, { ...opts, headers: { "Content-Type": "application/json" } });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.detail || `error ${res.status}`);
    return body;
  }
  function renderProviders() {
    const inUse = provs.find((p) => p.in_use && p.has_key);
    $("#provider-current").textContent = inUse ? inUse.label : "none yet";
    $("#provider-list").innerHTML = provs.filter((p) => p.has_key).map((p) => `<li>
        <span class="name">${escapeHtml(p.label)}<span class="meta">${escapeHtml(p.model || "")}</span></span>
        ${p.in_use ? `<span class="in-use">In use</span>` : `<button class="btn" type="button" data-use="${p.name}">Use</button>`}
        <button class="btn" type="button" data-remove="${p.name}" aria-label="Remove the ${escapeHtml(p.label)} key">Remove</button></li>`).join("")
      || `<li class="muted">No key saved yet. Add one below.</li>`;
    const sel = $("#pf-name"), keep = sel.value;
    sel.innerHTML = provs.map((p) => `<option value="${p.name}">${escapeHtml(p.label)} (${escapeHtml(p.price)})</option>`).join("");
    if (keep) sel.value = keep;
    showStep();
  }
  function showStep() {
    const p = provs.find((x) => x.name === $("#pf-name").value) || provs[0];
    if (!p) return;
    dlg.dataset.provider = p.name;
    $("#pf-where").innerHTML = p.signup
      ? `Get a key at <a href="${p.signup}" target="_blank" rel="noopener noreferrer">${escapeHtml(p.signup.replace("https://", ""))}</a>: sign in, create a key, copy it.`
      : "Get a key from your provider, with its address and a model name.";
    $("#pf-default").textContent = p.model || "you must enter one";
  }
  async function loadProviders() {
    try { provs = await api("/api/providers"); renderProviders(); }
    catch (e) { $("#provider-current").textContent = ""; say(`Saint Pablo hit a problem: ${e.message}`, "error"); }
  }
  $("#pf-name").addEventListener("change", () => { showStep(); say(""); });
  $("#providers-open").addEventListener("click", () => { closeDrawers(); say(""); dlg.showModal(); loadProviders(); });
  $("#providers-close").addEventListener("click", () => dlg.close());
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });   // click outside the box
  pform.addEventListener("submit", async (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(pform));
    if (!data.key.trim()) { say("Paste the key first.", "error"); $("#pf-key").focus(); return; }
    const btn = $("#pf-save"); btn.disabled = true;
    say("Saint Pablo is saving and testing the key...");
    try {
      const r = await api("/api/providers", { method: "POST", body: JSON.stringify(data) });
      $("#pf-key").value = "";
      say(r.works ? "Saved. It works, and Saint Pablo will use it." : `Saved, but the test failed: ${r.problem}`, r.works ? "ok" : "error");
      await loadProviders();
    } catch (err) { say(`Saint Pablo hit a problem: ${err.message}`, "error"); }
    finally { btn.disabled = false; }
  });
  $("#provider-list").addEventListener("click", async (e) => {
    const use = e.target.closest("[data-use]"), rm = e.target.closest("[data-remove]");
    try {
      if (use) { await api(`/api/providers/${use.dataset.use}/use`, { method: "POST" }); say("Switched.", "ok"); }
      else if (rm && confirm("Remove this key from the password store?")) { await api(`/api/providers/${rm.dataset.remove}`, { method: "DELETE" }); say("Removed.", "ok"); }
      else return;
      await loadProviders();
    } catch (err) { say(`Saint Pablo hit a problem: ${err.message}`, "error"); }
  });
  loadProviders();

  // ---- Drawers (narrow screens) ----
  const scrim = $("#scrim");
  let lastFocus = null;
  function openDrawer(id) {
    lastFocus = document.activeElement;
    $("#" + id).classList.add("open"); scrim.hidden = false;
    $("#" + id).querySelector("button")?.focus();
  }
  function closeDrawers() {
    const wasOpen = document.querySelector(".open");
    document.querySelectorAll(".sidebar, .envpanel").forEach((d) => d.classList.remove("open"));
    scrim.hidden = true;
    if (wasOpen) lastFocus?.focus();
  }
  document.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", () => openDrawer(b.dataset.open)));
  document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeDrawers));
  scrim.addEventListener("click", closeDrawers);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawers(); });
  requestAnimationFrame(() => requestAnimationFrame(() => document.documentElement.classList.remove("preload")));
})();
