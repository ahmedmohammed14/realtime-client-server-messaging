/*
 * app.js -- Client application logic and user interface.
 * Owner: Member 4 (Client UI, Metrics & Performance)
 *
 * Responsibilities
 *   * login / register (REST API), remember the token in localStorage
 *   * create the chosen transport (Protocol A or B) -- both look the same
 *   * keep every message in memory, keyed by "sender:id"  -> no duplicates
 *   * OUTBOX: a message stays in the outbox (also saved in localStorage) until
 *     the server ACKs it, and is re-sent after every reconnect -> no loss
 *   * remember lastSeq (highest seq received) so a reconnect asks only for
 *     what is missing -> instant sync, no manual refresh
 *   * render separate chat logs per person and per group
 *   * RECEIPTS (ticks): ✓ = stored on the server, ✓✓ = delivered to the
 *     other phone, blue ✓✓ = read. A phone confirms by sending a tiny
 *     "receipt" message back to the sender (one-to-one chats only).
 */
"use strict";

const $ = (sel) => document.querySelector(sel);

const state = {
  me: null,             // my username
  token: null,
  proto: "jsonws",      // "jsonws" | "gtp"
  transport: null,
  messages: new Map(),  // "from:id" -> message
  lastSeq: 0,           // highest server seq we have
  outbox: [],           // my messages not yet ACKed by the server
  inflight: new Set(),  // ids currently being sent
  users: [],
  groups: [],
  current: null,        // open chat key: "u:<name>" or "g:<id>"
  unread: {},           // chat key -> count
  loadedAt: 0,          // when this page started (history before = not "unread")
  ticks: new Map(),     // my message id -> 2 (delivered) or 3 (read)
  receipted: new Set(), // receipts already sent: "delivered:<id>" / "read:<id>"
};

// ---------------------------------------------------------------- helpers
const msgKey = (m) => `${m.from}:${m.id}`;

/** Which chat log a message belongs to. */
function chatKeyOf(m) {
  if (m.group != null) return "g:" + m.group;
  const other = m.from === state.me ? m.to : m.from;
  return "u:" + other;
}

function saveOutbox() {
  store.set(`outbox:${state.me}`, state.outbox);
}

// ============================================================ LOGIN / LOGOUT
async function doAuth(kind) {
  const username = $("#username").value.trim();
  const password = $("#password").value;
  $("#login-error").textContent = "";
  try {
    const res = await api("POST", `/api/${kind}`, { username, password });
    const proto = document.querySelector("input[name=proto]:checked").value;
    store.set("session", { token: res.token, username: res.username, proto });
    startSession(res.username, res.token, proto);
  } catch (e) {
    $("#login-error").textContent = e.message;
  }
}

function startSession(username, token, proto) {
  state.me = username;
  state.token = token;
  state.proto = proto;
  state.messages.clear();
  state.lastSeq = 0;            // fresh page: ask the server for full history
  state.loadedAt = Date.now() / 1000;
  state.ticks.clear();
  state.receipted.clear();
  state.outbox = store.get(`outbox:${username}`, []);
  for (const m of state.outbox) {
    if (m.receipt) state.receipted.add(m.receipt + ":" + m.body);   // not shown
    else state.messages.set(msgKey(m), m);
  }
  $("#me").textContent = username;
  $("#login-view").hidden = true;
  $("#main-view").hidden = false;
  refreshLists();
  connect();
  renderAll();
}

async function logout() {
  if (state.transport) state.transport.stop();
  // Wait (max 2 s) so the server really deletes the token before we reload.
  await withTimeout(api("POST", "/api/logout", null, state.token), 2000, "logout")
    .catch(() => {});
  store.remove("session");
  location.reload();
}

// ======================================================= TRANSPORT (A or B)
function connect() {
  if (state.transport) state.transport.stop();
  const Transport = state.proto === "gtp" ? GtpTransport : JsonWsTransport;
  state.transport = new Transport({
    token: state.token,
    getLastSeq: () => state.lastSeq,
    onMessages: receiveMessages,
    onEvent: onServerEvent,
    onStatus: onStatus,
  });
  $("#proto-btn").textContent = state.transport.name;
  state.transport.start();
}

