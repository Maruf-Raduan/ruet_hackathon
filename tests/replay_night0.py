"""Replay docs/Night_Watch_Night_0.json against a running Night Watch service.

usage: python tests/replay_night0.py [--base URL] [--session-suffix X] [--file PATH]

Every event's session_id gets a unique suffix so reruns do not collide.
Deliveries are sent in file order; consecutive deliveries with wave "ooo" and the
same "block" are sent concurrently in the order given by waves[block].order
(seq numbers), ~50 ms apart. Compares HTTP status and every body field except
"explanation" (facts as dicts; key order ignored).
"""
import argparse
import asyncio
import copy
import json
import os
import sys
import time
import uuid

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FILE = os.path.join(HERE, "..", "docs", "Night_Watch_Night_0.json")


def diff_body(exp, act):
    """Return list of human-readable differences (ignoring 'explanation')."""
    out = []
    if not isinstance(act, dict):
        return [f"body is not an object: {act!r}"]
    keys = set(exp) | set(act)
    keys.discard("explanation")
    for k in sorted(keys):
        if k == "facts":
            ef, af = exp.get("facts"), act.get("facts")
            if ef is None and af is None:
                continue
            if not isinstance(ef, dict) or not isinstance(af, dict):
                if ef != af:
                    out.append(f"facts: expected {ef!r} actual {af!r}")
                continue
            for fk in sorted(set(ef) | set(af)):
                if fk not in af:
                    out.append(f"facts.{fk}: expected {ef[fk]!r} actual <absent>")
                elif fk not in ef:
                    out.append(f"facts.{fk}: expected <absent> actual {af[fk]!r}")
                elif ef[fk] != af[fk] or type(ef[fk]) != type(af[fk]):
                    out.append(f"facts.{fk}: expected {ef[fk]!r} actual {af[fk]!r}")
            continue
        if k not in act:
            out.append(f"{k}: expected {exp[k]!r} actual <absent>")
        elif k not in exp:
            if act[k] is not None:
                out.append(f"{k}: expected <absent> actual {act[k]!r}")
        elif exp[k] != act[k] or type(exp[k]) != type(act[k]):
            out.append(f"{k}: expected {exp[k]!r} actual {act[k]!r}")
    return out


async def send(client, base, event):
    t0 = time.perf_counter()
    try:
        r = await client.post(base + "/decide", json=event)
        try:
            body = r.json()
        except Exception:
            body = {"_raw": r.text}
        return r.status_code, body, time.perf_counter() - t0
    except Exception as e:  # noqa
        return -1, {"_exc": repr(e)}, time.perf_counter() - t0


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--session-suffix", default=None)
    ap.add_argument("--file", default=DEFAULT_FILE)
    a = ap.parse_args()
    base = a.base.rstrip("/")
    suffix = a.session_suffix or uuid.uuid4().hex[:8]

    night = json.load(open(a.file, encoding="utf-8"))
    deliveries = copy.deepcopy(night["deliveries"])
    for d in deliveries:
        d["event"]["session_id"] = f'{d["event"]["session_id"]}-{suffix}'

    # group into steps
    steps = []
    i = 0
    while i < len(deliveries):
        d = deliveries[i]
        if d.get("wave") == "ooo":
            blk = d.get("block")
            grp = [d]
            j = i + 1
            while j < len(deliveries) and deliveries[j].get("wave") == "ooo" and deliveries[j].get("block") == blk:
                grp.append(deliveries[j])
                j += 1
            order = None
            waves = night.get("waves") or []
            if isinstance(blk, int) and 0 <= blk < len(waves):
                order = waves[blk].get("order")
            if order:
                byseq = {g["event"]["seq"]: g for g in grp}
                grp = [byseq[s] for s in order if s in byseq] + [g for g in grp if g["event"]["seq"] not in order]
            steps.append(grp)
            i = j
        else:
            steps.append([d])
            i += 1

    total = len(deliveries)
    passed = 0
    maxlat = 0.0
    async with httpx.AsyncClient(timeout=15) as client:
        for grp in steps:
            if len(grp) == 1:
                results = [(grp[0], await send(client, base, grp[0]["event"]))]
            else:
                async def one(d, delay):
                    await asyncio.sleep(delay)
                    return d, await send(client, base, d["event"])
                results = await asyncio.gather(*[asyncio.create_task(one(d, 0.05 * k)) for k, d in enumerate(grp)])
            for d, (status, body, lat) in results:
                maxlat = max(maxlat, lat)
                ev = d["event"]
                problems = []
                if status != d["status"]:
                    problems.append(f"status: expected {d['status']} actual {status}")
                problems += diff_body(d["body"], body)
                if lat > 8:
                    problems.append(f"latency {lat:.2f}s > 8s")
                tag = f"seq {ev['seq']:>3} {ev['type']:<14}"
                if problems:
                    print(f"FAIL {tag} ({lat*1000:.0f} ms)")
                    for p in problems:
                        print("     - " + p)
                    print("     request : " + json.dumps(ev)[:400])
                    print("     response: " + json.dumps(body)[:600])
                else:
                    passed += 1
                    print(f"ok   {tag} ({lat*1000:.0f} ms)")
    print(f"max latency {maxlat*1000:.0f} ms")
    print(f"PASS {passed}/{total}")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    asyncio.run(main())
