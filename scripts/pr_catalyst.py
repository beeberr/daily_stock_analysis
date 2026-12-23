#!/usr/bin/env python3
"""Fork-only: watch public press-release wires for small-cap catalysts and write an hourly digest.

Polls free RSS feeds for a while, keeps releases that name a US-listed ticker and match a
catalyst pattern (FDA, M&A, buyback, contract, partnership), drops dilutive news and SPACs, scores
them by catalyst type and company size, then measures how the stock moved since release.

With --instant, every catalyst that passes the score is sent to Telegram (in Hebrew) the
moment it is found, and polling goes on; the digest at the end still records how each moved.

Usage:
    python scripts/pr_catalyst.py --out catalysts.md [--json catalysts.json] [--duration-min 50]
                                  [--interval-sec 120] [--instant]

Instant alerts need TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (and GEMINI_API_KEY to translate
the headline; without it the headline stays in English).

Env (all optional):
    PR_CATALYST_FEEDS       ";"-separated RSS/Atom URLs (defaults below)
    PR_CATALYST_MAX_MCAP    max market cap in USD (default 500000000)
    PR_CATALYST_MIN_SCORE   min score to report (default 50)
    PR_CATALYST_STATE       seen-items JSON path (default state/pr_catalyst_seen.json)
"""
from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

import requests

ET_TZ = ZoneInfo("America/New_York")
IL_TZ = ZoneInfo("Asia/Jerusalem")
KIND_HE = {"FDA": "FDA", "M&A": "מיזוג / רכישה", "buyback": "רכישה עצמית של מניות",
           "contract": "חוזה", "partnership": "שותפות"}
UA = {"User-Agent": "Mozilla/5.0 (pr-catalyst digest; github.com/beeberr/daily_stock_analysis)"}

DEFAULT_FEEDS = (
    "https://sitemaps.globenewswire.com/news/en/latest.xml;"
    "https://www.prnewswire.com/rss/news-releases-list.rss;"
    "https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeEFpRWQ=="
)

TICKER_RE = re.compile(
    r"(?i:\b(?:nasdaq(?:\s*(?:cm|gm|gs))?|nyse(?:\s*(?:american|mkt|arca))?|otcq[bx]|cboe))"
    r"\s*:\s*\$?([A-Z]{1,5}(?:\.[A-Z])?)\b"
)
AMOUNT_RE = re.compile(r"\$\s?(\d+(?:\.\d+)?)\s*(million|billion|mm|m|b)\b", re.I)

# (type, base score, pattern) — first match wins, order matters
CATALYSTS = [
    ("FDA", 35, re.compile(r"\bFDA\b.*\b(approv|clear|breakthrough|fast track|orphan|designation|grant)"
                           r"|\b(approv|clear|breakthrough|fast track|orphan|designation|grant)\w*\b.*\bFDA\b", re.I)),
    ("M&A", 30, re.compile(r"\b(acquir|acquisition|merger|merge with|to be acquired|letter of intent|"
                           r"\bLOI\b|definitive agreement|tender offer|take[- ]private)", re.I)),
    ("buyback", 25, re.compile(r"\b(repurchase|buyback|buy-back)\b", re.I)),
    ("contract", 20, re.compile(r"\b(awarded|award of|contract|purchase order|supply agreement)\b", re.I)),
    ("partnership", 15, re.compile(r"\b(partnership|collaboration|license agreement|licensing agreement|"
                                   r"strategic alliance)\b", re.I)),
]
# Dilutive or negative news is skipped even if a catalyst word appears
EXCLUDE_RE = re.compile(
    r"\b(public offering|private placement|registered direct|at-the-market|reverse (stock )?split|"
    r"warrant (exercise|inducement)|pricing of|proposed offering|delist|bankruptcy|class action|"
    r"investor alert|shareholder alert|investigation)\b", re.I)
