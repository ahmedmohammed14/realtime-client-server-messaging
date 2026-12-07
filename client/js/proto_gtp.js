/*
 * proto_gtp.js -- Client side of PROTOCOL B (GTP/1.0 over HTTP long-polling).
 * Owner: Member 3 (Protocol B)
 *
 * Same interface as JsonWsTransport (see proto_jsonws.js).
 * Full protocol description: server/protocols/gtp.py
 *
 * How real-time works without a permanent socket (LONG-POLLING):
 *   1. POST /gtp  "POLL GTP/1.0 / Since: 57"
 *   2. The server does NOT answer until a new message exists (max 25 s).
 *   3. As soon as the answer arrives we process it and immediately POLL again.
 * So a new message is delivered as soon as it is stored -- the cost is one
 * new HTTP request per delivery, plus an empty answer every 25 s.
 *
 * HEARTBEAT: GTP has no permanent socket, so the server can't see a phone
 * disappear (airplane mode). Every 2 s the phone sends a tiny PING; when they
 * stop, the server marks it offline within GTP_ONLINE_GRACE (7 s). Every
 * request also carries a random "Client-Id" (one per open page) so the server
 * can count connected devices, not just users.
 */
"use strict";

const GTP_VERSION = "GTP/1.0";
const enc = new TextEncoder();
const dec = new TextDecoder();

/** Build one GTP request as bytes. Content-Length counts UTF-8 BYTES. */
function gtpEncode(command, headers, bodyText) {
  const body = enc.encode(bodyText || "");
  let head = `${command} ${GTP_VERSION}\r\n`;
  for (const [k, v] of Object.entries(headers)) {
    head += `${k}: ${String(v).replace(/[\r\n]/g, " ")}\r\n`;
  }
  if (body.length) head += `Content-Length: ${body.length}\r\n`;
  head += "\r\n";
  const headBytes = enc.encode(head);
  const out = new Uint8Array(headBytes.length + body.length);
  out.set(headBytes, 0);
  out.set(body, headBytes.length);
  return out;
}

/** Find the first "\r\n\r\n" in bytes starting at `from`; -1 if none. */
function findBlankLine(bytes, from) {
  for (let i = from; i + 3 < bytes.length; i++) {
    if (bytes[i] === 13 && bytes[i + 1] === 10 && bytes[i + 2] === 13 && bytes[i + 3] === 10) return i;
  }
  return -1;
}

/** Parse "first line + headers" text into {first, headers(lower-case keys)}. */
function parseHead(text) {
  const lines = text.split("\r\n");
  const headers = {};
  for (const line of lines.slice(1)) {
    const i = line.indexOf(":");
    if (i > 0) headers[line.slice(0, i).trim().toLowerCase()] = line.slice(i + 1).trim();
  }
  return { first: lines[0], headers };
}

/**
 * Parse a full GTP response: status line, headers, then (for POLL) a list of
 * MSG blocks, each framed by its own Content-Length.
 */
function gtpDecodeResponse(bytes) {
  const end = findBlankLine(bytes, 0);
  if (end < 0) throw new Error("GTP: malformed response");
  const { first, headers } = parseHead(dec.decode(bytes.subarray(0, end)));
  const [version, code, ...reason] = first.split(" ");
  if (version !== GTP_VERSION) throw new Error("GTP: wrong version");
  const res = { code: Number(code), reason: reason.join(" "), headers, messages: [] };

  let pos = end + 4;
  while (pos < bytes.length) {
    const hEnd = findBlankLine(bytes, pos);
    if (hEnd < 0) throw new Error("GTP: truncated MSG block");
    const blk = parseHead(dec.decode(bytes.subarray(pos, hEnd)));
    const len = Number(blk.headers["content-length"]);
    const bodyStart = hEnd + 4;
    const body = dec.decode(bytes.subarray(bodyStart, bodyStart + len));
    pos = bodyStart + len;
    const h = blk.headers;
    res.messages.push({
      seq: Number(blk.first.split(" ")[1]),
      id: h["msg-id"],
      from: h["from"],
      to: h["to"] || null,
      group: h["group"] !== undefined ? Number(h["group"]) : null,
      group_name: h["group-name"] || null,
      body,
      ts: Number(h["time"]),
      receipt: h["receipt"] || null,      // "delivered" / "read" for a receipt
    });
  }
  return res;
}

class GtpTransport {
  constructor(opts) {
    this.opts = opts;
    this.name = "GTP";
    this.online = false;
    this.stopped = false;
    this.pollAbort = null;
    this.retryDelay = 500;
    this.clientId = newMessageId();   // identifies this open page (device)
    this.heartbeat = null;
    this.hbBusy = false;
  }