function switchProtocol() {
  state.proto = state.proto === "jsonws" ? "gtp" : "jsonws";
  const s = store.get("session", {});
  s.proto = state.proto;
  store.set("session", s);
  connect();
}

function onStatus(status) {
  if (status === "auth_failed") {       // token no longer valid -> log in again
    store.remove("session");
    location.reload();
    return;
  }
  $("#status").className = "status " + status;
  $("#status-text").textContent = status;
  if (status === "online") {
    flushOutbox();
    updateRtt();                      // show a latency value right away
  }
}

let listTimer = null;
function onServerEvent(ev) {
  // presence/groups changed (Protocol A pushes these; Protocol B asks per poll).
  // Debounce so a burst of events causes a single refresh.
  clearTimeout(listTimer);
  listTimer = setTimeout(refreshLists, ev.type === "poll" ? 0 : 150);
}

// ================================================================ RECEIVING
function receiveMessages(list) {
  let touchedCurrent = false;
  for (const m of list) {
    const key = msgKey(m);
    // Messages arrive in seq order, so the newest seq seen is where the next
    // sync starts. (Must be updated even for duplicates, or a GTP POLL would
    // keep asking for the same message forever.)
    if (m.seq > state.lastSeq) state.lastSeq = m.seq;
    if (m.receipt) {                                   // a tick update, not a chat message
      if (noteReceipt(m)) touchedCurrent = true;
      continue;
    }
    const existing = state.messages.get(key);
    if (existing && existing.seq) continue;          // duplicate: ignore
    // New message, or the server copy of one of my pending messages.
    state.messages.set(key, { ...m, pending: false });
    if (existing) removeFromOutbox(m.id);
    const ck = chatKeyOf(m);
    if (ck === state.current) touchedCurrent = true;
    // Unread badge only for messages that arrived after this page opened
    // (otherwise every reload would mark the whole history as unread).
    else if (!existing && m.from !== state.me && m.ts > state.loadedAt - 5) {
      state.unread[ck] = (state.unread[ck] || 0) + 1;
    }
    if (m.group != null && !state.groups.some(g => g.id === m.group)) refreshLists();
  }
  renderChatList();
  if (touchedCurrent) renderMessages();
  scheduleReceipts();
}

// ================================================== RECEIPTS (double ticks)
// A receipt is a tiny message back to the sender: receipt = "delivered" or
// "read", body = the id of the message it confirms. It goes through the
// outbox like any message, so it can't be lost or stored twice either.

/** A receipt arrived. Returns true if a tick in the open chat changed. */
function noteReceipt(r) {
  if (r.from === state.me) {                 // sent by me (maybe from my other phone)
    state.receipted.add(r.receipt + ":" + r.body);
    return false;
  }
  const level = r.receipt === "read" ? 3 : 2;
  if ((state.ticks.get(r.body) || 1) >= level) return false;   // ticks never go back
  state.ticks.set(r.body, level);
  const mine = state.messages.get(state.me + ":" + r.body);
  return !!mine && chatKeyOf(mine) === state.current;
}

let receiptTimer = null;
function scheduleReceipts() {
  // Wait a moment, so a whole history batch (with my old receipts) is seen first.
  clearTimeout(receiptTimer);
  receiptTimer = setTimeout(sendReceipts, 300);
}

/** Confirm each one-to-one message I received: "read" if its chat is open on screen. */
function sendReceipts() {
  const onScreen = document.visibilityState === "visible";
  for (const m of state.messages.values()) {
    if (m.from === state.me || m.group != null || !m.seq) continue;
    if (onScreen && chatKeyOf(m) === state.current) sendReceipt(m, "read");
    else if (!state.receipted.has("read:" + m.id)) sendReceipt(m, "delivered");
  }
}