SOFT_RE = re.compile(r"\b(non-binding|nonbinding|letter of intent|LOI|memorandum of understanding|MOU)\b", re.I)
# Blank-check companies (SPACs): they trade near their ~$10 trust value, so deal news barely moves them
SPAC_NAME_RE = re.compile(r"\b(acquisition|merger|blank check)\s+(corp|corporation|company|co|inc|ltd|limited)\b"
                          r"|\bSPAC\b", re.I)

_spac_cache: dict[str, bool] = {}


def is_spac(ticker: str) -> bool:
    """True when the listed company's own name marks it as a SPAC (e.g. "McKinley Acquisition Corp")."""
    if ticker not in _spac_cache:
        name = ""
        try:
            import yfinance as yf

            info = yf.Ticker(ticker).info or {}
            name = f"{info.get('longName') or ''} {info.get('shortName') or ''}"
        except Exception as exc:  # unknown name: keep the catalyst rather than drop it silently
            print(f"::warning::name lookup failed {ticker}: {exc.__class__.__name__}")
        _spac_cache[ticker] = bool(SPAC_NAME_RE.search(name))
        if _spac_cache[ticker]:
            print(f"Skipped SPAC: {ticker} ({name.strip()[:60]})")
    return _spac_cache[ticker]


@dataclass
class Release:
    uid: str
    title: str
    link: str
    published: dt.datetime
    tickers: list[str]
    kind: str
    base: int
    soft: bool
    amount_usd: float | None
    extra: dict = field(default_factory=dict)


def _text(el: ET.Element | None) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def _strip_ns(root: ET.Element) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]


def _parse_date(s: str) -> dt.datetime | None:
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def parse_feed(xml: bytes) -> list[dict]:
    root = ET.fromstring(xml)
    _strip_ns(root)
    out = []
    for it in list(root.iter("item")) + list(root.iter("entry")):
        link = _text(it.find("link")) or (it.find("link").get("href", "") if it.find("link") is not None else "")
        cats = " ".join(_text(c) or c.get("term", "") for c in it.findall("category"))
        out.append({
            "uid": _text(it.find("guid")) or _text(it.find("id")) or link,
            "title": re.sub(r"\s+", " ", _text(it.find("title"))),
            "body": re.sub(r"<[^>]+>", " ", _text(it.find("description")) or _text(it.find("summary"))) + " " + cats,
            "link": link,
            "published": _parse_date(_text(it.find("pubDate")) or _text(it.find("published"))
                                     or _text(it.find("updated"))),
        })
    # Google News sitemaps (e.g. GlobeNewswire) carry title and tickers per <url>
    for u in root.iter("url"):
        news = u.find("news")
        link = _text(u.find("loc"))
        if news is None:  # plain sitemap: title from the URL slug, publish time = first seen
            slug = link.rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            out.append({"uid": link, "title": slug.replace("-", " "), "body": "", "link": link,
                        "published": None})
            continue
        out.append({
            "uid": link,
            "title": re.sub(r"\s+", " ", _text(news.find("title"))),
            "body": f"{_text(news.find('stock_tickers'))} {_text(news.find('keywords'))}",
            "link": link,
            "published": _parse_date(_text(news.find("publication_date"))),
        })
    return out


def _amount(text: str) -> float | None:
    m = AMOUNT_RE.search(text)
    if not m:
        return None
    mult = 1e9 if m.group(2).lower() in ("billion", "b") else 1e6
    return float(m.group(1)) * mult


def classify(item: dict) -> Release | None:
    text = f"{item['title']} {item['body']}"
    if EXCLUDE_RE.search(item["title"]):
        return None
    tickers = list(dict.fromkeys(TICKER_RE.findall(text)))[:3]  # may be empty: filled from the page
    for kind, base, pat in CATALYSTS:
        if pat.search(item["title"]) or (kind != "contract" and pat.search(text)):
            return Release(item["uid"], item["title"], item["link"], item["published"], tickers,
                           kind, base, bool(SOFT_RE.search(text)), _amount(item["title"]) or _amount(text))
    return None


