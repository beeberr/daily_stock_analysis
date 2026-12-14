#!/usr/bin/env python3
"""Fork-only: pick the day's top 3 ideas from the AlphaSift discovery screens and track how past picks did.

Usage:
    python scripts/top_picks.py --raw-dir raw/ --tracking tracking/top3_picks.csv --out top3.md

How the 3 picks are chosen (rule-based, no LLM):
  * candidates come from the raw `alphasift screen --explain` files of the evening discovery scan
  * high-risk rows are skipped; a stock found by more than one screen gets a bonus
  * one company only once (e.g. PBR / PBR-A), at most 2 picks from the same screen
Each pick is saved with that day's closing price (and the S&P 500 ETF, SPY, as a benchmark),
so every following report shows how all earlier picks performed.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from format_discovery import STRATEGIES, parse  # noqa: E402

FIELDS = ["date", "ticker", "name", "screen", "score", "entry_price", "spy_entry"]
RISK_PENALTY = {"low": 0, "medium": 3}
MULTI_SCREEN_BONUS = 5
PICKS = 3
MAX_PER_SCREEN = 2
BENCHMARK = "SPY"


def choose(raw_dir: pathlib.Path, n: int = PICKS) -> list[dict]:
    by_code: dict[str, dict] = {}
    for f in sorted(raw_dir.glob("*.txt")):
        rows, _ = parse(f.read_text(encoding="utf-8", errors="replace"))
        for r in rows:
            if r["risk"] not in RISK_PENALTY:
                continue
            adj = r["score"] - RISK_PENALTY[r["risk"]]
            cur = by_code.get(r["code"])
            if cur is None:
                by_code[r["code"]] = {**r, "screens": [f.stem], "adj": adj}
            else:
                cur["screens"].append(f.stem)
                cur["adj"] = max(cur["adj"], adj)
    for c in by_code.values():
        if len(c["screens"]) > 1:
            c["adj"] += MULTI_SCREEN_BONUS
    ranked = sorted(by_code.values(), key=lambda c: (-c["adj"], -c["score"], c["code"]))
    picks, names, per_screen = [], set(), {}
    for c in ranked:
        company = c["name"].lower()
        screen = c["screens"][0]
        if company in names or per_screen.get(screen, 0) >= MAX_PER_SCREEN:
            continue
        picks.append(c)
        names.add(company)
        per_screen[screen] = per_screen.get(screen, 0) + 1
        if len(picks) == n:
            break
    return picks


def last_closes(tickers: list[str]) -> dict[str, float]:
    import yfinance as yf

    tickers = sorted(set(tickers))
    data = yf.download(tickers, period="7d", interval="1d", auto_adjust=False, progress=False, group_by="ticker")
    out = {}
    for t in tickers:
        try:
            s = (data[t] if len(tickers) > 1 else data)["Close"].dropna()
            if len(s):
                out[t] = float(s.iloc[-1])
        except Exception:  # noqa: BLE001 - one bad ticker must not stop the report
            pass
    return out


def load(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def save(path: pathlib.Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def pct(now: float, then: float) -> float:
    return (now / then - 1) * 100


def report(today: str, picks: list[dict], history: list[dict], prices: dict[str, float]) -> str:
    out = [f"🏆 *Top 3 of the day — {dt.date.fromisoformat(today):%d.%m.%Y}*",
           "_Chosen by fixed rules from today's screens (highest score, lower risk, diversified). "
           "A learning tool, not investment advice._", ""]
    if not picks:
        out.append("No candidates passed today's screens.")
    for i, p in enumerate(picks, 1):
        screens = " + ".join(STRATEGIES.get(s, (s,))[0] for s in p["screens"])
        price = prices.get(p["code"])
        tags = f" · {', '.join(p['tags'])}" if p["tags"] else ""
        out.append(f"{i}. *{p['code']}* — {p['name']}" + (f" · ${price:,.2f}" if price else ""))
        out.append(f"    score {p['score']:.0f} · {p['risk']} risk · {screens}{tags}")

    spy_now = prices.get(BENCHMARK)
    past = [h for h in history if h["date"] < today]
    if not past:
        out += ["", "📒 *Tracking*", "Tracking starts today — tomorrow you'll see how these picks did."]
        return "\n".join(out) + "\n"

    perf = []
    for h in past:
        now = prices.get(h["ticker"])
        if not now or not h["entry_price"]:
            continue
        r = pct(now, float(h["entry_price"]))
        b = pct(spy_now, float(h["spy_entry"])) if spy_now and h.get("spy_entry") else None
        perf.append({**h, "ret": r, "bench": b})

    out += ["", "📒 *Tracking — earlier picks (bought at that day's close)*"]
    for d in sorted({p["date"] for p in perf}, reverse=True)[:10]:
        day = [p for p in perf if p["date"] == d]
        cells = " · ".join(f"{p['ticker']} {p['ret']:+.1f}%" for p in day)
        out.append(f"{dt.date.fromisoformat(d):%d.%m}: {cells}")
    if perf:
        avg = sum(p["ret"] for p in perf) / len(perf)
        with_b = [p for p in perf if p["bench"] is not None]
        line = f"\n*All picks so far:* {len(perf)} · average {avg:+.1f}% · up {sum(p['ret'] > 0 for p in perf)}/{len(perf)}"
        if with_b:
            avg_b = sum(p["bench"] for p in with_b) / len(with_b)
            beat = sum(p["ret"] > p["bench"] for p in with_b)
            line += f"\n*vs S&P 500 (SPY):* {avg_b:+.1f}% over the same days · beat it {beat}/{len(with_b)}"
        best = max(perf, key=lambda p: p["ret"])
        worst = min(perf, key=lambda p: p["ret"])
        line += f"\nBest {best['ticker']} {best['ret']:+.1f}% · worst {worst['ticker']} {worst['ret']:+.1f}%"
        out.append(line)
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dir", required=True)
    ap.add_argument("--tracking", default="tracking/top3_picks.csv")
    ap.add_argument("--out", required=True)
    ap.add_argument("--date", help="trading day (YYYY-MM-DD), defaults to today in UTC")
    args = ap.parse_args()

    today = args.date or dt.datetime.now(dt.timezone.utc).date().isoformat()
    track = pathlib.Path(args.tracking)
    history = [h for h in load(track) if h["date"] != today]  # re-runs replace the day's picks
    picks = choose(pathlib.Path(args.raw_dir))

    prices = last_closes([p["code"] for p in picks] + [h["ticker"] for h in history] + [BENCHMARK])
    spy = prices.get(BENCHMARK)
    for p in picks:
        if p["code"] in prices:
            history.append({"date": today, "ticker": p["code"], "name": p["name"], "screen": "+".join(p["screens"]),
                            "score": f"{p['score']:.0f}", "entry_price": f"{prices[p['code']]:.4f}",
                            "spy_entry": f"{spy:.4f}" if spy else ""})
    save(track, sorted(history, key=lambda h: (h["date"], h["ticker"])))

    text = report(today, picks, history, prices)
    pathlib.Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
