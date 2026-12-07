/*
 * metrics.js -- Polls GET /api/metrics every second and draws the dashboard.
 * Owner: Member 4 (Client UI, Metrics & Performance)
 * Charts are drawn by hand on <canvas> (no library needed).
 */
"use strict";

const fmtBytes = (n) => n >= 1048576 ? (n / 1048576).toFixed(1) + " MB"
  : n >= 1024 ? (n / 1024).toFixed(1) + " KB" : n + " B";
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

let history = [];

/** Draw a small line chart. series = [{key, color}] over `history`. */
function drawChart(canvas, series) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  const pad = { l: 48, r: 8, t: 8, b: 18 };
  const max = Math.max(1, ...history.flatMap(p => series.map(s => p[s.key])));
  const x = (i) => pad.l + (w - pad.l - pad.r) * (history.length < 2 ? 0 : i / (history.length - 1));
  const y = (v) => h - pad.b - (h - pad.t - pad.b) * (v / max);

  // recessive grid + axis labels
  ctx.strokeStyle = css("--line"); ctx.fillStyle = css("--muted");
  ctx.font = "11px system-ui"; ctx.lineWidth = 1;
  for (let k = 0; k <= 2; k++) {
    const v = max * k / 2, yy = y(v);
    ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke();
    ctx.fillText(v >= 1000 ? (v / 1000).toFixed(1) + "k" : v.toFixed(v < 10 ? 1 : 0), 4, yy + 4);
  }
  ctx.fillText("last 60 s", pad.l, h - 4);

  for (const s of series) {
    ctx.strokeStyle = s.color; ctx.lineWidth = 2; ctx.lineJoin = "round";
    ctx.beginPath();
    history.forEach((p, i) => (i ? ctx.lineTo(x(i), y(p[s.key])) : ctx.moveTo(x(i), y(p[s.key]))));
    ctx.stroke();
  }
  canvas._geom = { x, pad, w, series };
}

/** Hover tooltip: show the values of the nearest sample. */
function attachTooltip(canvas, label) {
  const tip = canvas.nextElementSibling;
  canvas.addEventListener("mousemove", (e) => {
    const g = canvas._geom;
    if (!g || history.length < 2) return;
    const rect = canvas.getBoundingClientRect();
    const px = e.clientX - rect.left;
    const i = Math.round((px - g.pad.l) / (g.w - g.pad.l - g.pad.r) * (history.length - 1));
    const p = history[Math.max(0, Math.min(history.length - 1, i))];
    tip.innerHTML = g.series.map(s => `${label(s.key)}: <b>${p[s.key]}</b>`).join("<br>");
    tip.style.display = "block";
    tip.style.left = Math.min(px + 14, rect.width - 120) + "px";
    tip.style.top = "40px";
  });
  canvas.addEventListener("mouseleave", () => { tip.style.display = "none"; });
}

function tile(k, v, main) {
  return `<div class="tile${main ? " main" : ""}"><div class="v">${v}</div><div class="k">${k}</div></div>`;
}

async function refresh() {
  let m;
  try {
    m = await (await fetch("/api/metrics")).json();
  } catch (e) {
    document.getElementById("up").textContent = "— server unreachable";
    return;
  }
  history = m.history;
  document.getElementById("up").textContent = `— uptime ${m.uptime_s}s`;
  document.getElementById("tiles").innerHTML = [
    tile("<b>Active connections</b> (connected phones / browsers)", m.clients_connected, true),
    tile("Online users", m.online_users),
    tile("Messages / second", m.rate.msgs_ps),
    tile("WebSocket sessions (A)", m.ws_active),
    tile("GTP polls waiting (B)", m.gtp_polls_waiting),
    tile("Messages this run", m.messages_total),
    tile("Messages in database", m.messages_in_db),
    tile("Receive rate", fmtBytes(m.rate.in_bps) + "/s"),
    tile("Send rate", fmtBytes(m.rate.out_bps) + "/s"),
    tile("Closed cleanly / abruptly", `${m.closed_clean} / ${m.closed_abrupt}`),
    tile("HTTP requests", m.http_requests),
    tile("TCP sockets open (incl. idle keep-alive)", m.tcp_active),
  ].join("");
  document.getElementById("online-table").innerHTML = m.online.length
    ? m.online.map(o => `<tr><td>${o.user.replace(/[<>&]/g, "")}</td>
        <td>${o.protocol_a ? o.protocol_a + " × A (JSON-WS)" : ""}${o.protocol_a && o.protocol_b ? " + " : ""}${o.protocol_b ? o.protocol_b + " × B (GTP)" : ""}</td></tr>`).join("")
    : "<tr><td colspan='2' class='muted'>nobody is connected</td></tr>";
  document.getElementById("proto-table").innerHTML = ["jsonws", "gtp", "http"].map(p => `
    <tr><td>${p}</td><td>${m.messages[p]}</td><td>${m.duplicates[p]}</td>
    <td>${fmtBytes(m.bytes_in[p])}</td><td>${fmtBytes(m.bytes_out[p])}</td>
    <td>${m.avg_processing_ms[p] ?? "—"}</td></tr>`).join("");
  drawChart(document.getElementById("c-bytes"),
            [{ key: "in_bps", color: css("--s1") }, { key: "out_bps", color: css("--s2") }]);
  drawChart(document.getElementById("c-msgs"), [{ key: "msgs_ps", color: css("--s1") }]);
}

attachTooltip(document.getElementById("c-bytes"), k => k === "in_bps" ? "received B/s" : "sent B/s");
attachTooltip(document.getElementById("c-msgs"), () => "msgs/s");
refresh();
setInterval(refresh, 1000);
