#!/usr/bin/env python3
"""Fork-only helper: send Markdown text to Telegram, optionally followed by a Hebrew translation.

Usage:
    python scripts/telegram_relay.py --file report.md [--hebrew] [--skip-english]

Env:
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   required
    GEMINI_API_KEY                         required for --hebrew
    TRANSLATE_MODEL                        optional, defaults to GEMINI_MODEL or gemini-3.6-flash
"""
from __future__ import annotations

import argparse
import os
import sys
import time

import requests

TG_LIMIT = 3900  # Telegram hard limit is 4096 chars


def _chunks(text: str, limit: int = TG_LIMIT) -> list[str]:
    parts, buf = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if buf:
                parts.append(buf)
                buf = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(buf) + len(line) > limit:
            parts.append(buf)
            buf = ""
        buf += line
    if buf.strip():
        parts.append(buf)
    return parts


def send(text: str) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for part in _chunks(text):
        payload = {"chat_id": chat_id, "text": part, "disable_web_page_preview": True}
        r = requests.post(url, data={**payload, "parse_mode": "Markdown"}, timeout=30)
        if not r.ok:  # Markdown parse errors: resend as plain text
            r = requests.post(url, data=payload, timeout=30)
        r.raise_for_status()
        time.sleep(1)


def translate(text: str, target: str = "Hebrew", timeout: float = 300, attempts: int = 3) -> str:
    key = os.environ.get("GEMINI_API_KEY", "").split(",")[0].strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    model = os.environ.get("TRANSLATE_MODEL") or os.environ.get("GEMINI_MODEL") or "gemini-3.6-flash"
    model = model.split("/")[-1]
    prompt = (
        f"Translate the following financial market report into clear, natural {target} for an Israeli "
        "retail investor who is learning the market. Keep ticker symbols, numbers, percentages, "
        "prices and Markdown formatting exactly as they are. Do not add or remove information. "
        "Output only the translation.\n\n" + text
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    for attempt in range(attempts):
        r = requests.post(url, params={"key": key}, timeout=timeout,
                          json={"contents": [{"parts": [{"text": prompt}]}]})
        if r.ok:
            data = r.json()
            return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        if attempt + 1 < attempts:
            time.sleep(10 * (attempt + 1))
    r.raise_for_status()
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--hebrew", action="store_true", help="also send a Hebrew translation")
    ap.add_argument("--skip-english", action="store_true", help="only send the Hebrew translation")
    ap.add_argument("--header-he", default="🇮🇱 תרגום לעברית")
    ap.add_argument("--to-english", action="store_true",
                    help="source is not English (e.g. Chinese): translate it to English first")
    args = ap.parse_args()

    text = open(args.file, encoding="utf-8").read().strip()
    if not text:
        print("Nothing to send")
        return 0
    if args.to_english:
        text = "\n".join(translate(p, "English") for p in _chunks(text, limit=6000))
    if not args.skip_english:
        send(text)
        print("English sent")
    if args.hebrew:
        try:
            # Long reports are translated piece by piece to avoid model timeouts
            pieces = _chunks(text, limit=6000)
            for i, piece in enumerate(pieces, 1):
                header = args.header_he + (f" ({i}/{len(pieces)})" if len(pieces) > 1 else "")
                send(f"{header}\n\n{translate(piece)}")
            print(f"Hebrew sent ({len(pieces)} parts)")
        except Exception as exc:  # translation must not break the delivery
            print(f"::warning::Hebrew translation failed: {exc}")
            if args.skip_english:
                # Hebrew-only mode: fall back to the English text so the report still arrives
                send(text)
                print("English sent (fallback)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
