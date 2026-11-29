"""Compute the reference answers independently of the Codex sessions."""

import csv
import itertools
import json
from collections import Counter
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def ledger():
    with (FIXTURES / "ledger.csv").open() as stream:
        rows = sorted(
            csv.DictReader(stream),
            key=lambda row: (-int(row["revision"]), row["source"]),
        )
    winners = {}
    for row in rows:
        if int(row["arrived"]) <= 8:
            winners.setdefault(row["id"], row)
    totals = Counter()
    count = 0
    for row in winners.values():
        if row["status"] == "posted" and 4 <= int(row["day"]) < 10:
            totals[row["account"]] += int(row["cents"])
            count += 1
    return {"totals": dict(totals), "count": count}


def schedule():
    instance = json.loads((FIXTURES / "jobs.json").read_text())
    jobs = instance["jobs"]
    best = None
    for starts in itertools.product(*[[0, *job["starts"]] for job in jobs]):
        plan = {
            job["id"]: (start, start + job["duration"])
            for job, start in zip(jobs, starts, strict=True)
            if start
        }
        slots = ["-"] * instance["slots"]
        value = 0
        for job in jobs:
            if job["id"] not in plan:
                continue
            start, end = plan[job["id"]]
            if any(dep not in plan or plan[dep][1] > start for dep in job["needs"]):
                break
            times = range(start, end)
            if any(
                t > len(slots) or t in instance["maintenance"] or slots[t - 1] != "-"
                for t in times
            ):
                break
            for t in times:
                slots[t - 1] = job["id"]
            value += job["value"]
        else:
            candidate = (-value, len(slots) - slots.count("-"), slots)
            if best is None or candidate < best:
                best = candidate
    negative_value, occupied, slots = best
    return {"value": -negative_value, "occupied": occupied, "slots": slots}


if __name__ == "__main__":
    print(json.dumps({"ledger": ledger(), "schedule": schedule()}, indent=2))
