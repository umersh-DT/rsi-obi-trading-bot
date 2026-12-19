"""Plain-English summary report of your live Order Book Imbalance paper test (reports/live_obi_signals.csv)."""

from __future__ import annotations

import csv
from pathlib import Path

from bot.obi_logger import OBI_LOG_PATH


def summarize(path: Path = OBI_LOG_PATH) -> None:
    if not path.exists():
        print(f"No log file yet at {path}.")
        print("Run 'paper_obi_tracker.py' in Paper Mode first to start collecting live OBI signals.")
        return

    closed: list[dict[str, str]] = []
    opened_count = 0
    skipped_count = 0

    with path.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            ev = row.get("event", "")
            if ev == "CLOSED":
                closed.append(row)
            elif ev == "OPENED":
                opened_count += 1
            elif ev == "SKIPPED_BY_OBI":
                skipped_count += 1

    print(f"\n=== Live Order Book Imbalance Report ({path.name}) ===")
    print(f"Signals: {opened_count} opened | {len(closed)} closed | {skipped_count} skipped by OBI")

    if not closed:
        print("No closed trades yet. Once a paper trade closes at RSI <= 60, re-run this report.")
        return

    buckets: dict[str, list[dict[str, str]]] = {
        "Sellers Dominating (OBI <= -0.10)": [],
        "Balanced (-0.10 < OBI < +0.10)": [],
        "Buyers Dominating (OBI >= +0.10)": [],
        "No OBI Recorded": [],
    }

    for r in closed:
        raw_obi = r.get("entry_obi", "").strip()
        if not raw_obi:
            buckets["No OBI Recorded"].append(r)
            continue
        obi = float(raw_obi)
        if obi <= -0.10:
            buckets["Sellers Dominating (OBI <= -0.10)"].append(r)
        elif obi >= 0.10:
            buckets["Buyers Dominating (OBI >= +0.10)"].append(r)
        else:
            buckets["Balanced (-0.10 < OBI < +0.10)"].append(r)

    print(f"\n{'Order Book State at Entry':36s} | {'Trades':6s} | {'WinRate':7s} | {'Total PnL':10s} | {'Avg PnL %':9s}")
    print("-" * 80)
    for label, rows in buckets.items():
        if not rows:
            continue
        pnls = [float(r["pnl_usdt"]) for r in rows if r.get("pnl_usdt")]
        pcts = [float(r["pnl_pct"]) for r in rows if r.get("pnl_pct")]
        wins = sum(1 for p in pnls if p > 0)
        wr = (wins / len(pnls) * 100.0) if pnls else 0.0
        tot = sum(pnls)
        avg_pct = (sum(pcts) / len(pcts)) if pcts else 0.0
        print(f"{label:36s} | {len(pnls):6d} | {wr:6.1f}% | {tot:+9.2f} | {avg_pct:+8.2f}%")


if __name__ == "__main__":
    summarize()