function sendReceipt(m, kind) {
  const key = kind + ":" + m.id;
  if (state.receipted.has(key)) return;      // already sent once
  state.receipted.add(key);
  const r = { id: kind[0] + "-" + m.id, from: state.me, to: m.from, group: null,
              body: m.id, receipt: kind, ts: Date.now() / 1000, seq: null };
  state.outbox.push(r);
  saveOutbox();
  trySend(r);
}

// ================================================================== SENDING
function sendMessage(text) {
  const target = state.current;
  if (!target || !text.trim()) return;
  const m = {
    id: newMessageId(),
    from: state.me,
    to: target.startsWith("u:") ? target.slice(2) : null,
    group: target.startsWith("g:") ? Number(target.slice(2)) : null,
    body: text,
    ts: Date.now() / 1000,
    seq: null,
    pending: true,
  };
  state.messages.set(msgKey(m), m);
  state.outbox.push(m);
  saveOutbox();
  renderMessages();
  renderChatList();
  trySend(m);
}

async function trySend(m) {
  const t = state.transport;
  if (!t || !t.online || state.inflight.has(m.id)) return;
  state.inflight.add(m.id);
  try {
    const ack = await t.send(m);
    const stored = state.messages.get(msgKey(m));
    if (stored && !stored.seq) {
      stored.seq = ack.seq;
      stored.ts = ack.ts;
      stored.pending = false;
    }
    removeFromOutbox(m.id);
    renderMessages();
  } catch (e) {
    if (e.fatal) {                 // server rejected it: show as failed
      const stored = state.messages.get(msgKey(m));
      if (stored) { stored.failed = e.message; stored.pending = false; }
      removeFromOutbox(m.id);
      renderMessages();
    }
    // otherwise: stays in the outbox, re-sent when we are online again
  } finally {
    state.inflight.delete(m.id);
  }
}

let flushing = false;
async function flushOutbox() {
  // Oldest first and one at a time, so the conversation keeps its order
  // (parallel HTTP requests in Protocol B could otherwise overtake each other).
  // The flag stops two flushes (reconnect + 5 s timer) running at once.
  if (flushing) return;
  flushing = true;
  try {
    for (const m of [...state.outbox]) await trySend(m);
  } finally {
    flushing = false;
  }
}

function removeFromOutbox(id) {
  const before = state.outbox.length;
  state.outbox = state.outbox.filter(m => m.id !== id);
  if (state.outbox.length !== before) saveOutbox();
}

// ============================================================ USERS, GROUPS
async function refreshLists() {
  try {
    const [users, groups] = await Promise.all([
      api("GET", "/api/users"),
      api("GET", "/api/groups", null, state.token),
    ]);
    state.users = users;
    state.groups = groups;
    renderChatList();
    renderHeader();
  } catch (e) { /* offline: keep old lists */ }
}

function openGroupDialog() {
  const box = $("#group-members");
  box.innerHTML = state.users.filter(u => u.username !== state.me).map(u =>
    `<label><input type="checkbox" value="${escapeHtml(u.username)}"> ${escapeHtml(u.username)}</label>`
  ).join("") || "<p class='muted'>No other users yet.</p>";
  $("#group-name").value = "";
  $("#group-error").textContent = "";
  $("#group-dialog").showModal();
}

async function createGroup(ev) {
  ev.preventDefault();
  const members = [...document.querySelectorAll("#group-members input:checked")].map(i => i.value);
  try {
    const g = await api("POST", "/api/groups",
                        { name: $("#group-name").value, members }, state.token);
    $("#group-dialog").close();
    await refreshLists();
    openChat("g:" + g.id);
  } catch (e) {
    $("#group-error").textContent = e.message;
  }
}

// ================================================================ RENDERING
function lastMessageOf(key) {
  let last = null;
  for (const m of state.messages.values()) {
    if (chatKeyOf(m) === key && (!last || m.ts > last.ts)) last = m;
  }
  return last;
}

