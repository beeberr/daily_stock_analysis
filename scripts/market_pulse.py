#!/usr/bin/env python3
"""Fork-only: daily market pulse (commodities, crypto, FX, indices) as Markdown.

Symbols come from MARKET_PULSE_SYMBOLS ("Label=YAHOO_SYMBOL;...") or the defaults below.
Usage: python scripts/market_pulse.py --out pulse.md
"""
from __future__ import annotations

import argparse
import datetime as dt
import os

import yfinance as yf

DEFAULT = (
    "S&P 500=^GSPC;Nasdaq=^IXIC;TA-125=^TA125.TA;"
    "Gold=GC=F;Silver=SI=F;Copper=HG=F;Oil WTI=CL=F;Oil Brent=BZ=F;"
    "Bitcoin=BTC-USD;USD/ILS=ILS=X;Dollar index=DX-Y.NYB;"
    "Leumi (TASE)=LUMI.TA"
)


def parse(spec: str) -> list[tuple[str, str]]:
    out = []
    for item in spec.split(";"):
        if "=" in item:
            label, sym = item.split("=", 1)
            out.append((label.strip(), sym.strip()))
    return out


def pct(a: float, b: float) -> str:
    if not b:
        return "n/a"
    v = (a / b - 1) * 100
    return f"{'🟢' if v >= 0 else '🔴'}{v:+.2f}%"


def row(label: str, sym: str) -> str:
    try:
        h = yf.Ticker(sym).history(period="3mo", interval="1d", auto_adjust=False)["Close"].dropna()
        if len(h) < 2:
            return f"{label}: no data"
        last = float(h.iloc[-1])
        d1 = pct(last, float(h.iloc[-2]))
        w1 = pct(last, float(h.iloc[-6])) if len(h) > 5 else "n/a"
        m1 = pct(last, float(h.iloc[-22])) if len(h) > 21 else "n/a"
        price = f"{last:,.4f}" if last < 10 else f"{last:,.2f}"
        return f"*{label}*  {price}\n   day {d1} · week {w1} · month {m1}"
    except Exception as exc:  # one bad symbol must not break the report
        return f"{label}: error ({exc.__class__.__name__})"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    items = parse(os.environ.get("MARKET_PULSE_SYMBOLS") or DEFAULT)
    today = dt.datetime.utcnow().strftime("%Y-%m-%d")
    lines = [f"📈 *Market pulse — {today}*", "_Closing prices, data may be delayed_", ""]
    lines += [row(label, sym) for label, sym in items]
    open(args.out, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