  /** Send one GTP request inside an HTTP POST and decode the answer. */
  async _request(command, headers, body, timeoutMs, signal) {
    const ctrl = new AbortController();
    const onAbort = () => ctrl.abort();
    if (signal) signal.addEventListener("abort", onAbort);
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const res = await fetch("/gtp", {
        method: "POST",
        headers: { "Content-Type": "text/plain; charset=utf-8" },
        body: gtpEncode(command,
                        Object.assign({ Token: this.opts.token, "Client-Id": this.clientId }, headers),
                        body),
        signal: ctrl.signal,
      });
      return gtpDecodeResponse(new Uint8Array(await res.arrayBuffer()));
    } finally {
      clearTimeout(timer);
      if (signal) signal.removeEventListener("abort", onAbort);
    }
  }

  start() {
    this.stopped = false;
    this._wake = () => {
      // Returning to the tab / getting network back: restart the poll now
      if (document.visibilityState !== "hidden" && this.pollAbort) {
        this.wakeAbort = true;           // not an error: just poll again now
        this.pollAbort.abort();
      }
    };
    window.addEventListener("online", this._wake);
    document.addEventListener("visibilitychange", this._wake);
    this.heartbeat = setInterval(() => this._beat(), 2000);
    this._loop();
  }

  /** Heartbeat: a PING every 2 s while online. If it fails, the connection
   *  is gone: abort the waiting POLL so the loop notices "offline" at once. */
  _beat() {
    if (!this.online || this.stopped || this.hbBusy) return;
    this.hbBusy = true;
    this.ping()
      .catch(() => { if (this.pollAbort) this.pollAbort.abort(); })
      .finally(() => { this.hbBusy = false; });
  }

  stop() {
    this.stopped = true;
    this.online = false;
    clearInterval(this.heartbeat);
    window.removeEventListener("online", this._wake);
    document.removeEventListener("visibilitychange", this._wake);
    if (this.pollAbort) this.pollAbort.abort();
  }

  async _loop() {
    this.opts.onStatus("connecting");
    while (!this.stopped) {
      try {
        if (!this.online) {
          // Quick PING first so we show "online" without waiting 25 s.
          const r = await this._request("PING", { T: Date.now() }, "", 5000);
          if (r.code === 401) { this.stopped = true; this.opts.onStatus("auth_failed"); return; }
          this.online = true;
          this.retryDelay = 500;
          this.opts.onStatus("online");
        }
        this.pollAbort = new AbortController();
        const r = await this._request("POLL", { Since: this.opts.getLastSeq() }, "",
                                      35000, this.pollAbort.signal);
        if (r.code === 401) { this.stopped = true; this.opts.onStatus("auth_failed"); return; }
        if (r.code !== 200) throw new Error(r.headers.error || r.reason);
        if (r.messages.length) this.opts.onMessages(r.messages);
        // No push events in a pull protocol: refresh presence/groups per poll.
        this.opts.onEvent({ type: "poll" });
      } catch (e) {
        if (this.stopped) return;
        if (this.wakeAbort) { this.wakeAbort = false; continue; }
        if (this.online) { this.online = false; this.opts.onStatus("offline"); }
        await new Promise(r => setTimeout(r, this.retryDelay));
        this.retryDelay = Math.min(this.retryDelay * 2, 5000);
      }
    }
  }

  async send(msg) {
    if (!this.online) throw new Error("offline");
    const headers = { "Msg-Id": msg.id };
    if (msg.group != null) headers.Group = msg.group; else headers.To = msg.to;
    if (msg.receipt) headers.Receipt = msg.receipt;
    let r;
    try {
      r = await this._request("SEND", headers, msg.body, 8000);
    } catch (e) {
      // Network failure: make the poll loop notice we are offline now,
      // instead of when its 35 s timeout expires.
      if (this.pollAbort) this.pollAbort.abort();
      throw e;
    }
    if (r.code !== 200) {
      const err = new Error(r.headers.error || r.reason);
      err.fatal = r.code !== 401;        // bad request: retrying will not help
      throw err;
    }
    return { seq: Number(r.headers.seq), ts: Number(r.headers.time),
             duplicate: r.headers.duplicate === "yes" };
  }

  async ping() {
    const t = performance.now();
    const r = await this._request("PING", { T: Date.now() }, "", 5000);
    if (r.code !== 200) throw new Error(r.reason);
    return performance.now() - t;
  }
}
