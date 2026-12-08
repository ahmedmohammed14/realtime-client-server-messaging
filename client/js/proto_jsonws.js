/*
 * proto_jsonws.js -- Client side of PROTOCOL A (JSON over WebSocket).
 * Owner: Member 2 (Protocol A)
 *
 * See server/protocols/jsonws.py for the full message list.
 *
 * Both protocol classes (this one and GtpTransport) expose the SAME interface,
 * so app.js does not care which one is in use:
 *
 *   new XTransport({token, getLastSeq, onMessages, onEvent, onStatus})
 *   .start()               connect (and keep reconnecting forever)
 *   .stop()                disconnect for good (logout / protocol switch)
 *   .send(msg) -> Promise  resolves {seq, ts, duplicate} when the server ACKs
 *   .ping()    -> Promise  resolves round-trip time in ms
 *   .online               true while connected
 *
 * onStatus(state): "connecting" | "online" | "offline" | "auth_failed"
 */
"use strict";

class JsonWsTransport {
  constructor(opts) {
    this.opts = opts;
    this.name = "JSON-WS";
    this.ws = null;
    this.online = false;
    this.stopped = false;
    this.retryDelay = 500;          // grows on repeated failures (backoff)
    this.pending = new Map();       // message id -> {resolve, reject}
    this.pings = new Map();         // ping t -> resolve
    this.heartbeat = null;
  }

  start() {
    this.stopped = false;
    this._connect();
    // A phone that wakes up / gets Wi-Fi back should reconnect right away.
    this._wake = () => this._checkNow();
    window.addEventListener("online", this._wake);
    document.addEventListener("visibilitychange", this._wake);
  }

  stop() {
    this.stopped = true;
    window.removeEventListener("online", this._wake);
    document.removeEventListener("visibilitychange", this._wake);
    clearInterval(this.heartbeat);
    clearTimeout(this.connectTimer);
    const old = this.ws;
    this.ws = null;
    if (old) old.close();
    this.online = false;
    // Fail unacknowledged sends right away (not fatal): app.js keeps them in
    // its outbox and re-sends them with the next transport.
    for (const p of this.pending.values()) p.reject(new Error("stopped"));
    this.pending.clear();
  }

  _connect() {
    if (this.stopped) return;
    this.opts.onStatus("connecting");
    const scheme = location.protocol === "https:" ? "wss://" : "ws://";
    const ws = new WebSocket(scheme + location.host + "/ws");
    this.ws = ws;
    // If we are not authenticated within 8 s (e.g. Wi-Fi dead, SYN lost),
    // give up on this attempt and try again instead of waiting for minutes.
    clearTimeout(this.connectTimer);
    this.connectTimer = setTimeout(() => {
      if (this.ws === ws && !this.online) this._forceReconnect();
    }, 8000);

    ws.onopen = () => {
      // First frame must authenticate and say what we already have.
      this._raw({ type: "auth", token: this.opts.token, since: this.opts.getLastSeq() });
    };

    ws.onmessage = (ev) => {
      let m;
      try { m = JSON.parse(ev.data); } catch (e) { return; }
      this._onFrame(m);
    };

    ws.onclose = () => {
      if (this.ws !== ws) return;          // an old socket, ignore
      this._goOffline();
      if (!this.stopped) {
        setTimeout(() => this._connect(), this.retryDelay);
        this.retryDelay = Math.min(this.retryDelay * 2, 5000);
      }
    };
    ws.onerror = () => { /* onclose always follows */ };
  }

  _onFrame(m) {
    switch (m.type) {
      case "auth_ok":
        clearTimeout(this.connectTimer);
        this.online = true;
        this.retryDelay = 500;
        this._startHeartbeat();
        break;
      case "batch":                       // catch-up after (re)connecting
        this.opts.onMessages(m.messages);
        break;
      case "sync_done":
        this.opts.onStatus("online");     // now fully up to date
        break;
      case "msg":                         // live push
        this.opts.onMessages([m.message]);
        break;
      case "ack": {
        const p = this.pending.get(m.id);
        if (p) { this.pending.delete(m.id); p.resolve(m); }
        break;
      }
      case "error": {
        if (m.error === "auth_failed") {
          this.stopped = true;
          this.opts.onStatus("auth_failed");
          return;
        }
        const p = m.id && this.pending.get(m.id);
        if (p) {
          this.pending.delete(m.id);
          const err = new Error(m.error);
          err.fatal = true;               // server refused it: do not retry
          p.reject(err);
        }
        break;
      }
      case "pong": {
        const r = this.pings.get(m.t);
        if (r) { this.pings.delete(m.t); r(performance.now() - m.t); }
        break;
      }
      case "presence":
      case "groups":
        this.opts.onEvent(m);
        break;
    }
  }

  _goOffline() {
    this.online = false;
    clearInterval(this.heartbeat);
    // Unacknowledged sends fail (NOT fatal): app.js keeps them in its
    // outbox and re-sends them after reconnecting.
    for (const p of this.pending.values()) p.reject(new Error("disconnected"));
    this.pending.clear();
    this.pings.clear();
    this.opts.onStatus("offline");
  }

  _raw(obj) {
    this.ws.send(JSON.stringify(obj));
  }

  send(msg) {
    if (!this.online) return Promise.reject(new Error("offline"));
    const frame = { type: "send", id: msg.id, body: msg.body };
    if (msg.group != null) frame.group = msg.group; else frame.to = msg.to;
    if (msg.receipt) frame.receipt = msg.receipt;     // "delivered" / "read"
    const p = new Promise((resolve, reject) => this.pending.set(msg.id, { resolve, reject }));
    this._raw(frame);
    const ws = this.ws;
    return withTimeout(p, 5000, "send")
      .catch((e) => {
        // On a healthy link the ACK comes back in milliseconds. No ACK after
        // 5 s means the connection is silently dead (e.g. out of Wi-Fi range):
        // reconnect now instead of waiting for the next heartbeat.
        if (e.message === "send timed out" && this.ws === ws && !this.stopped) {
          this._forceReconnect();
        }
        throw e;
      })
      .finally(() => this.pending.delete(msg.id));
  }

  ping() {
    if (!this.online) return Promise.reject(new Error("offline"));
    const t = performance.now();
    const p = new Promise(resolve => this.pings.set(t, resolve));
    this._raw({ type: "ping", t });
    return withTimeout(p, 5000, "ping");
  }

  /** App-level heartbeat: if a ping gets no answer the socket is dead. */
  _startHeartbeat() {
    clearInterval(this.heartbeat);
    this.heartbeat = setInterval(() => this._checkNow(), 15000);
  }

  _checkNow() {
    if (this.stopped || document.visibilityState === "hidden") return;
    if (!this.ws || this.ws.readyState === WebSocket.CLOSED) {
      this._forceReconnect();
      return;
    }
    if (this.online) {
      this.ping().catch(() => this._forceReconnect());
    }
  }

  /**
   * A dead socket's close() can take a long time to fire onclose (the browser
   * waits for the closing handshake), so we abandon it and reconnect now.
   */
  _forceReconnect() {
    const old = this.ws;
    this.ws = null;                 // its onclose will now be ignored
    try { old && old.close(); } catch (e) { /* ignore */ }
    this._goOffline();
    this.retryDelay = 500;
    if (!this.stopped) this._connect();
  }
}
