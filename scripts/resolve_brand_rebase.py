#!/usr/bin/env python3
"""Свести конфликт push: чужой каталог остаётся, наши артикулы кладём сверху."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git_bytes(spec: str) -> bytes:
    return subprocess.check_output(["git", "show", spec], cwd=ROOT)


def unmerged() -> list[str]:
    output = subprocess.check_output(
        ["git", "diff", "--name-only", "--diff-filter=U"],
        cwd=ROOT,
        text=True,
    )
    return [line for line in output.splitlines() if line]


def overlay_catalog(upstream: dict, replayed: dict, arts: set[str]) -> dict:
    """Полный прогон оставляет свой каталог. Один артикул дописывается в чужой."""
    if not arts:
        return replayed
    replayed_models = {model.get("art"): model for model in replayed.get("models") or []}
    models = []
    seen = set()
    for model in upstream.get("models") or []:
        art = model.get("art")
        if art in arts and art in replayed_models:
            models.append(replayed_models[art])
        else:
            models.append(model)
        seen.add(art)
    for art, model in replayed_models.items():
        if art in arts and art not in seen:
            models.append(model)
    upstream["models"] = models
    if replayed.get("brand_clean_at"):
        upstream["brand_clean_at"] = replayed["brand_clean_at"]
    return upstream


def overlay_report(upstream: dict, replayed: dict, arts: set[str]) -> dict:
    if not arts:
        return replayed
    kept = [image for image in upstream.get("images") or [] if image.get("art") not in arts]
    fresh = [image for image in replayed.get("images") or [] if image.get("art") in arts]
    images = kept + fresh
    images.sort(key=lambda image: (image.get("art") or "", image.get("position") or 0))
    replayed["images"] = images
    for key in ("previously_missed", "still_uncertain"):
        old = [item for item in upstream.get(key) or [] if item.get("art") not in arts]
        new = [item for item in replayed.get(key) or [] if item.get("art") in arts]
        replayed[key] = old + new
    return replayed


def take_side(path: str, arts: set[str]) -> None:
    """Во время rebase --theirs это наш коммит, --ours это уже запушенная ветка."""
    art = path.split("/")[1] if path.startswith("clean/") and "/" in path[6:] else ""
    side = "theirs" if (not arts or art in arts) else "ours"
    subprocess.check_call(["git", "checkout", f"--{side}", "--", path], cwd=ROOT)
    subprocess.check_call(["git", "add", "--", path], cwd=ROOT)


def main() -> int:
    arts = {item.strip().upper() for item in os.environ.get("BRAND_ARTS", "").split(",") if item.strip()}
    conflicts = unmerged()
    if not conflicts:
        return 0
    for path in conflicts:
        if path == "seed-catalog.json":
            merged = overlay_catalog(
                json.loads(git_bytes(":2:seed-catalog.json")),
                json.loads(git_bytes(":3:seed-catalog.json")),
                arts,
            )
            (ROOT / path).write_text(
                json.dumps(merged, ensure_ascii=False, separators=(", ", ": ")) + "\n",
                encoding="utf-8",
            )
            subprocess.check_call(["git", "add", "--", path], cwd=ROOT)
            continue
        if path == "reports/brand-removal.json":
            merged = overlay_report(
                json.loads(git_bytes(":2:reports/brand-removal.json")),
                json.loads(git_bytes(":3:reports/brand-removal.json")),
                arts,
            )
            (ROOT / path).write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            subprocess.check_call(["git", "add", "--", path], cwd=ROOT)
            continue
        if path == "reports/brand-removal.md":
            take_side(path, set())
            continue
        take_side(path, arts)
    left = unmerged()
    if left:
        print("Не удалось свести: " + ", ".join(left), file=sys.stderr)
        return 1
    print("Конфликт ветки сведён, чужие модели сохранены.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
