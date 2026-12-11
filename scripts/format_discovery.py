#!/usr/bin/env python3
"""Fork-only: turn raw `alphasift screen --explain` output into a short, readable Telegram message.

Usage: python scripts/format_discovery.py --raw-dir raw/ --out discovery.md [--watchlist watchlist.txt]
Each file in --raw-dir is named <strategy>.txt and holds that strategy's --explain output.
"""
from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import re

ROW = re.compile(
    r"^\s*(\d+)\s+([A-Z0-9.\-]+)\s+(.+?)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+(\w+)\s+(\S+)\s+(-?\d+(?:\.\d+)?)\s*(.*)$"
)
SNAPSHOT = re.compile(r"snapshot=(\d+)\s+after_?filter=(\d+)")

STRATEGIES = {
    "us_momentum_quality": ("🚀 Momentum & quality", "Strong price trend + solid business"),
    "global_value": ("💎 Value", "Cheap relative to earnings and assets"),
}
REASONS = {
    "value_quality": "value + quality",
    "controlled_reversal": "steady rebound",
}


def short_name(name: str) -> str:
    name = name.split(" - ")[0]
    name = re.sub(r",?\s+(Inc\.?|Corporation|Corp\.?|Company|Co\.,?|Ltd\.?|S\.A\.|plc|N\.V\.)\b.*$", "", name)
    return name.strip(" ,-")[:32]


def parse(text: str) -> tuple[list[dict], str]:
    rows, universe = [], ""
    for line in text.splitlines():
        m = SNAPSHOT.search(line)
        if m:
            universe = f"{int(m.group(1)):,} scanned → {int(m.group(2)):,} passed filters"
        m = ROW.match(line)
        if m and m.group(6).lower() in {"low", "medium", "high"}:
            reason = m.group(9)
            tags = [REASONS.get(t.strip(), "") for t in re.split(r"[,、]", reason.split(":")[-1])]
            rows.append({
                "rank": int(m.group(1)), "code": m.group(2), "name": short_name(m.group(3)),
                "score": float(m.group(4)), "risk": m.group(6).lower(),
                "tags": [t for t in tags if t],
            })
    return rows, universe


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--watchlist", default="watchlist.txt")
    ap.add_argument("--top", type=int, default=10)
    args = ap.parse_args()

    watch = set()
    wl = pathlib.Path(args.watchlist)
    if wl.exists():
        watch = {l.strip().upper() for l in wl.read_text().splitlines() if l.strip() and not l.startswith("#")}

    out = [f"🔎 *US discovery scan — {dt.datetime.now(dt.timezone.utc):%d.%m.%Y}*",
           "_New ideas from rule-based screens. Not investment advice._"]
    order = list(STRATEGIES)
    files = sorted(pathlib.Path(args.raw_dir).glob("*.txt"), key=lambda f: (order.index(f.stem) if f.stem in order else 99, f.stem))
    for f in files:
        key = f.stem
        title, desc = STRATEGIES.get(key, (key.replace("_", " ").title(), ""))
        rows, universe = parse(f.read_text(encoding="utf-8", errors="replace"))
        out += ["", f"*{title}*", f"_{desc}_" if desc else ""]
        if universe:
            out.append(f"_{universe}_")
        if not rows:
            out.append("No results today.")
            continue
        for r in rows[: args.top]:
            star = " ⭐" if r["code"] in watch else ""
            tags = f" · {', '.join(r['tags'])}" if r["tags"] else ""
            out.append(f"{r['rank']}. *{r['code']}* — {r['name']}{star}\n    score {r['score']:.0f}{tags}")
    out += ["", "⭐ = already on your watchlist"] if any("⭐" in l for l in out) else []
    text = "\n".join(l for l in out if l is not None)
    pathlib.Path(args.out).write_text(re.sub(r"\n{3,}", "\n\n", text) + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
