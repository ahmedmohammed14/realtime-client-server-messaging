"""
metrics.py -- Real-time server statistics for monitoring and debugging.

Owner: Member 4 (Client UI, Metrics & Performance)

Collected numbers (shown live on http://<server>:8080/metrics.html and
printed to the console every 10 s):
  * active TCP connections, active WebSocket sessions, online users
  * bytes received / sent per protocol  -> transmission rate in bytes/s
  * messages stored per protocol        -> message rate in msgs/s
  * duplicates dropped (re-sent messages the server recognised)
  * average server processing time per message (store + fan-out)
  * connections closed cleanly vs. abruptly (e.g. phone lost Wi-Fi)

Rates are computed by a background task that samples the counters once per
second and keeps the last 60 samples for the charts.
"""

import asyncio
import collections
import time

PROTOCOLS = ("jsonws", "gtp", "http")   # 'http' = static files + /api


class Metrics:
    def __init__(self):
        self.started = time.time()
        self.bytes_in = dict.fromkeys(PROTOCOLS, 0)
        self.bytes_out = dict.fromkeys(PROTOCOLS, 0)
        self.messages = dict.fromkeys(PROTOCOLS, 0)
        self.duplicates = dict.fromkeys(PROTOCOLS, 0)
        self.proc_time_total = dict.fromkeys(PROTOCOLS, 0.0)
        self.http_requests = 0
        self.tcp_active = 0
        self.tcp_total = 0
        self.ws_active = 0
        self.closed_clean = 0
        self.closed_abrupt = 0
        # rolling one-sample-per-second history for the dashboard charts
        self.history = collections.deque(maxlen=60)
        self._last = None

    # -------------------------------------------------- counters (called often)
    def add_in(self, proto, n):
        self.bytes_in[proto] += n

    def add_out(self, proto, n):
        self.bytes_out[proto] += n

    def message_stored(self, proto, seconds):
        self.messages[proto] += 1
        self.proc_time_total[proto] += seconds

    def duplicate_dropped(self, proto):
        self.duplicates[proto] += 1

    # -------------------------------------------------- sampling (once per s)
    def _sample(self):
        now = time.time()
        totals = (sum(self.bytes_in.values()), sum(self.bytes_out.values()),
                  sum(self.messages.values()))
        if self._last is not None:
            t0, (bi0, bo0, m0) = self._last
            dt = max(now - t0, 1e-6)
            self.history.append({
                "t": round(now, 1),
                "in_bps": round((totals[0] - bi0) / dt),
                "out_bps": round((totals[1] - bo0) / dt),
                "msgs_ps": round((totals[2] - m0) / dt, 2),
            })
        self._last = (now, totals)

    async def run_sampler(self, chat, log_every=10):
        tick = 0
        while True:
            self._sample()
            tick += 1
            if tick % log_every == 0:
                s = self.snapshot(chat)
                print("[metrics] clients=%d tcp=%d ws=%d online=%d msgs=%d in=%dB/s out=%dB/s"
                      % (s["clients_connected"], s["tcp_active"], s["ws_active"], s["online_users"],
                         s["messages_total"], s["rate"]["in_bps"],
                         s["rate"]["out_bps"]))
            await asyncio.sleep(1)

    # ---------------------------------------------------------- JSON snapshot
    def snapshot(self, chat):
        last = self.history[-1] if self.history else {"in_bps": 0, "out_bps": 0,
                                                      "msgs_ps": 0}
        avg_proc_ms = {
            p: round(1000 * self.proc_time_total[p] / self.messages[p], 3)
            if self.messages[p] else None for p in PROTOCOLS}
        return {
            "uptime_s": round(time.time() - self.started),
            "tcp_active": self.tcp_active,
            "tcp_total": self.tcp_total,
            "ws_active": self.ws_active,
            "online_users": chat.online_count(),
            "clients_connected": chat.connected_clients(),
            "online": chat.online_details(),
            "gtp_polls_waiting": chat.polls_waiting(),
            "http_requests": self.http_requests,
            "closed_clean": self.closed_clean,
            "closed_abrupt": self.closed_abrupt,
            "messages_total": sum(self.messages.values()),
            "messages_in_db": chat.storage.count_messages(),
            "messages": self.messages,
            "duplicates": self.duplicates,
            "bytes_in": self.bytes_in,
            "bytes_out": self.bytes_out,
            "avg_processing_ms": avg_proc_ms,
            "rate": last,
            "history": list(self.history),
        }