def fetch_all(feeds: list[str], verbose: bool = False) -> list[dict]:
    items = []
    for url in feeds:
        try:
            r = requests.get(url, headers=UA, timeout=20)
            r.raise_for_status()
            got = parse_feed(r.content)
            items.extend(got)
            if verbose:
                tagged = sum(1 for g in got if TICKER_RE.search(f"{g['title']} {g['body']}"))
                print(f"feed ok {url[:50]}: {len(got)} items, {tagged} with ticker"
                      + ("" if got else f" (starts: {r.text[:80]!r})"))
        except Exception as exc:  # one broken feed must not stop the others
            print(f"::warning::feed failed {url[:60]}: {exc.__class__.__name__}")
    return items


def enrich_from_page(rel: Release) -> None:
    """Releases whose feed entry has no ticker: read the release page itself."""
    try:
        r = requests.get(rel.link, headers=UA, timeout=20)
        r.raise_for_status()
        text = re.sub(r"<[^>]+>", " ", r.text[:300000])
        text = re.sub(r"\s+", " ", text)
        rel.tickers = list(dict.fromkeys(TICKER_RE.findall(text)))[:2]
        rel.soft = rel.soft or bool(SOFT_RE.search(text[:20000]))
        rel.amount_usd = rel.amount_usd or _amount(text[:20000])
    except Exception as exc:
        print(f"::warning::page failed {rel.link[:60]}: {exc.__class__.__name__}")


def score(rel: Release, mcap: float | None) -> int:
    s = rel.base
    if mcap:
        s += 30 if mcap < 25e6 else 20 if mcap < 100e6 else 10 if mcap < 300e6 else 0
        if rel.amount_usd:
            ratio = rel.amount_usd / mcap
            s += 25 if ratio >= 0.2 else 15 if ratio >= 0.05 else 0
    if rel.soft:
        s -= 10
    return max(0, min(100, s))


def market_data(ticker: str, since: dt.datetime) -> dict:
    """Market cap plus price at release, high after release and last price (1-minute bars)."""
    import yfinance as yf

    t = yf.Ticker(ticker)
    out: dict = {}
    try:
        out["mcap"] = float(t.fast_info["market_cap"] or 0) or None
    except Exception:
        out["mcap"] = None
    try:
        h = t.history(period="2d", interval="1m", prepost=True)
        h = h[h.index >= since.astimezone(h.index.tz) - dt.timedelta(minutes=1)]
        if len(h):
            out["at_release"] = float(h["Open"].iloc[0])
            hi_idx = h["High"].idxmax()
            out["high"] = float(h["High"].max())
            out["high_at"] = hi_idx.astimezone(ET_TZ).strftime("%H:%M")
            out["last"] = float(h["Close"].iloc[-1])
    except Exception as exc:
        print(f"::warning::price data failed {ticker}: {exc.__class__.__name__}")
    return out


def _money(v: float) -> str:
    return f"${v / 1e9:.1f}B" if v >= 1e9 else f"${v / 1e6:.1f}M"


def _px(v: float) -> str:
    return f"${v:.4f}" if v < 1 else f"${v:.2f}"


