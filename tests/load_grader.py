"""Grader-like load test: N nights at once, out-of-order waves, a 30-request money-out burst per night.

Expected answers come from an independent simulation of the ledger (pipeline steps 2-7) with the
simple rules below. Reports: given-up events (409 STALE_SEQ / unexpected status), wrong
decision / reason / balance, and responses slower than --slow seconds.

usage: python tests/load_grader.py [--base URL] [--nights 5] [--slow 3.0]
"""
import argparse
import asyncio
import random
import time
import uuid
from datetime import datetime, timedelta

import httpx

CUST = {"segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}


def ts(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S+06:00")


def build_night(n, rng):
    sid = f"LOAD-{n}-{uuid.uuid4().hex[:6]}"
    hold_thr = 3700 + 10 * n        # differs per night -> separate compiles
    decl_thr = 20000 + n
    rules = {"version": f"L{n}", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
        {"id": "R-D", "priority": 10, "enabled": True,
         "text": f"If the amount is {decl_thr} Taka or more, decline it as mule activity, and don't check any further rules."},
        {"id": "R-H", "priority": 20, "enabled": True,
         "text": f"If the amount is {hold_thr} Taka or more, hold it for the analysts as an account takeover, and keep checking the rest."},
    ]}
    cap = 4
    acc, cid = f"A-{n}00", f"C-{n}00"
    other, ocid = f"A-{n}01", f"C-{n}01"
    t0 = datetime(2026, 12, 10, 22, 0, 0)
    evs = []
    seq = [0]
    clock = [t0]

    def add(typ, **kw):
        seq[0] += 1
        clock[0] += timedelta(seconds=rng.randint(5, 40))
        e = {"session_id": sid, "seq": seq[0], "type": typ, "ts": ts(clock[0]), "received_at": ts(clock[0])}
        e.update(kw)
        evs.append(e)
        return e

    add("SESSION_START", config={"night_start": ts(t0), "night_end": ts(t0 + timedelta(hours=5)),
                                 "hold_capacity_per_hour": cap, "gap_timeout_ms": 1500,
                                 "accounts": [{"account_id": acc, "customer_id": cid, "balance": 60000},
                                              {"account_id": other, "customer_id": ocid, "balance": 5000}],
                                 "rules": rules})
    cust = dict(CUST, id=cid)
    waves = []  # list of lists of seqs sent together (ooo)
    # warm-up events with two ooo waves
    for _ in range(2):
        block = []
        block.append(add("LOGIN", customer=cust, device_id="D-1", geo="Dhaka", success=rng.random() < 0.5)["seq"])
        block.append(add("SALARY_CREDIT", customer=cust, account_id=acc, amount=rng.randint(1000, 3000), source="ACME")["seq"])
        block.append(add("BILL_PAY", customer=cust, account_id=acc, amount=rng.randint(500, 1500), biller_category="GAS")["seq"])
        block.append(add("SIM_SWAP", customer=cust)["seq"])
        waves.append(block)
    # burst of 30 money-out on one account (transfers, some INTERNAL to `other`)
    burst = []
    for i in range(30):
        internal = i % 7 == 3
        amt = rng.choice([rng.randint(1500, 3600), rng.randint(3700, 4200)])
        if i == 11:
            amt = decl_thr + 500
        e = add("TRANSFER", customer=cust, account_id=acc, amount=amt,
                rail="INTERNAL" if internal else "NPSB", device_id="D-1", geo="Dhaka",
                counterparty={"account_id": other if internal else f"X-{n}{i % 5}", "bank": "B", "name": "P",
                              "first_seen": None}, memo="rent")
        burst.append(e["seq"])
    waves.append(burst)
    # verdicts on two burst events + end
    v1 = add("ANALYST_VERDICT", ref_seq=burst[5], verdict="FRAUD")["seq"]
    v2 = add("ANALYST_VERDICT", ref_seq=burst[6], verdict="LEGIT")["seq"]
    tail = add("TRANSFER", customer=cust, account_id=acc, amount=1000, rail="NPSB", device_id="D-1", geo="Dhaka",
               counterparty={"account_id": "X-z", "bank": "B", "name": "P", "first_seen": "2026-01-01"})["seq"]
    waves.append([v1, v2, tail])
    end = add("SESSION_END")["seq"]
    return sid, evs, waves, end, dict(acc=acc, other=other, cap=cap, hold_thr=hold_thr, decl_thr=decl_thr)


def simulate(evs, p):
    bal = {p["acc"]: 60000, p["other"]: 5000}
    holds, used, frozen = {}, {}, set()
    exp = {}
    for e in evs:
        t = e["type"]
        if t in ("SALARY_CREDIT",):
            bal[e["account_id"]] += e["amount"]
            exp[e["seq"]] = ("APPROVE", ["NONE"], bal[e["account_id"]])
        elif t in ("TRANSFER", "BILL_PAY"):
            a, amt = e["account_id"], e["amount"]
            if a in frozen:
                exp[e["seq"]] = ("DECLINE", ["ACCOUNT_FROZEN"], bal[a]); continue
            if bal[a] < amt:
                exp[e["seq"]] = ("DECLINE", ["INSUFFICIENT_FUNDS"], bal[a]); continue
            if amt >= p["decl_thr"]:
                d, r = "DECLINE", ["MULE_ACTIVITY"]
            elif amt >= p["hold_thr"]:
                d, r = "HOLD", ["ACCOUNT_TAKEOVER"]
            else:
                d, r = "APPROVE", ["NONE"]
            if d == "HOLD":
                h = e["ts"][:13]
                if used.get(h, 0) >= p["cap"]:
                    d, r = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                else:
                    used[h] = used.get(h, 0) + 1
            internal = e.get("rail") == "INTERNAL"
            if d == "APPROVE":
                bal[a] -= amt
                if internal:
                    bal[e["counterparty"]["account_id"]] += amt
            elif d == "HOLD":
                bal[a] -= amt
                holds[e["seq"]] = (a, amt, e["counterparty"]["account_id"] if internal else None)
            exp[e["seq"]] = (d, r, bal[a])
        elif t == "ANALYST_VERDICT":
            h = holds.pop(e["ref_seq"], None)
            if h:
                a, amt, to = h
                if e["verdict"] == "FRAUD":
                    bal[a] += amt
                elif to:
                    bal[to] += amt
            exp[e["seq"]] = ("ACK", ["NONE"], None)
        else:
            exp[e["seq"]] = ("ACK", ["NONE"], None)
    return exp, bal


async def run_night(client, n, rng, slow, report, delay=0.0):
    if delay:
        await asyncio.sleep(delay)
    sid, evs, waves, end, p = build_night(n, rng)
    by_seq = {e["seq"]: e for e in evs}
    exp, final = simulate(evs, p)
    got = {}

    async def send(seq, delay=0.0):
        if delay:
            await asyncio.sleep(delay)
        t = time.monotonic()
        try:
            r = await client.post("/decide", json=by_seq[seq])
            st, body = r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text)
        except Exception as ex:  # noqa: BLE001
            st, body = -1, repr(ex)
        dt = time.monotonic() - t
        got[seq] = (st, body, dt)
        if dt > slow:
            report.append(f"[{sid}] SLOW seq {seq} {by_seq[seq]['type']}: {dt:.2f}s")

    in_wave = {s for w in waves for s in w}
    seqs = sorted(by_seq)
    i = 0
    while i < len(seqs):
        s = seqs[i]
        w = next((w for w in waves if w[0] == s), None)
        if w:
            order = w[:]
            rng.shuffle(order)
            await asyncio.gather(*(send(x, k * rng.uniform(0, 0.1) / max(1, len(order)) * 3) for k, x in enumerate(order)))
            i += len(w)
        else:
            assert s not in in_wave
            await send(s)
            i += 1
    bad = 0
    for s in seqs:
        st, body, dt = got[s]
        d, r, b = exp[s]
        if st != 200 or not isinstance(body, dict):
            bad += 1
            report.append(f"[{sid}] seq {s} {by_seq[s]['type']}: HTTP {st} {body}  <-- given up / error")
            continue
        mism = []
        if body.get("decision") != d:
            mism.append(f"decision {body.get('decision')} != {d}")
        if body.get("reason_codes") != r:
            mism.append(f"reasons {body.get('reason_codes')} != {r}")
        if b is not None and body.get("balance_after") != b:
            mism.append(f"balance_after {body.get('balance_after')} != {b}")
        if mism:
            bad += 1
            report.append(f"[{sid}] seq {s} {by_seq[s]['type']} amt={by_seq[s].get('amount')}: " + "; ".join(mism))
    lat = sorted(v[2] for v in got.values())
    return sid, len(seqs), bad, lat[-1], final


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="https://ruet-hackathon-i7c1.onrender.com")
    ap.add_argument("--nights", type=int, default=5)
    ap.add_argument("--slow", type=float, default=3.0)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--stagger", type=float, default=0.0, help="start night n after (n-1)*stagger s")
    ap.add_argument("--warm", type=int, default=0, help="pre-open this many keep-alive connections")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    report = []
    async with httpx.AsyncClient(base_url=a.base, timeout=20,
                                 limits=httpx.Limits(max_connections=200)) as c:
        r = await c.get("/health")
        print("health", r.status_code, r.text)
        if a.warm:
            # open connections up front (in small batches), like a keep-alive grader client
            opened = 0
            while opened < a.warm:
                k = min(20, a.warm - opened)
                await asyncio.gather(*(c.get("/health") for _ in range(k)), return_exceptions=True)
                opened += k
            r2 = await asyncio.gather(*(c.get("/health") for _ in range(a.warm)), return_exceptions=True)
            print("warmed", sum(1 for x in r2 if not isinstance(x, Exception)), "connections")
        t = time.monotonic()
        res = await asyncio.gather(*(run_night(c, n, random.Random(rng.random()), a.slow, report,
                                               (n - 1) * a.stagger)
                                     for n in range(1, a.nights + 1)))
        wall = time.monotonic() - t
    tot = sum(x[1] for x in res)
    bad = sum(x[2] for x in res)
    for sid, n, b, mx, fin in res:
        print(f"{sid}: {n} events, {b} wrong, max latency {mx:.2f}s, final balances {fin}")
    print("\n".join(report) if report else "no problems")
    print(f"TOTAL {tot - bad}/{tot} correct, wall {wall:.1f}s, slow(>{a.slow}s): {sum('SLOW' in x for x in report)}")


if __name__ == "__main__":
    asyncio.run(main())