function renderChatList() {
  const items = [];
  for (const g of state.groups) {
    items.push({ key: "g:" + g.id, name: g.name, group: true,
                 sub: g.members.length + " members" });
  }
  for (const u of state.users) {
    items.push({ key: "u:" + u.username, name: u.username + (u.username === state.me ? " (you)" : ""),
                 online: u.online });
  }
  for (const it of items) it.last = lastMessageOf(it.key);
  // Chats with recent messages first
  items.sort((a, b) => (b.last ? b.last.ts : 0) - (a.last ? a.last.ts : 0));

  $("#chat-list").innerHTML = items.map(it => {
    const unread = state.unread[it.key] || 0;
    const preview = it.last ? escapeHtml(it.last.body.slice(0, 40)) : (it.sub || "");
    const dot = it.group ? `<span class="avatar group">#</span>`
      : `<span class="avatar">${escapeHtml(it.name[0].toUpperCase())}<i class="${it.online ? "on" : ""}"></i></span>`;
    return `<li data-key="${escapeHtml(it.key)}" class="${it.key === state.current ? "active" : ""}">
      ${dot}
      <span class="meta"><b>${escapeHtml(it.name)}</b><small>${preview}</small></span>
      ${unread ? `<span class="badge">${unread}</span>` : ""}
    </li>`;
  }).join("");
}

function renderHeader() {
  const key = state.current;
  if (!key) return;
  if (key.startsWith("g:")) {
    const g = state.groups.find(g => "g:" + g.id === key);
    $("#chat-title").textContent = g ? g.name : "Group";
    $("#chat-sub").textContent = g ? g.members.join(", ") : "";
  } else {
    const name = key.slice(2);
    const u = state.users.find(u => u.username === name);
    $("#chat-title").textContent = name;
    $("#chat-sub").textContent = u && u.online ? "online" : "offline";
  }
}

function renderMessages() {
  const box = $("#messages");
  if (!state.current) { box.innerHTML = ""; return; }
  const isGroup = state.current.startsWith("g:");
  // Order: server seq when known; my pending ones go last (by time).
  const list = [...state.messages.values()]
    .filter(m => chatKeyOf(m) === state.current)
    .sort((a, b) => (a.seq || Infinity) - (b.seq || Infinity) || a.ts - b.ts);
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  box.innerHTML = list.map(m => {
    const mine = m.from === state.me;
    const level = m.group == null ? state.ticks.get(m.id) || 1 : 1;   // no receipts in groups
    const tick = m.failed ? `<span class="tick fail" title="${escapeHtml(m.failed)}">✗ not sent</span>`
      : m.pending ? `<span class="tick" title="waiting for server">⏳</span>`
      : !mine ? ""
      : level === 3 ? `<span class="tick read" title="read">✓✓</span>`
      : level === 2 ? `<span class="tick" title="delivered to the other phone">✓✓</span>`
      : `<span class="tick" title="stored on server, seq ${m.seq}">✓</span>`;
    return `<div class="msg ${mine ? "mine" : ""}">
      ${isGroup && !mine ? `<div class="from">${escapeHtml(m.from)}</div>` : ""}
      <div class="body">${escapeHtml(m.body)}</div>
      <div class="info">${formatTime(m.ts)} ${tick}</div>
    </div>`;
  }).join("");
  if (nearBottom || list.length && list[list.length - 1].from === state.me) {
    box.scrollTop = box.scrollHeight;
  }
}

function renderAll() {
  renderChatList();
  renderHeader();
  renderMessages();
  document.body.classList.toggle("in-chat", !!state.current);
  $("#no-chat").hidden = !!state.current;
}

function openChat(key) {
  state.current = key;
  delete state.unread[key];
  renderAll();
  scheduleReceipts();               // the messages in this chat are now "read"
  $("#messages").scrollTop = $("#messages").scrollHeight;
  if (window.matchMedia("(min-width: 760px)").matches) $("#input").focus();
}