def render(rows: list[tuple[Release, str, int, dict]], window: str) -> str:
    lines = [f"⚡ *Press-release catalysts — {window} ET*",
             "_Small caps with news; score = catalyst type + company size, not a prediction_", ""]
    for rel, tk, sc, md in rows:
        soft = " · non-binding" if rel.soft else ""
        mcap = f" · mcap {_money(md['mcap'])}" if md.get("mcap") else ""
        lines.append(f"*${tk}* {rel.kind}{soft} · score {sc}/100{mcap}")
        lines.append(rel.title)
        pub = rel.published.astimezone(ET_TZ).strftime("%H:%M")
        if md.get("at_release") and md.get("high"):
            up = (md["high"] / md["at_release"] - 1) * 100
            now = (md["last"] / md["at_release"] - 1) * 100
            lines.append(f"{pub} {_px(md['at_release'])} → high {_px(md['high'])} ({up:+.0f}%) at "
                         f"{md['high_at']} · now {_px(md['last'])} ({now:+.0f}%)")
        else:
            lines.append(f"published {pub} ET · no price data yet")
        lines.append(rel.link)
        lines.append("")
    lines.append("_Not financial advice. Small-cap spikes often fade the same day._")
    return "\n".join(lines)


def quote_now(ticker: str) -> dict:
    """Market cap, latest price (extended hours included) and previous close, for an instant alert."""
    import yfinance as yf

    t = yf.Ticker(ticker)
    out: dict = {}
    try:
        fi = t.fast_info
        out["mcap"] = float(fi["market_cap"] or 0) or None
        out["prev_close"] = float(fi["previous_close"] or 0) or None
        out["last"] = float(fi["last_price"] or 0) or None
    except Exception:
        out.setdefault("mcap", None)
    try:
        h = t.history(period="1d", interval="1m", prepost=True)
        if len(h):
            out["last"] = float(h["Close"].iloc[-1])
            out["last_at"] = h.index[-1].astimezone(ET_TZ).strftime("%H:%M")
    except Exception as exc:
        print(f"::warning::live price failed {ticker}: {exc.__class__.__name__}")
    return out


def render_instant(rel: Release, tk: str, sc: int, q: dict, headline: str) -> str:
    """One catalyst as a short Hebrew Telegram message, sent the moment it is found."""
    pub = rel.published
    soft = " · לא מחייב" if rel.soft else ""
    mcap = f" · שווי שוק {_money(q['mcap'])}" if q.get("mcap") else ""
    lines = [f"⚡ *קטליסט חדש: ${tk}*",
             f"{KIND_HE.get(rel.kind, rel.kind)}{soft} · ציון {sc}/100{mcap}",
             headline,
             f"פורסם {pub.astimezone(ET_TZ):%H:%M} ET ({pub.astimezone(IL_TZ):%H:%M} שעון ישראל)"]
    if q.get("last"):
        price = f"מחיר עכשיו {_px(q['last'])}"
        if q.get("last_at"):
            price += f" ({q['last_at']} ET)"
        if q.get("prev_close"):
            price += f" · {(q['last'] / q['prev_close'] - 1) * 100:+.1f}% מהסגירה הקודמת"
        lines.append(price)
    else:
        lines.append("אין עדיין נתוני מחיר")
    lines += [rel.link, "", "_לא ייעוץ פיננסי. זינוקים במניות קטנות נוטים לדעוך באותו יום._"]
    return "\n".join(lines)


def send_instant(rel: Release, tk: str, sc: int, q: dict) -> None:
    """Translate the headline (fast, one try) and send; a failure here must not stop the polling."""
    import telegram_relay

    headline = rel.title
    try:
        headline = telegram_relay.translate(rel.title, timeout=20, attempts=1).strip() or rel.title
    except Exception as exc:
        print(f"::warning::headline translation failed for {tk}: {exc.__class__.__name__}")
    try:
        telegram_relay.send(render_instant(rel, tk, sc, q, headline))
        print(f"Instant alert sent: {tk} (score {sc})")
    except Exception as exc:
        print(f"::warning::instant alert failed for {tk}: {exc.__class__.__name__}")


def alert_now(rel: Release, max_mcap: float, min_score: int) -> None:
    """Score a fresh release right away and send each qualifying ticker to Telegram."""
    for tk in rel.tickers:
        q = quote_now(tk)
        if not q.get("mcap") or q["mcap"] > max_mcap or is_spac(tk):
            continue
        sc = score(rel, q["mcap"])
        if sc >= min_score:
            send_instant(rel, tk, sc, q)


