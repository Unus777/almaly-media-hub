"""Проверки сопоставления названия бренда. Картинки не нужны."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from strip_brand import (
    _items_from_manifest,
    _local_under_root,
    is_ceramic_suffix,
    merge_report,
    order_like_dealer,
    score_brand,
)


def test_positive_names():
    samples = [
        "АЛМАЛЫ",
        "АЛМАЛЫ-КЕРАМИК",
        "АЛМАЛЫ - КЕРАМИК",
        "алмалы",
        "Алмалы-Керамик",
        "АЛМАЛЫ",
        "ALMALY",
        "Almaly",
        "almaly ceramic",
        "ALMALY CERAMIC",
        "Almaly-Ceramic",
        "almaliceramic",
        "ALMALICERAMIC",
        "ЛМАЛЫ",  # отвалилась первая буква
        "АЛМАЛИ",  # Ы прочитана как И
        "АЛМАЛЫКЕРАМИК",
        "АЛМАЛ 7 КЕРАМИК",
        "ALMALI",
        "Almali",
        "АЛМАЛ КЕРАМИК",
        "ЛМАЛЫ -КЕРАМИК",
        "АЛМАЛЫ-КЕРА",
        "АЛМАЛЫ-КЕРАМУ",
        "АЛМАЛЫ-КЕРАМ",
        "алмалы керамик",
        "АЛМАЛЫ КЕРАМИК",
        "ALMALIL",
        "МАЛЫ-КЕРАМИК",
        "ЛМАЛЫ-КЕРАМИ",
        "ллмллы-КЕРАМИК",
    ]
    for text in samples:
        score = score_brand(text)
        assert score >= 86, f"{text!r} → {score}"


def test_not_the_brand():
    samples = [
        "КЕРАМОГРАНИТ",
        "КЕРАМИК",
        "АЙССНОУ",
        "БЕТОН КРЕМ",
        "ФОРМАТ",
        "СТИЛЬ В КАЖДОЙ ДЕТАЛИ",
        "60 x 120",
        "МАТОВАЯ ПОВЕРХНОСТЬ",
        "CERAMIC",
        "GRANITE",
        "",
        "АЛМ",
        "—— ЕЕ SSS",
        "АМ ALMALI МА МАТ",
        "РАЗМЕР ПЛИТКИ",
    ]
    for text in samples:
        score = score_brand(text)
        assert score < 86, f"{text!r} не должен проходить, счёт {score}"


def test_manifest_paths():
    assert _local_under_root("../etc/passwd") is None
    assert _local_under_root("clean/../../etc/passwd") is None
    local = _local_under_root("clean/VHP600000/07.jpg")
    assert local is not None and local.is_file()
    items = _items_from_manifest(
        {
            "photos": [
                {"photo_id": "07", "file": "clean/VHP600000/07.jpg", "tag": "interior"},
                {"photo_id": "nope", "file": "clean/../../etc/passwd"},
                {"url": "http://example.test/01.jpg"},
                {"photo_id": "remote", "url": "https://example.test/img/02.jpg"},
            ]
        }
    )
    assert [item["photo_id"] for item in items] == ["07", "remote"]
    assert items[0]["local"].endswith("clean/VHP600000/07.jpg")
    assert items[1]["url"] == "https://example.test/img/02.jpg"


def test_merge_keeps_other_arts():
    previous = {
        "images": [
            {"art": "AAA", "position": 1, "status": "removed"},
            {"art": "BBB", "position": 1, "status": "no_brand"},
        ],
        "previously_missed": [{"art": "AAA", "position": 2}, {"art": "BBB", "position": 3}],
        "still_uncertain": [{"art": "BBB", "position": 4}],
    }
    fresh = [{"art": "AAA", "position": 1, "status": "no_brand"}]
    images, missed, unsure = merge_report(previous, fresh, {"AAA"})
    assert [item["art"] for item in images] == ["AAA", "BBB"]
    assert images[0]["status"] == "no_brand"
    assert missed == [{"art": "BBB", "position": 3}]
    assert unsure == [{"art": "BBB", "position": 4}]


def test_dealer_order():
    photos = [
        {"photo_id": "03"},
        {"photo_id": "01"},
        {"photo_id": "extra"},
        {"photo_id": "02"},
    ]
    ordered = order_like_dealer(photos, ["01", "02", "03"])
    assert [item["photo_id"] for item in ordered] == ["01", "02", "03", "extra"]


def test_suffix():
    assert is_ceramic_suffix("-КЕРАМИК")
    assert is_ceramic_suffix("КЕРАМИК")
    assert is_ceramic_suffix("CERAMIC")
    assert not is_ceramic_suffix("КЕРАМОГРАНИТ")
    assert not is_ceramic_suffix("ФОРМАТ")


if __name__ == "__main__":
    test_positive_names()
    test_not_the_brand()
    test_suffix()
    test_dealer_order()
    test_merge_keeps_other_arts()
    test_manifest_paths()
    print("ok")