// ============================================================ LATENCY (RTT)
async function updateRtt() {
  const t = state.transport;
  if (!t || !t.online) { $("#rtt-btn").textContent = "— ms"; return; }
  try {
    const rtt = await t.ping();
    $("#rtt-btn").textContent = rtt.toFixed(0) + " ms";
  } catch (e) { /* ignore */ }
}

async function runLatencyTest() {
  const out = $("#rtt-result");
  const t = state.transport;
  if (!t || !t.online) { out.textContent = "Not connected."; return; }
  const samples = [];
  for (let i = 0; i < 20; i++) {
    out.textContent = `Running ${i + 1}/20 ...`;
    try { samples.push(await t.ping()); } catch (e) { /* lost ping */ }
  }
  if (!samples.length) { out.textContent = "All pings failed."; return; }
  const avg = samples.reduce((a, b) => a + b, 0) / samples.length;
  const sorted = [...samples].sort((a, b) => a - b);
  out.textContent =
    `Protocol : ${t.name}\n` +
    `Samples  : ${samples.length}/20\n` +
    `Average  : ${avg.toFixed(1)} ms\n` +
    `Median   : ${sorted[Math.floor(sorted.length / 2)].toFixed(1)} ms\n` +
    `Min / Max: ${sorted[0].toFixed(1)} / ${sorted[sorted.length - 1].toFixed(1)} ms`;
}

// ============================================================== WIRING UP
function autoGrow(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 120) + "px";
}

function init() {
  $("#login-form").addEventListener("submit", (e) => { e.preventDefault(); doAuth("login"); });
  $("#register-btn").addEventListener("click", () => {
    if ($("#login-form").reportValidity()) doAuth("register");
  });
  $("#logout-btn").addEventListener("click", logout);
  $("#proto-btn").addEventListener("click", switchProtocol);
  $("#new-group-btn").addEventListener("click", openGroupDialog);
  $("#group-form").addEventListener("submit", createGroup);
  $("#group-cancel").addEventListener("click", () => $("#group-dialog").close());
  $("#rtt-btn").addEventListener("click", () => $("#rtt-dialog").showModal());
  $("#rtt-run").addEventListener("click", runLatencyTest);
  $("#rtt-close").addEventListener("click", () => $("#rtt-dialog").close());
  $("#back-btn").addEventListener("click", () => { state.current = null; renderAll(); });

  $("#chat-list").addEventListener("click", (e) => {
    const li = e.target.closest("li[data-key]");
    if (li) openChat(li.dataset.key);
  });

  const input = $("#input");
  // On a phone (touch screen) Enter makes a NEW LINE and the Send button
  // sends, so multi-line messages can be typed. On a laptop keyboard, Enter
  // sends and Shift+Enter makes a new line.
  const touchKeyboard = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
  input.addEventListener("input", () => autoGrow(input));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !touchKeyboard) {
      e.preventDefault();
      const form = $("#composer");
      // requestSubmit() is missing on iOS < 16: fall back to a submit event
      if (form.requestSubmit) form.requestSubmit();
      else form.dispatchEvent(new Event("submit", { cancelable: true }));
    }
  });
  $("#composer").addEventListener("submit", (e) => {
    e.preventDefault();
    sendMessage(input.value);
    input.value = "";
    autoGrow(input);
    input.focus();
  });

  // Back to the app (screen unlocked, tab shown): the open chat is now read.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") scheduleReceipts();
  });

  setInterval(updateRtt, 5000);
  // Safety net: retry anything still waiting in the outbox every 5 s
  // (e.g. an ACK that timed out while the connection itself stayed up).
  setInterval(() => { if (state.outbox.length) flushOutbox(); }, 5000);

  // Already logged in on this device? Continue the session.
  const s = store.get("session", null);
  if (s && s.token) {
    const radio = document.querySelector(`input[name=proto][value=${s.proto || "jsonws"}]`);
    if (radio) radio.checked = true;
    startSession(s.username, s.token, s.proto || "jsonws");
  }
}

init();