def to_record(rel: Release, tk: str, sc: int, md: dict) -> dict:
    """One reported row as plain data, for the append-only catalyst log."""
    pub = rel.published.astimezone(ET_TZ)
    return {
        "date": pub.strftime("%Y-%m-%d"),
        "time_et": pub.strftime("%H:%M"),
        "ticker": tk,
        "kind": rel.kind,
        "soft": rel.soft,
        "score": sc,
        "mcap": md.get("mcap"),
        "at_release": md.get("at_release"),
        "high": md.get("high"),
        "high_at": md.get("high_at"),
        "last": md.get("last"),
        "title": rel.title,
        "link": rel.link,
    }


def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(path: str, seen: dict) -> None:
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=3)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(seen, f)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--duration-min", type=float, default=50)
    ap.add_argument("--interval-sec", type=float, default=120)
    ap.add_argument("--lookback-min", type=float, default=90, help="ignore releases older than this")
    ap.add_argument("--json", help="also write the reported rows as a JSON list (for the tracking log)")
    ap.add_argument("--instant", action="store_true",
                    help="send each catalyst to Telegram as soon as it is found, then keep polling")
    args = ap.parse_args()

    feeds = [f.strip() for f in (os.environ.get("PR_CATALYST_FEEDS") or DEFAULT_FEEDS).split(";") if f.strip()]
    max_mcap = float(os.environ.get("PR_CATALYST_MAX_MCAP") or 500e6)
    min_score = int(os.environ.get("PR_CATALYST_MIN_SCORE") or 50)
    state_path = os.environ.get("PR_CATALYST_STATE") or "state/pr_catalyst_seen.json"
    seen = load_state(state_path)

    start = dt.datetime.now(dt.timezone.utc)
    end = start + dt.timedelta(minutes=args.duration_min)
    found: dict[str, Release] = {}
    polls = 0
    page_fetches = 0
    seeding = "_seeded" not in seen
    while True:
        now = dt.datetime.now(dt.timezone.utc)
        items = fetch_all(feeds, verbose=polls == 0)
        polls += 1
        for it in items:
            if not it["uid"] or it["uid"] in seen:
                continue
            seen[it["uid"]] = now.isoformat()
            if seeding:  # first run ever: undated sitemap backlog must not look like fresh news
                continue
            if it["published"] and it["published"] < now - dt.timedelta(minutes=args.lookback_min):
                continue
            if it["published"] is None:
                it["published"] = now
            rel = classify(it)
            if rel:
                if not rel.tickers and page_fetches < 40:
                    page_fetches += 1
                    enrich_from_page(rel)
                if rel.tickers:
                    found[rel.uid] = rel
                    if args.instant:
                        alert_now(rel, max_mcap, min_score)
        if seeding:
            seeding = False
            seen["_seeded"] = "9999"  # never pruned
        if dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=args.interval_sec) > end:
            break
        time.sleep(args.interval_sec)
    save_state(state_path, seen)
    print(f"Polls: {polls}, candidate releases: {len(found)}")

    rows = []
    for rel in found.values():
        for tk in rel.tickers:
            md = market_data(tk, rel.published)
            if not md.get("mcap") or md["mcap"] > max_mcap or is_spac(tk):
                continue
            sc = score(rel, md["mcap"])
            if sc >= min_score:
                rows.append((rel, tk, sc, md))
    rows.sort(key=lambda r: (r[2], r[3].get("high", 0) / (r[3].get("at_release") or 1)), reverse=True)
    rows = rows[:10]
    print(f"Reported: {len(rows)}")

    window = f"{start.astimezone(ET_TZ):%H:%M}–{dt.datetime.now(ET_TZ):%H:%M}"
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(render(rows, window) if rows else "")  # empty file -> telegram_relay sends nothing
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump([to_record(*r) for r in rows], f, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
