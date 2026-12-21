#!/usr/bin/env python3
"""One-off / catch-up: fill data/monitor/bars with Massive daily bars (21/12/26).

5 calls/minute -> ~2 years (~500 sessions) takes ~105 minutes, so each run asks at
most MAX_CALLS days (newest first) and the workflow commits after every run.
Run .github/workflows/massive-backfill.yml until it logs "nothing left".
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import massive_data as M  # noqa: E402

OUT_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data", "monitor")
MAX_CALLS = int(os.environ.get("MAX_CALLS", "170"))


def main():
    if not M.key():
        raise SystemExit("MASSIVE_API_KEY: missing")
    print("MASSIVE_API_KEY: present", flush=True)
    n = M.update_cache(OUT_DIR, log=lambda m: print(m, flush=True), max_calls=MAX_CALLS)
    if sum(n.values()) == 0 or n.get("refused"):
        print("Backfill: nothing left to fetch", flush=True)


if __name__ == "__main__":
    main()
