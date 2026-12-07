"""
benchmark.py -- Performance measurements for the report.

Owner: Member 4 (Client UI, Metrics & Performance)

Start the server first (python -m server.main), then from the project root:

  python tools/benchmark.py latency  --n 200 --size 50      # Metric 1
  (--size N sets the message size in bytes; default 50)
  python tools/benchmark.py scale    --clients 2 10 20 50   # Metric 3
  python tools/benchmark.py group    --sizes 2 4 8 16       # additional feature
  add  --host 192.168.1.5  to measure over Wi-Fi from ANOTHER laptop.

Why sender and receiver run in the SAME process: then "time sent" and
"time received" come from the same clock, so one-way latency
(sender -> server -> recipient) is exact. Two phones have different clocks,
which is why the phone app measures round-trip time (RTT) with PING instead.

Results are printed as a table and appended to results/benchmarks.csv.
"""

import argparse
import asyncio
import csv
import os
import statistics
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clients import CLIENTS, create_group, register_or_login  # noqa: E402

RESULTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "results", "benchmarks.csv")


def body(text, size):
    """Message text padded with 'x' to exactly `size` bytes (rubric: state the size)."""
    return text + " " + "x" * max(0, size - len(text) - 1) if size > len(text) else text


def summarize(samples_ms):
    s = sorted(samples_ms)
    return {"n": len(s), "avg_ms": round(statistics.mean(s), 2),
            "p50_ms": round(s[len(s) // 2], 2),
            "p95_ms": round(s[min(len(s) - 1, int(len(s) * 0.95))], 2),
            "max_ms": round(s[-1], 2)}


def save(rows):
    os.makedirs(os.path.dirname(RESULTS), exist_ok=True)
    new = not os.path.exists(RESULTS)
    keys = ["time", "test", "protocol", "param", "msg_bytes", "n", "avg_ms", "p50_ms", "p95_ms",
            "max_ms", "throughput_msgs_s"]
    with open(RESULTS, "a", newline="") as f:
        w = csv.DictWriter(f, keys, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rows:
            w.writerow(dict(r, time=time.strftime("%Y-%m-%d %H:%M:%S")))
    print("\n(saved to %s)" % RESULTS)


def print_table(rows):
    cols = ["test", "protocol", "param", "msg_bytes", "n", "avg_ms", "p50_ms", "p95_ms", "max_ms",
            "throughput_msgs_s"]
    print(" | ".join("%-10s" % c for c in cols))
    for r in rows:
        print(" | ".join("%-10s" % r.get(c, "") for c in cols))


async def make_client(args, proto, name):
    token = await register_or_login(args.host, args.port, name)
    c = CLIENTS[proto](args.host, args.port, token, since=0)  # fresh users: no history
    await c.start()
    return c


async def wait_for_id(client, msg_id, timeout=10):
    while True:
        m = await client.next_message(timeout)
        if m["id"] == msg_id:
            return


# ------------------------------------------------------------------ tests
async def bench_latency(args):
    """One message at a time, A -> B: pure latency, no queueing."""
    rows = []
    run = uuid.uuid4().hex[:4]
    for proto in args.protocols:
        a = await make_client(args, proto, "benchA_" + run)
        b = await make_client(args, proto, "benchB_" + run)
        samples = []
        for i in range(args.n):
            mid = str(uuid.uuid4())
            t0 = time.perf_counter()
            await a.send(body("latency test %d" % i, args.size), to="benchB_" + run, msg_id=mid)
            await wait_for_id(b, mid)
            samples.append((b.recv_times[mid] - t0) * 1000)
        rows.append(dict(summarize(samples), test="latency", protocol=proto, param="1:1",
                         msg_bytes=args.size))
        await a.close(); await b.close()
    return rows


async def bench_scale(args):
    """K sender/receiver pairs all sending at once: latency under load."""
    rows = []
    for proto in args.protocols:
        for k in args.clients:
            run = uuid.uuid4().hex[:4]
            pairs = []
            for i in range(k // 2):
                s = await make_client(args, proto, "s%d_%s" % (i, run))
                r = await make_client(args, proto, "r%d_%s" % (i, run))
                pairs.append((s, r, "r%d_%s" % (i, run)))
            samples = []

            async def one_pair(s, r, rname):
                for j in range(args.per_client):
                    mid = str(uuid.uuid4())
                    t0 = time.perf_counter()
                    await s.send(body("load %d" % j, args.size), to=rname, msg_id=mid)
                    await wait_for_id(r, mid, 30)
                    samples.append((r.recv_times[mid] - t0) * 1000)

            t_start = time.perf_counter()
            await asyncio.gather(*(one_pair(*p) for p in pairs))
            elapsed = time.perf_counter() - t_start
            row = dict(summarize(samples), test="scale", protocol=proto, msg_bytes=args.size,
                       param="%d clients" % (2 * len(pairs)),
                       throughput_msgs_s=round(len(samples) / elapsed, 1))
            rows.append(row)
            print_table([row])
            for s, r, _ in pairs:
                await s.close(); await r.close()
    return rows


async def bench_group(args):
    """Time until EVERY member of a group has received one message."""
    rows = []
    for proto in args.protocols:
        for size in args.sizes:
            run = uuid.uuid4().hex[:4]
            names = ["g%d_%s" % (i, run) for i in range(size)]
            members = [await make_client(args, proto, n) for n in names]
            g = await create_group(args.host, args.port, members[0].token,
                                   "bench " + run, names[1:])
            samples = []
            for i in range(args.n):
                mid = str(uuid.uuid4())
                t0 = time.perf_counter()
                await members[0].send(body("group %d" % i, args.size), group=g["id"], msg_id=mid)
                await asyncio.gather(*(wait_for_id(m, mid) for m in members[1:]))
                samples.append((max(m.recv_times[mid] for m in members[1:]) - t0) * 1000)
            rows.append(dict(summarize(samples), test="group", protocol=proto, msg_bytes=args.size,
                             param="%d members" % size))
            for m in members:
                await m.close()
    return rows


async def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("test", choices=["latency", "scale", "group"])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--protocols", nargs="+", default=["jsonws", "gtp"])
    p.add_argument("--n", type=int, default=100, help="messages per measurement")
    p.add_argument("--clients", type=int, nargs="+", default=[2, 10, 20, 50])
    p.add_argument("--per-client", type=int, default=20)
    p.add_argument("--size", type=int, default=50, help="message size in bytes")
    p.add_argument("--sizes", type=int, nargs="+", default=[2, 4, 8, 16])
    args = p.parse_args()
    rows = await {"latency": bench_latency, "scale": bench_scale,
                  "group": bench_group}[args.test](args)
    print()
    print_table(rows)
    save(rows)


if __name__ == "__main__":
    asyncio.run(main())
