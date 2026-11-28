#!/usr/bin/env python3
"""Положить список кадров из кнопки в inbox/, не коммитя его из браузера."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    raw = os.environ.get("BRAND_MANIFEST", "").strip()
    if not raw:
        return 0
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        print("список кадров с кнопки не читается", file=sys.stderr)
        return 2
    if not isinstance(data, dict):
        print("список кадров с кнопки пустой", file=sys.stderr)
        return 2
    art = str(data.get("art") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{1,40}", art):
        print("некорректный артикул в списке кадров", file=sys.stderr)
        return 2
    wanted = {item.strip().upper() for item in os.environ.get("BRAND_ARTS", "").split(",") if item.strip()}
    if wanted and art not in wanted:
        print(f"список кадров {art} не совпадает с запуском", file=sys.stderr)
        return 2
    photos = data.get("photos")
    if not isinstance(photos, list) or not photos:
        print("в списке кадров нет фотографий", file=sys.stderr)
        return 2
    data["art"] = art
    path = ROOT / "inbox" / art / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"Кадры кнопки: {art}, {len(photos)} шт.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
