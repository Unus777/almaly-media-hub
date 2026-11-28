#!/usr/bin/env python3
"""Две очистки пушат каталог одновременно: чужая модель должна уцелеть."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from resolve_brand_rebase import overlay_catalog, overlay_report  # noqa: E402


def run(cmd: list[str], cwd: Path, env: dict | None = None) -> None:
    subprocess.check_call(cmd, cwd=cwd, env=env)


def git(repo: Path, *args: str) -> None:
    run(["git", "-C", str(repo), *args], repo)


def write_state(repo: Path, aaa: str, bbb: str) -> None:
    (repo / "clean" / "AAA").mkdir(parents=True, exist_ok=True)
    (repo / "clean" / "BBB").mkdir(parents=True, exist_ok=True)
    (repo / "clean" / "AAA" / "01.jpg").write_bytes(aaa.encode())
    (repo / "clean" / "BBB" / "01.jpg").write_bytes(bbb.encode())
    (repo / "reports").mkdir(exist_ok=True)
    catalog = {
        "models": [
            {"art": "AAA", "clean_photos": [{"url": f"clean/AAA/{aaa}"}]},
            {"art": "BBB", "clean_photos": [{"url": f"clean/BBB/{bbb}"}]},
        ],
        "brand_clean_at": bbb,
    }
    (repo / "seed-catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    report = {
        "images": [
            {"art": "AAA", "position": 1, "status": aaa},
            {"art": "BBB", "position": 1, "status": bbb},
        ]
    }
    (repo / "reports" / "brand-removal.json").write_text(json.dumps(report), encoding="utf-8")


def test_overlay_keeps_other_model() -> None:
    upstream = {
        "models": [
            {"art": "AAA", "clean_photos": [{"url": "from-full"}]},
            {"art": "BBB", "clean_photos": [{"url": "old"}]},
        ]
    }
    replayed = {
        "models": [
            {"art": "AAA", "clean_photos": [{"url": "stale"}]},
            {"art": "BBB", "clean_photos": [{"url": "from-button"}]},
        ],
        "brand_clean_at": "now",
    }
    merged = overlay_catalog(upstream, replayed, {"BBB"})
    urls = {model["art"]: model["clean_photos"][0]["url"] for model in merged["models"]}
    assert urls == {"AAA": "from-full", "BBB": "from-button"}, urls
    report = overlay_report(
        {"images": [{"art": "AAA", "position": 1}, {"art": "BBB", "position": 1, "status": "old"}]},
        {"images": [{"art": "BBB", "position": 1, "status": "new"}]},
        {"BBB"},
    )
    assert [item.get("status", "kept") for item in report["images"]] == ["kept", "new"]


def test_parallel_push(tmp: Path) -> None:
    bare = tmp / "origin.git"
    run(["git", "init", "--bare", "-b", "gh-pages", str(bare)], tmp)
    first = tmp / "first"
    run(["git", "clone", str(bare), str(first)], tmp)
    git(first, "config", "user.email", "t@example.com")
    git(first, "config", "user.name", "t")
    write_state(first, "base", "base")
    git(first, "add", "-A")
    git(first, "commit", "-m", "base")
    git(first, "push", "origin", "HEAD:gh-pages")

    second = tmp / "second"
    run(["git", "clone", str(bare), str(second)], tmp)
    git(second, "config", "user.email", "t@example.com")
    git(second, "config", "user.name", "t")

    write_state(first, "from-full", "base")
    git(first, "add", "-A")
    git(first, "commit", "-m", "full")
    git(first, "push", "origin", "HEAD:gh-pages")

    write_state(second, "base", "from-button")
    scripts = second / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "scripts" / "push_brand_clean.sh", scripts / "push_brand_clean.sh")
    shutil.copy(ROOT / "scripts" / "resolve_brand_rebase.py", scripts / "resolve_brand_rebase.py")
    env = os.environ.copy()
    env["BRAND_ARTS"] = "BBB"
    run(["bash", "scripts/push_brand_clean.sh"], second, env)

    check = tmp / "check"
    run(["git", "clone", str(bare), str(check)], tmp)
    catalog = json.loads((check / "seed-catalog.json").read_text(encoding="utf-8"))
    urls = {model["art"]: model["clean_photos"][0]["url"] for model in catalog["models"]}
    assert urls == {"AAA": "clean/AAA/from-full", "BBB": "clean/BBB/from-button"}, urls
    assert (check / "clean" / "AAA" / "01.jpg").read_bytes() == b"from-full"
    assert (check / "clean" / "BBB" / "01.jpg").read_bytes() == b"from-button"
    report = json.loads((check / "reports" / "brand-removal.json").read_text(encoding="utf-8"))
    statuses = {image["art"]: image["status"] for image in report["images"]}
    assert statuses == {"AAA": "from-full", "BBB": "from-button"}, statuses


def test_stage_manifest(tmp: Path) -> None:
    repo = tmp / "stage"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "stage_button_manifest.py", repo / "scripts" / "stage_button_manifest.py")
    env = os.environ.copy()
    env["BRAND_ARTS"] = "VHF600849"
    env["BRAND_MANIFEST"] = json.dumps(
        {"art": "vhf600849", "photos": [{"url": "https://example.test/01.jpg"}]}
    )
    run(["python3", "scripts/stage_button_manifest.py"], repo, env)
    saved = json.loads((repo / "inbox" / "VHF600849" / "manifest.json").read_text(encoding="utf-8"))
    assert saved["art"] == "VHF600849"
    env["BRAND_MANIFEST"] = json.dumps({"art": "../etc", "photos": [{"url": "https://example.test/a.jpg"}]})
    rejected = subprocess.run(
        ["python3", "scripts/stage_button_manifest.py"],
        cwd=repo,
        env=env,
        check=False,
    )
    assert rejected.returncode == 2


def main() -> None:
    test_overlay_keeps_other_model()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        test_parallel_push(root)
        test_stage_manifest(root)
    print("ok")


if __name__ == "__main__":
    main()
