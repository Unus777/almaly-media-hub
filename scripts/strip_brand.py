#!/usr/bin/env python3
"""Собрать поток B («Без логотипа») по порядку дилерского каталога.

Список и порядок кадров берутся из data.json дилера (img/<арт>/<id>.jpg),
а не из укороченного потока A. Надпись «Алмалы» / «Алмалы-Керамик» /
Almaly / Almaly Ceramic ищется по всему кадру: шапка, подвал, середина,
вытянутый контраст, инверсия и крупный масштаб подвала. Стирается только
полоса букв. Рисунок плитки вне неё не меняется. Поток A не переписывается.

Запуск:
    python scripts/strip_brand.py
    python scripts/strip_brand.py --arts VHFZ612810,VHP612038
    python scripts/strip_brand.py --detect-only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("OMP_THREAD_LIMIT", "1")

import cv2
import numpy as np
import pytesseract

ROOT = Path(__file__).resolve().parents[1]
BRANDS = (
    "АЛМАЛЫКЕРАМИК",
    "АЛМАЛЫ",
    "АЛМАЛИ",
    "ALMALYCERAMIC",
    "ALMALICERAMIC",
    "ALMALY",
    "ALMALI",
)
# Латинские буквы, которые Tesseract путает с кириллицей.
LAT2CYR = str.maketrans(
    {
        "A": "А",
        "B": "В",
        "C": "С",
        "E": "Е",
        "H": "Н",
        "K": "К",
        "M": "М",
        "O": "О",
        "P": "Р",
        "T": "Т",
        "X": "Х",
        "Y": "У",
    }
)
# Порог принятия: ниже — не трогаем картинку. 80–86 оставляем в отчёте
# как неуверенное совпадение и не стираем.
ACCEPT_SCORE = 86.0
REVIEW_SCORE = 80.0


def normalize(text: str) -> str:
    text = text.upper().replace("Ё", "Е").translate(LAT2CYR)
    return re.sub(r"[^A-ZА-Я]", "", text)


def latin_letters(text: str) -> str:
    return re.sub(r"[^A-Z]", "", text.upper())


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a or not b:
        return max(len(a), len(b))
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            ins, delete, sub = prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)
            cur.append(min(ins, delete, sub))
        prev = cur
    return prev[-1]


def ratio(a: str, b: str) -> float:
    if not a and not b:
        return 100.0
    return 100.0 * (1.0 - levenshtein(a, b) / max(len(a), len(b)))


def _best_against(candidate: str, brands: tuple[str, ...]) -> float:
    if len(candidate) < 5:
        return 0.0
    best = 0.0
    for brand in brands:
        best = max(best, ratio(candidate, brand))
        # Короткое имя часто читается с хвостом: «АЛМАЛЫ-КЕРА», «АЛМАЛЫ-КЕРАМУ».
        extra = 8 if len(brand) <= 8 else 3
        if len(brand) <= len(candidate) <= len(brand) + extra:
            for slice_ in (candidate[: len(brand)], candidate[-len(brand) :]):
                best = max(best, ratio(slice_, brand))
                if levenshtein(slice_, brand) <= 1 and len(slice_) >= 5:
                    best = max(best, 90.0)
        # Одна опечатка, но не обрубок («АЛМАЛ» короче имени и не должен
        # обгонять полную надпись «АЛМАЛЫ-КЕРАМИК»).
        if abs(len(candidate) - len(brand)) <= 1 and levenshtein(candidate, brand) <= 1 and len(candidate) >= 5:
            best = max(best, 90.0)
    return best


def score_brand(text: str) -> float:
    """0–100, насколько строка похожа на название бренда, а не на описание плитки.

    Латинская форма учитывается только если почти все буквы и так латинские.
    Иначе «АМ ALMALI МА МАТ» схлопывается в ALMALI и получает ложные 100.
    """
    folded = normalize(text)
    if "ГРАНИТ" in folded:
        folded = folded.replace("ГРАНИТ", "")
    best = max(_best_against(folded, BRANDS), _ceramic_brand_score(text))
    raw = latin_letters(text)
    all_letters = re.sub(r"[^A-ZА-ЯЁ]", "", text.upper())
    if raw and len(raw) >= max(5, len(all_letters) - 1):
        if "GRANIT" in raw:
            raw = raw.replace("GRANIT", "")
        best = max(best, _best_against(raw, ("ALMALYCERAMIC", "ALMALICERAMIC", "ALMALY", "ALMALI")))
    return best


def _ceramic_brand_score(text: str) -> float:
    """«МАЛЫ-КЕРАМИК» и «ллмллы-КЕРАМИК»: имя обрезано, хвост «Керамик» на месте."""
    folded = normalize(text)
    raw = latin_letters(text)
    pairs = (
        (folded, "КЕРАМИК", ("АЛМАЛЫ", "АЛМАЛИ")),
        (raw, "CERAMIC", ("ALMALY", "ALMALI")),
    )
    for src, suffix, brands in pairs:
        stem = ""
        matched = False
        for cut in range(len(suffix), 4, -1):
            if len(src) < cut + 4:
                continue
            tail = src[-cut:]
            if ratio(tail, suffix[:cut]) >= 80:
                stem = src[:-cut]
                matched = True
                break
        if not matched:
            continue
        for brand in brands:
            if brand.endswith(stem) or stem.endswith(brand[-4:]):
                return 92.0
            if ratio(stem, brand) >= 60:
                return 92.0
    return 0.0


def is_ceramic_suffix(text: str) -> bool:
    folded = normalize(text)
    raw = latin_letters(text)
    if "ГРАНИТ" in folded or "GRANIT" in raw:
        return False
    if len(folded) >= 6 and ratio(folded, "КЕРАМИК") >= 78:
        return True
    if len(raw) >= 6 and ratio(raw, "CERAMIC") >= 78:
        return True
    return False


def _ocr_crop(bgr: np.ndarray, origin: tuple[int, int], psm: int) -> list[dict]:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    data = pytesseract.image_to_data(
        rgb,
        lang="rus+eng",
        config=f"--psm {psm} --dpi 140",
        output_type=pytesseract.Output.DICT,
    )
    ox, oy = origin
    words = []
    for i, token in enumerate(data["text"]):
        token = (token or "").strip()
        if not token:
            continue
        conf = float(data["conf"][i])
        # «ALMALI» на светлом полу Миррор Вайт читается с уверенностью ~19
        # и счётом 100. Слабый мусор с «почти брендом» не оставляем.
        if conf < 8:
            continue
        if conf < 22:
            brand_score = score_brand(token)
            if conf < 15 and brand_score < 96:
                continue
            if brand_score < REVIEW_SCORE:
                continue
        words.append(
            {
                "x": int(data["left"][i]) + ox,
                "y": int(data["top"][i]) + oy,
                "w": int(data["width"][i]),
                "h": int(data["height"][i]),
                "conf": conf,
                "text": token,
            }
        )
    return words


def _regions(width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Полный кадр плюс узкие окна сверху и снизу.

    Мелкий разрядный кикер («А Л М А Л Ы - К Е Р А М И К») теряется,
    если отдать Tesseract всю шапку: крупный заголовок перетягивает
    сегментацию. Окно ~480px по ширине его читает.
    """
    regions = [(0, 0, width, height)]
    # Выше ~160px шапка начинает включать заголовок карточки, и Tesseract
    # теряет мелкий разрядный кикер. Ниже 120px обрезается вторая строка.
    top_h = min(height, 160)
    bot_h = min(height, max(170, int(height * 0.14)))
    win, step = 460, 260
    bands = [(0, top_h), (max(0, height - bot_h), height)]
    for y0, y1 in bands:
        x = 0
        while x < width:
            x1 = min(width, x + win)
            regions.append((x, y0, x1, y1))
            if x1 == width:
                break
            x += step
    return regions


def _windows(width: int, y0: int, y1: int, win: int, step: int) -> list[tuple[int, int, int, int]]:
    boxes = []
    x = 0
    while x < width:
        x1 = min(width, x + win)
        boxes.append((x, y0, x1, y1))
        if x1 == width:
            break
        x += step
    return boxes


def _prep(bgr: np.ndarray, mode: str) -> np.ndarray:
    if mode == "raw":
        return bgr
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.normalize(gray, None, 0, 255, cv2.NORM_MINMAX)
    if mode == "invert":
        gray = 255 - gray
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def _ocr_prepared(
    bgr: np.ndarray,
    boxes: list[tuple[int, int, int, int]],
    mode: str,
    psm: int,
    scale: int = 1,
) -> list[dict]:
    words: list[dict] = []
    for x0, y0, x1, y1 in boxes:
        crop = bgr[y0:y1, x0:x1]
        if crop.size == 0:
            continue
        prep = _prep(crop, mode)
        if scale != 1:
            prep = cv2.resize(prep, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        for word in _ocr_crop(prep, (0, 0), psm):
            word["x"] = int(word["x"] / scale) + x0
            word["y"] = int(word["y"] / scale) + y0
            word["w"] = max(1, int(word["w"] / scale))
            word["h"] = max(1, int(word["h"] / scale))
            words.append(word)
    return words


def ocr_words(bgr: np.ndarray) -> list[dict]:
    """Весь кадр, шапка, подвал, середина, контраст, инверсия и крупный масштаб.

    Разрядный «ALMALI» на глянцевом полу не виден на высоком окне подвала
    и приходит с низкой уверенностью. Короткое окно с вытянутым контрастом
    и psm 11 его собирает. Середина кадра проверяется отдельно от шапки.
    """
    height, width = bgr.shape[:2]
    words: list[dict] = []
    for x0, y0, x1, y1 in _regions(width, height):
        crop = bgr[y0:y1, x0:x1]
        if crop.size == 0:
            continue
        words.extend(_ocr_crop(crop, (x0, y0), psm=6))
        if (x1 - x0) < width or (y1 - y0) < height:
            words.extend(_ocr_crop(crop, (x0, y0), psm=11))
    top_h = min(height, 120)
    bot_y = max(0, height - 110)
    top = _windows(width, 0, top_h, 420, 200)
    bot = _windows(width, bot_y, height, 420, 200)
    words.extend(_ocr_prepared(bgr, top + bot, "contrast", 11, scale=1))
    words.extend(_ocr_prepared(bgr, bot, "contrast", 11, scale=2))
    words.extend(_ocr_prepared(bgr, top + bot, "invert", 11, scale=1))
    # Середина: имя бывает не в шапке и не в подвале.
    y = int(height * 0.16)
    y_end = int(height * 0.84)
    while y < y_end:
        y1 = min(height, y + 340)
        words.extend(_ocr_prepared(bgr, _windows(width, y, y1, 520, 300), "contrast", 11))
        if y1 >= y_end or y1 == height:
            break
        y += 260
    return words


def _lines(words: list[dict]) -> list[list[dict]]:
    lines: list[dict] = []
    for word in sorted(words, key=lambda w: (w["y"] + w["h"] / 2, w["x"])):
        cy = word["y"] + word["h"] / 2
        placed = False
        for line in lines:
            if abs(cy - line["cy"]) <= max(8, 0.65 * max(word["h"], line["h"])):
                line["words"].append(word)
                n = len(line["words"])
                line["cy"] = (line["cy"] * (n - 1) + cy) / n
                line["h"] = max(line["h"], word["h"])
                placed = True
                break
        if not placed:
            lines.append({"cy": cy, "h": word["h"], "words": [word]})
    cleaned = []
    for line in lines:
        tokens = _merge_spaced_letters(sorted(line["words"], key=lambda w: w["x"]))
        if tokens:
            cleaned.append(tokens)
    return cleaned


def _is_single_letter(word: dict) -> bool:
    return max(len(normalize(word["text"])), len(latin_letters(word["text"]))) == 1


def _merge_spaced_letters(tokens: list[dict]) -> list[dict]:
    """Склеить «A L M A L I» в одно слово. Одиночные знаки препинания выбросить."""
    merged: list[dict] = []
    buf: list[dict] = []

    def flush() -> None:
        nonlocal buf
        if not buf:
            return
        if len(buf) >= 4:
            x0 = min(t["x"] for t in buf)
            y0 = min(t["y"] for t in buf)
            x1 = max(t["x"] + t["w"] for t in buf)
            y1 = max(t["y"] + t["h"] for t in buf)
            merged.append(
                {
                    "x": x0,
                    "y": y0,
                    "w": x1 - x0,
                    "h": y1 - y0,
                    "conf": min(t["conf"] for t in buf),
                    "text": "".join(t["text"] for t in buf),
                }
            )
        else:
            for token in buf:
                if not _is_single_letter(token):
                    merged.append(token)
        buf = []

    for token in tokens:
        if _is_single_letter(token):
            if buf:
                prev = buf[-1]
                gap = token["x"] - (prev["x"] + prev["w"])
                if gap > max(30, 2.4 * max(token["h"], prev["h"])):
                    flush()
            buf.append(token)
        else:
            flush()
            folded = normalize(token["text"])
            latin = latin_letters(token["text"])
            if len(folded) >= 2 or len(latin) >= 2:
                merged.append(token)
    flush()
    return merged


def find_brand_hits(words: list[dict], width: int, height: int) -> tuple[list[dict], list[dict]]:
    """Вернуть (принятые рамки, неуверенные кандидаты)."""
    accepted: list[dict] = []
    unsure: list[dict] = []
    for line in _lines(words):
        for i in range(len(line)):
            for length in range(1, 5):
                chunk = line[i : i + length]
                if len(chunk) < length:
                    break
                if length > 1:
                    gap = chunk[-1]["x"] - (chunk[-2]["x"] + chunk[-2]["w"])
                    if gap > max(70, 3.5 * max(c["h"] for c in chunk)):
                        break
                text = " ".join(c["text"] for c in chunk)
                score = score_brand(text)
                if score < REVIEW_SCORE:
                    continue
                x0 = min(c["x"] for c in chunk)
                y0 = min(c["y"] for c in chunk)
                x1 = max(c["x"] + c["w"] for c in chunk)
                y1 = max(c["y"] + c["h"] for c in chunk)
                hit = {
                    "text": text,
                    "score": round(score, 1),
                    "x": x0,
                    "y": y0,
                    "w": x1 - x0,
                    "h": y1 - y0,
                    "conf": round(min(c["conf"] for c in chunk), 1),
                }
                # Дописать «Керамик», если оно стоит сразу справа отдельным словом.
                nxt = line[i + length] if i + length < len(line) else None
                if nxt is not None and is_ceramic_suffix(nxt["text"]):
                    gap = nxt["x"] - x1
                    if 0 <= gap <= max(80, 4 * hit["h"]):
                        hit["text"] = f"{text} {nxt['text']}"
                        hit["w"] = nxt["x"] + nxt["w"] - x0
                        hit["y"] = min(hit["y"], nxt["y"])
                        hit["h"] = max(y1, nxt["y"] + nxt["h"]) - hit["y"]
                        hit["score"] = round(max(score, score_brand(hit["text"])), 1)
                if hit["w"] < 48 or hit["h"] < 10:
                    continue
                if hit["h"] > 88 or hit["w"] > 0.72 * width or hit["h"] > 0.09 * height:
                    hit["note"] = "рамка слишком большая, пропущена"
                    unsure.append(hit)
                    continue
                (accepted if score >= ACCEPT_SCORE else unsure).append(hit)
    accepted = _suppress_overlaps(accepted)
    return accepted, unsure


def _suppress_overlaps(hits: list[dict]) -> list[dict]:
    # При равном счёте оставляем более длинную надпись («Алмалы-Керамик», не «Алмалы»).
    def tightness(hit: dict) -> int:
        folded = normalize(hit["text"])
        if not folded:
            return 99
        return min(abs(len(folded) - len(brand)) for brand in BRANDS)

    hits = sorted(hits, key=lambda h: (-h["score"], tightness(h), h["h"], -len(normalize(h["text"]))))
    kept: list[dict] = []
    for hit in hits:
        box = (hit["x"], hit["y"], hit["x"] + hit["w"], hit["y"] + hit["h"])
        area = max(1, hit["w"] * hit["h"])
        replaced = False
        skip = False
        for kept_hit in list(kept):
            kbox = (kept_hit["x"], kept_hit["y"], kept_hit["x"] + kept_hit["w"], kept_hit["y"] + kept_hit["h"])
            karea = max(1, kept_hit["w"] * kept_hit["h"])
            overlaps = _iou(box, kbox) > 0.35 or _contains(box, kbox, area) or _contains(kbox, box, karea)
            if not overlaps:
                continue
            # Высокое окно с мусором вокруг строки не должно съедать саму строку «ALMALY».
            if hit["h"] <= 40 and hit["h"] <= kept_hit["h"] * 0.55 and hit["score"] >= 90:
                kept.remove(kept_hit)
                replaced = True
                continue
            skip = True
            break
        if skip:
            continue
        kept.append(hit)
        if replaced:
            continue
    return kept


def _iou(a, b) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return inter / max(1, min(area_a, area_b))


def _contains(inner, outer, inner_area: int) -> bool:
    ix = max(0, min(inner[2], outer[2]) - max(inner[0], outer[0]))
    iy = max(0, min(inner[3], outer[3]) - max(inner[1], outer[1]))
    return ix * iy > 0.7 * inner_area


def _ink_columns(gray: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> tuple[np.ndarray, int]:
    roi = gray[y0:y1, x0:x1]
    if roi.size == 0:
        return np.zeros(0, dtype=bool), 0
    bg = float(np.median(np.concatenate([roi[:, 0], roi[:, -1]])))
    ink = np.abs(roi.astype(np.int16) - bg) > 36
    # Буква занимает заметную долю высоты полосы, тонкая линейка — нет.
    need = max(3, int(0.30 * roi.shape[0]))
    return ink.sum(axis=0) >= need, need


def expand_spaced_word(gray: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int, int]:
    """Добрать буквы, которые OCR обрезал у разрядной надписи «А Л М А Л Ы - К Е Р А М И К»."""
    height, width = gray.shape
    y0 = max(0, y0)
    y1 = min(height, y1)
    if y1 - y0 < 4:
        return x0, y0, x1, y1
    # Влево почти не идём: слева от названия часто розетка, а обрезанный
    # хвост «Керамик» всегда справа. Длинный шаг влево закрашивал сам знак.
    left_lim = max(0, x0 - 10)
    right_lim = min(width, x1 + 260)
    letters, _need = _ink_columns(gray, y0, y1, left_lim, right_lim)
    if letters.size == 0 or not letters.any():
        return x0, y0, x1, y1
    # Сплошная фактура пола даёт «буквы» почти в каждом столбце — тогда не расширяем.
    if float(letters.mean()) > 0.55:
        return x0, y0, x1, y1
    max_gap = max(34, int((y1 - y0) * 2.1))
    origin = x0 - left_lim
    end = x1 - left_lim

    def walk(start: int, step: int) -> int:
        x = min(max(start, 0), letters.size - 1)
        gap = 0
        last = x
        while 0 <= x < letters.size:
            if letters[x]:
                last = x
                gap = 0
            else:
                gap += 1
                if gap > max_gap:
                    break
            nxt = x + step
            if nxt < 0 or nxt >= letters.size:
                break
            x = nxt
        return last

    left = walk(origin, -1)
    right = walk(max(0, end - 1), 1)
    return left_lim + left, y0, left_lim + right + 1, y1


def tighten(gray: np.ndarray, hit: dict) -> tuple[int, int, int, int]:
    """Сжать рамку до штрихов и добрать обрезанный разрядный хвост."""
    height, width = gray.shape
    pad_x = 4
    x0 = max(0, hit["x"] - pad_x)
    y0 = max(0, hit["y"] - 3)
    x1 = min(width, hit["x"] + hit["w"] + 6)
    y1 = min(height, hit["y"] + hit["h"] + 3)
    x0, y0, x1, y1 = expand_spaced_word(gray, x0, y0, x1, y1)
    roi = gray[y0:y1, x0:x1]
    if roi.size == 0:
        return x0, y0, x1, y1
    border = np.concatenate([roi[0, :], roi[-1, :], roi[:, 0], roi[:, -1]])
    bg = float(np.median(border))
    glyphs = np.abs(roi.astype(np.int16) - bg) > 16
    rows = np.where(glyphs.sum(axis=1) >= 2)[0]
    cols = np.where(glyphs.sum(axis=0) >= 2)[0]
    if len(rows) < 3 or len(cols) < 6:
        return x0, y0, x1, y1
    top = int(rows[0])
    bottom = int(rows[-1])
    left = int(cols[0])
    right = int(cols[-1])
    halo = 3
    return (
        max(0, x0 + left - halo),
        max(0, y0 + top - halo),
        min(width, x0 + right + 1 + halo),
        min(height, y0 + bottom + 1 + halo),
    )


def _gradient_fill(image: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> None:
    height = image.shape[0]
    above_slice = image[max(0, y0 - 8) : max(0, y0 - 1), x0:x1]
    below_slice = image[min(height, y1 + 1) : min(height, y1 + 8), x0:x1]
    if above_slice.size == 0 or below_slice.size == 0:
        return
    above = np.median(above_slice, axis=0)
    below = np.median(below_slice, axis=0)
    span = max(1, y1 - y0)
    for i, y in enumerate(range(y0, y1)):
        t = (i + 1) / (span + 1)
        image[y, x0:x1] = (1 - t) * above + t * below


def _textured(image: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> bool:
    height, width = image.shape[:2]
    y_a0, y_a1 = max(0, y0 - 10), max(0, y0 - 2)
    y_b0, y_b1 = min(height, y1 + 2), min(height, y1 + 10)
    samples = []
    if y_a1 > y_a0:
        samples.append(image[y_a0:y_a1, x0:x1].reshape(-1, image.shape[2]))
    if y_b1 > y_b0:
        samples.append(image[y_b0:y_b1, x0:x1].reshape(-1, image.shape[2]))
    if not samples:
        return False
    stack = np.concatenate(samples, axis=0).astype(np.float32)
    return float(stack.std(axis=0).mean()) >= 7.0


def _hit_contrast(image: np.ndarray, hit: dict) -> float:
    """Плоский угол без букв (шов плитки) не считаем надписью."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape
    x0 = max(0, int(hit["x"]))
    y0 = max(0, int(hit["y"]))
    x1 = min(width, int(hit["x"] + hit["w"]))
    y1 = min(height, int(hit["y"] + hit["h"]))
    roi = gray[y0:y1, x0:x1]
    if roi.size == 0:
        return 0.0
    return float(roi.std())


def _brandish_token(text: str) -> bool:
    if score_brand(text) >= 70 or is_ceramic_suffix(text):
        return True
    folded = normalize(text)
    raw = latin_letters(text)
    pieces = ("МАЛЫ", "МАЛИ", "АЛМА", "ЛМАЛ", "КЕРА", "MALY", "MALI", "ALMA", "CERA")
    return any(piece in folded or piece in raw for piece in pieces)


def extend_hits_along_line(image: np.ndarray, hits: list[dict]) -> list[dict]:
    """Добрать «-КЕРАМИК», если OCR увидел только «АЛМАЛЫ» на той же строке."""
    if not hits:
        return hits
    height, width = image.shape[:2]
    extended = []
    for hit in hits:
        grown = dict(hit)
        cy = hit["y"] + hit["h"] / 2
        y0 = max(0, int(cy - max(46, hit["h"] * 2)))
        y1 = min(height, int(cy + max(46, hit["h"] * 2)))
        words = []
        for psm in (6, 7, 11):
            words.extend(_ocr_prepared(image, [(0, y0, width, y1)], "contrast", psm, scale=2))
        span0 = grown["x"]
        span1 = grown["x"] + grown["w"]
        changed = True
        while changed:
            changed = False
            for token in words:
                if not _brandish_token(token["text"]):
                    continue
                token_x1 = token["x"] + token["w"]
                overlaps = not (token_x1 < span0 - 100 or token["x"] > span1 + 100)
                if not overlaps:
                    continue
                new0 = min(span0, token["x"])
                new1 = max(span1, token_x1)
                if new0 < span0 or new1 > span1:
                    span0, span1 = new0, new1
                    changed = True
        grown["x"] = span0
        grown["w"] = max(1, span1 - span0)
        extended.append(grown)
    return extended


_LAMA_LOCK = None
_LAMA_SESSION = None
_LAMA_INIT_DONE = False


def _get_lama_session():
    global _LAMA_LOCK, _LAMA_SESSION, _LAMA_INIT_DONE
    if _LAMA_INIT_DONE:
        return _LAMA_SESSION
    import threading

    if _LAMA_LOCK is None:
        _LAMA_LOCK = threading.Lock()
    with _LAMA_LOCK:
        if _LAMA_INIT_DONE:
            return _LAMA_SESSION
        _LAMA_INIT_DONE = True
        model_path = Path(os.environ.get("LAMA_MODEL_PATH", ".cache/lama_fp32.onnx"))
        if not (model_path.exists() and model_path.stat().st_size > 10_000_000):
            return None
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            _LAMA_SESSION = ort.InferenceSession(
                str(model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
        except Exception:
            _LAMA_SESSION = None
        return _LAMA_SESSION


def _inpaint_textured_lama_or_telea(bgr: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Нейросетевой ROI-инпейнтинг LaMa ONNX (512×512 вокруг маски) с фоллбэком на OpenCV Telea."""
    sess = _get_lama_session()
    if sess is None:
        return cv2.inpaint(bgr, mask, 3, cv2.INPAINT_TELEA)

    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    result_rgb = rgb.copy()

    for lbl in range(1, num_labels):
        x0 = int(stats[lbl, cv2.CC_STAT_LEFT])
        y0 = int(stats[lbl, cv2.CC_STAT_TOP])
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        if bw < 2 or bh < 2:
            continue

        comp_mask = np.where(labels == lbl, 255, 0).astype(np.uint8)
        side = min(max(h, w), max(512, int(max(bw, bh) * 2.4)))
        cx = x0 + bw // 2
        cy = y0 + bh // 2
        rx0 = max(0, min(w - side, cx - side // 2)) if w >= side else 0
        ry0 = max(0, min(h - side, cy - side // 2)) if h >= side else 0
        rx1 = min(w, rx0 + side)
        ry1 = min(h, ry0 + side)

        crop_rgb = result_rgb[ry0:ry1, rx0:rx1]
        crop_m = comp_mask[ry0:ry1, rx0:rx1]
        ch, cw = crop_rgb.shape[:2]
        if ch < 8 or cw < 8:
            continue

        dil_m = cv2.dilate(crop_m, np.ones((5, 5), np.uint8), iterations=1)
        in_img = cv2.resize(crop_rgb, (512, 512), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
        in_msk = (cv2.resize(dil_m, (512, 512), interpolation=cv2.INTER_NEAREST) > 127).astype(np.float32)

        img_tensor = np.transpose(in_img, (2, 0, 1))[None, ...]
        msk_tensor = in_msk[None, None, ...]
        inputs = sess.get_inputs()
        pred = sess.run(None, {inputs[0].name: img_tensor, inputs[1].name: msk_tensor})[0][0]
        if pred.max() <= 1.5:
            pred = pred * 255.0
        pred_rgb = np.clip(np.transpose(pred, (1, 2, 0)), 0, 255).astype(np.uint8)
        pred_resized = cv2.resize(pred_rgb, (cw, ch), interpolation=cv2.INTER_CUBIC)

        sel = crop_m > 0
        crop_out = crop_rgb.copy()
        crop_out[sel] = pred_resized[sel]
        result_rgb[ry0:ry1, rx0:rx1] = crop_out

    return cv2.cvtColor(result_rgb, cv2.COLOR_RGB2BGR)


def erase_hits(image: np.ndarray, hits: list[dict]) -> np.ndarray:
    """Стереть надписи. Пиксели вне рамок возвращаются без изменений."""
    if not hits:
        return image
    original = image.copy()
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    out = image.copy()
    mask = np.zeros(gray.shape, np.uint8)
    rects = []
    for hit in hits:
        x0, y0, x1, y1 = tighten(gray, hit)
        if x1 - x0 < 4 or y1 - y0 < 3:
            continue
        if (y1 - y0) > 90 or (x1 - x0) * (y1 - y0) > 0.05 * gray.size:
            continue
        rects.append((x0, y0, x1, y1))
        if _textured(out, x0, y0, x1, y1):
            # Сплошная полоса, не контур букв: тонкая маска оставляет читаемый ореол.
            mask[y0:y1, x0:x1] = 255
        else:
            _gradient_fill(out, x0, y0, x1, y1)
    if mask.max() > 0:
        painted = _inpaint_textured_lama_or_telea(out, mask)
        sel = mask > 0
        out[sel] = painted[sel]
    # Жёсткая гарантия: вне рамок кадр совпадает с исходником, включая рисунок плитки.
    keep = np.ones(gray.shape, np.uint8)
    for x0, y0, x1, y1 in rects:
        keep[y0:y1, x0:x1] = 0
    out[keep == 1] = original[keep == 1]
    return out


def still_has_brand(image: np.ndarray, hits: list[dict]) -> bool:
    height, width = image.shape[:2]
    for hit in hits:
        x0 = max(0, hit["x"] - 20)
        y0 = max(0, hit["y"] - 16)
        x1 = min(width, hit["x"] + hit["w"] + 20)
        y1 = min(height, hit["y"] + hit["h"] + 16)
        crop = image[y0:y1, x0:x1]
        if crop.size == 0:
            continue
        for word in _ocr_crop(crop, (0, 0), psm=6):
            if score_brand(word["text"]) >= ACCEPT_SCORE:
                return True
        # Соседние слова той же строки: «АЛМАЛЫ» + «КЕРАМИК».
        words = _ocr_crop(crop, (0, 0), psm=6)
        for line in _lines(words):
            text = " ".join(w["text"] for w in line)
            if score_brand(text) >= ACCEPT_SCORE:
                return True
    return False


def read_image(path: Path) -> np.ndarray:
    data = np.fromfile(path, dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"не удалось открыть {path}")
    return image


def write_jpeg(path: Path, image: np.ndarray, quality: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError(f"не удалось закодировать {path}")
    path.write_bytes(buf.tobytes())


def thumbnail(image: np.ndarray, longest: int = 560) -> np.ndarray:
    height, width = image.shape[:2]
    scale = min(1.0, longest / max(height, width))
    if scale >= 1:
        return image
    return cv2.resize(image, (int(width * scale), int(height * scale)), interpolation=cv2.INTER_AREA)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download(url: str, cache: Path) -> Path:
    digest = hashlib.sha256(url.encode()).hexdigest()[:24]
    dest = cache / digest
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    last_error = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "almaly-brand-clean/1.0"})
            with urllib.request.urlopen(req, timeout=40) as resp:
                tmp.write_bytes(resp.read())
            tmp.replace(dest)
            return dest
        except Exception as exc:  # noqa: BLE001 — сеть, повторяем
            last_error = exc
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"не скачалось {url}: {last_error}")


def process_file(path: Path) -> dict:
    image = read_image(path)
    words = ocr_words(image)
    hits, unsure = find_brand_hits(words, image.shape[1], image.shape[0])
    hits = [hit for hit in hits if _hit_contrast(image, hit) >= 12]
    hits = extend_hits_along_line(image, hits)
    result = {
        "width": int(image.shape[1]),
        "height": int(image.shape[0]),
        "hits": [{k: h[k] for k in ("text", "score", "conf", "x", "y", "w", "h")} for h in hits],
        "unsure": [{k: h[k] for k in ("text", "score", "conf", "x", "y", "w", "h") if k in h} for h in unsure],
        "changed": False,
    }
    if not hits:
        result["status"] = "uncertain" if unsure else "no_brand"
        result["review"] = bool(unsure)
        return result
    cleaned = erase_hits(image, hits)
    if still_has_brand(cleaned, hits):
        # Второе прохождение: чуть шире, если ореол букв остался.
        wider = []
        for hit in hits:
            grown = dict(hit)
            grown["x"] = max(0, hit["x"] - 6)
            grown["y"] = max(0, hit["y"] - 3)
            grown["w"] = hit["w"] + 12
            grown["h"] = hit["h"] + 6
            wider.append(grown)
        cleaned = erase_hits(image, wider)
        result["widened"] = True
        if still_has_brand(cleaned, hits):
            result["status"] = "uncertain"
            result["review"] = True
            result["note"] = "после стирания OCR всё ещё видит название бренда"
        else:
            result["status"] = "removed"
            result["review"] = max(h["score"] for h in hits) < 92
    else:
        result["status"] = "removed"
        result["review"] = max(h["score"] for h in hits) < 92
    if not np.array_equal(cleaned, image):
        result["changed"] = True
        result["image"] = cleaned
    else:
        result["status"] = "uncertain"
        result["review"] = True
        result["note"] = "рамка нашлась, но пиксели не изменились"
    return result


def _public_path(art: str, filename: str) -> str:
    return f"clean/{art}/{filename}"


def _photo_record(art: str, source: dict, position: int, filename: str, rel: str, blob: bytes, tag: str) -> dict:
    return {
        "id": f"clean-{art}-{position:02d}",
        "position": position,
        "is_cover": position == 1,
        "tag": tag,
        "url": rel,
        "thumb_url": rel if filename.endswith("_t.jpg") else _public_path(art, f"{position:02d}_t.jpg"),
        "sha256": sha256_bytes(blob),
        "size_bytes": len(blob),
        "source_url": source.get("url"),
        "source_sha256": source.get("sha256") or "",
    }


DEALER_DATA_URL = "https://almaliceramicc.github.io/almaly-dealers/data.json"
DEALER_IMG = "https://almaliceramicc.github.io/almaly-dealers/img/{art}/{photo}.jpg"


def load_dealer_tiles(cache: Path) -> dict[str, dict]:
    """Порядок кадров — как в дилерском каталоге. Живой data.json, иначе снимок в кэше."""
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / "dealer-data.json"
    raw = None
    try:
        req = urllib.request.Request(DEALER_DATA_URL, headers={"User-Agent": "almaly-brand-clean/1.0"})
        with urllib.request.urlopen(req, timeout=40) as resp:
            raw = resp.read()
        path.write_bytes(raw)
    except Exception as exc:  # noqa: BLE001 — сеть, берём прошлый снимок
        print(f"дилерский data.json не скачался ({exc}), беру кэш", flush=True)
        if not path.exists():
            raise
        raw = path.read_bytes()
    payload = json.loads(raw)
    tiles = payload.get("tiles") if isinstance(payload, dict) else payload
    return {tile["art"]: tile for tile in tiles}


def _attach_existing_clean(record: dict, out_dir: Path, art: str, photo_id: str) -> bool:
    """Если новый проход бренда не нашёл, не возвращать исходник с надписью."""
    full_name = f"{photo_id}.jpg"
    thumb_name = f"{photo_id}_t.jpg"
    full_path = out_dir / art / full_name
    thumb_path = out_dir / art / thumb_name
    if not full_path.exists() or not thumb_path.exists():
        return False
    blob = full_path.read_bytes()
    record["status"] = "removed"
    record["kept_previous"] = True
    record["output"] = _public_path(art, full_name)
    record["sha256"] = sha256_bytes(blob)
    record["size_bytes"] = len(blob)
    record["thumb"] = _public_path(art, thumb_name)
    note = "повторный проход надпись не подтвердил, оставлен ранее очищенный кадр"
    record["note"] = f"{record['note']}. {note}" if record.get("note") else note
    return True


def _store_clean_image(image: np.ndarray, out_dir: Path, art: str, photo_id: str, record: dict) -> None:
    full_name = f"{photo_id}.jpg"
    thumb_name = f"{photo_id}_t.jpg"
    full_path = out_dir / art / full_name
    write_jpeg(full_path, image, 92)
    write_jpeg(out_dir / art / thumb_name, thumbnail(image), 84)
    blob = full_path.read_bytes()
    record["output"] = _public_path(art, full_name)
    record["sha256"] = sha256_bytes(blob)
    record["size_bytes"] = len(blob)
    record["thumb"] = _public_path(art, thumb_name)


def process_task(task: dict) -> dict:
    """Обработать один кадр. Вызывается и из пула процессов."""
    os.environ["OMP_THREAD_LIMIT"] = "1"
    cv2.setNumThreads(1)
    art = task["art"]
    position = task["position"]
    photo_id = task.get("photo_id") or f"{position:02d}"
    source = task["source"]
    out_dir = Path(task["out_dir"])
    cache = Path(task["cache"])
    detect_only = task["detect_only"]
    record = {
        "art": art,
        "name": task["name"],
        "position": position,
        "photo_id": photo_id,
        "tag": source.get("tag") or ("cover" if position == 1 else "interior"),
        "source_url": source.get("url"),
        "source_path": task.get("source_path") or "",
        "source_sha256": source.get("sha256") or "",
    }
    try:
        local = task.get("source_path") or ""
        path = Path(local) if local and Path(local).is_file() else download(source["url"], cache)
        if detect_only:
            image = read_image(path)
            words = ocr_words(image)
            hits, unsure = find_brand_hits(words, image.shape[1], image.shape[0])
            record.update(
                {
                    "status": "would_remove" if hits else ("uncertain" if unsure else "no_brand"),
                    "hits": hits,
                    "unsure": unsure,
                    "review": (not hits and bool(unsure)) or any(h["score"] < 93 for h in hits),
                }
            )
            return record
        processed = process_file(path)
        hits = processed["hits"]
        record["hits"] = hits
        record["unsure"] = processed["unsure"]
        record["status"] = processed["status"]
        record["detected_status"] = processed["status"]
        record["review"] = bool(processed.get("review"))
        if processed.get("note"):
            record["note"] = processed["note"]
        if processed.get("changed") and processed["status"] in {"removed", "uncertain"}:
            image = processed["image"]
            full_name = f"{photo_id}.jpg"
            thumb_name = f"{photo_id}_t.jpg"
            full_path = out_dir / art / full_name
            thumb_path = out_dir / art / thumb_name
            write_jpeg(full_path, image, 92)
            write_jpeg(thumb_path, thumbnail(image), 84)
            blob = full_path.read_bytes()
            rel = _public_path(art, full_name)
            record["output"] = rel
            record["sha256"] = sha256_bytes(blob)
            record["size_bytes"] = len(blob)
            record["thumb"] = _public_path(art, thumb_name)
        elif task.get("publish"):
            _store_clean_image(read_image(path), out_dir, art, photo_id, record)
        elif task.get("prior_status") == "removed" and _attach_existing_clean(record, out_dir, art, photo_id):
            pass
        else:
            record["output"] = source.get("url")
            record["sha256"] = source.get("sha256") or ""
            record["size_bytes"] = source.get("size_bytes") or 0
            record["thumb"] = source.get("thumb_url") or source.get("url")
            record["reused_source"] = True
            # Кадр прошлого прогона этой ветки мог стереть ложное срабатывание.
            if task.get("prior_status") != "removed":
                for name in (f"{photo_id}.jpg", f"{photo_id}_t.jpg"):
                    stale = out_dir / art / name
                    if stale.exists():
                        stale.unlink()
    except Exception as exc:  # noqa: BLE001 — один кадр не должен ронять весь прогон
        record["status"] = "error"
        record["review"] = True
        record["note"] = str(exc)
        record["hits"] = []
        record["unsure"] = []
    return record


def build_clean_photo(record: dict, source: dict) -> dict:
    position = record["position"]
    photo = {
        "id": f"clean-{record['art']}-{record.get('photo_id') or f'{position:02d}'}",
        "position": position,
        "is_cover": position == 1,
        "tag": record.get("tag") or source.get("tag") or "interior",
        "url": record.get("output") or source.get("url"),
        "thumb_url": record.get("thumb") or source.get("thumb_url") or source.get("url"),
        "sha256": record.get("sha256") or source.get("sha256") or "",
        "size_bytes": int(record.get("size_bytes") or source.get("size_bytes") or 0),
    }
    return photo


def summarize(records: list[dict]) -> dict:
    def count(status: str) -> int:
        return sum(1 for r in records if r.get("status") == status)

    return {
        "images": len(records),
        "removed": count("removed") + count("would_remove"),
        "no_brand": count("no_brand"),
        "uncertain": count("uncertain"),
        "errors": count("error"),
        "needs_review": sum(1 for r in records if r.get("review")),
        "models": len({r["art"] for r in records}),
    }


def write_report(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Отчёт: удаление названия бренда из потока B",
        "",
        payload["summary_ru"],
        "",
    ]
    missed = payload.get("previously_missed") or []
    lines.append(f"Ранее пропущены, теперь стёрты: {len(missed)}.")
    if missed:
        lines.append("")
        for rec in missed:
            found = "; ".join(f"{h['text']} ({h['score']})" for h in rec.get("hits") or []) or "—"
            lines.append(
                f"- {rec['art']} {rec.get('name','')} кадр {rec['position']:02d}: "
                f"было «{rec.get('previous_status')}», теперь стёрто ({found})"
            )
    unsure = payload.get("still_uncertain") or []
    lines.append("")
    lines.append(f"Всё ещё неуверенно, не стёрто: {len(unsure)}.")
    if unsure:
        lines.append("")
        for rec in unsure:
            found = "; ".join(f"{h['text']} ({h['score']})" for h in rec.get("unsure") or rec.get("hits") or []) or "—"
            lines.append(f"- {rec['art']} {rec.get('name','')} кадр {rec['position']:02d}: {found}. {rec.get('note') or ''}")
    order = payload.get("order_check") or {}
    if order:
        lines.append("")
        lines.append(
            f"Порядок потока B против каталога дилера: в этом проходе моделей {order.get('checked_now', order.get('models', 0))}, "
            f"расхождений {order.get('mismatches', 0)}."
        )
    lines.extend(
        [
            "",
            "| Артикул | Кадр | Статус | Что нашёл OCR | Проверка |",
            "|---|---|---|---|---|",
        ]
    )
    status_ru = {
        "removed": "стёрто",
        "would_remove": "будет стёрто",
        "no_brand": "бренда нет",
        "uncertain": "нужна проверка",
        "error": "ошибка",
    }
    for rec in payload["images"]:
        if rec.get("status") == "no_brand" and not rec.get("review"):
            continue
        found = "; ".join(f"{h['text']} ({h['score']})" for h in rec.get("hits") or [])
        if not found:
            found = "; ".join(f"{h['text']} ({h['score']})?" for h in rec.get("unsure") or []) or "—"
        review = "да" if rec.get("review") else "нет"
        note = rec.get("note") or ""
        if note:
            review = f"{review}. {note}"
        lines.append(
            f"| {rec['art']} | {rec['position']:02d} {rec.get('tag','')} | {status_ru.get(rec.get('status'), rec.get('status'))} | {found} | {review} |"
        )
    path.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def save_examples(records: list[dict], cache: Path, dest: Path, arts: list[str]) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    saved = []
    by_art: dict[str, list[dict]] = {}
    for rec in records:
        if rec["art"] in arts and rec.get("status") in {"removed", "uncertain", "would_remove"}:
            by_art.setdefault(rec["art"], []).append(rec)
    for art, group in by_art.items():
        group.sort(key=lambda r: r["position"])
        picked = []
        seen = set()

        def take(rec: dict) -> None:
            if rec["position"] in seen:
                return
            has_local = bool(rec.get("source_path")) and Path(rec["source_path"]).is_file()
            if not rec.get("source_url") and not has_local:
                return
            if not rec.get("output") or str(rec.get("output")).startswith("http"):
                return
            seen.add(rec["position"])
            picked.append(rec)

        for rec in group:
            if rec.get("previous_status") in {"no_brand", "uncertain"} and rec.get("detected_status") == "removed":
                take(rec)
        for rec in group:
            if rec["position"] in {1, 7}:
                take(rec)
        for rec in group[:2]:
            take(rec)
        for rec in picked[:6]:
            local_source = rec.get("source_path") or ""
            if local_source and Path(local_source).is_file():
                src = read_image(Path(local_source))
            elif rec.get("source_url"):
                src = read_image(download(rec["source_url"], cache))
            else:
                continue
            rel = rec.get("output")
            if rel and not str(rel).startswith("http"):
                after = read_image(ROOT / rel)
            else:
                continue
            # Уменьшенная пара «до | после» целиком и кроп первой надписи.
            scale = 720 / src.shape[0]
            pair = np.concatenate(
                [
                    cv2.resize(src, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA),
                    cv2.resize(after, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA),
                ],
                axis=1,
            )
            full = dest / f"{art}_{rec['position']:02d}_before-after.jpg"
            write_jpeg(full, pair, 86)
            saved.append(full)
            if rec.get("hits"):
                hit = rec["hits"][0]
                pad = 36
                y0 = max(0, hit["y"] - pad)
                y1 = min(src.shape[0], hit["y"] + hit["h"] + pad)
                x0 = max(0, hit["x"] - pad)
                x1 = min(src.shape[1], hit["x"] + hit["w"] + pad)
                crop = np.concatenate([src[y0:y1, x0:x1], after[y0:y1, x0:x1]], axis=1)
                crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
                crop_path = dest / f"{art}_{rec['position']:02d}_crop.jpg"
                write_jpeg(crop_path, crop, 90)
                saved.append(crop_path)
    return saved


def merge_report(
    previous: dict, fresh: list[dict], wanted: set[str]
) -> tuple[list[dict], list[dict], list[dict]]:
    """Оставить в общем отчёте кадры других артикулов."""
    kept = [image for image in previous.get("images") or [] if image.get("art") not in wanted]
    images = kept + fresh
    images.sort(key=lambda rec: (rec["art"], rec["position"]))
    missed = [rec for rec in previous.get("previously_missed") or [] if rec.get("art") not in wanted]
    unsure = [rec for rec in previous.get("still_uncertain") or [] if rec.get("art") not in wanted]
    return images, missed, unsure


def order_like_dealer(photos: list[dict], dealer_ids: list[str]) -> list[dict]:
    """Кадры с id из каталога дилера идут в его порядке, остальные остаются в конце."""
    rank = {str(photo_id): index for index, photo_id in enumerate(dealer_ids)}
    decorated = []
    for index, photo in enumerate(photos):
        photo_id = str(photo.get("photo_id") or "")
        if photo_id in rank:
            decorated.append((0, rank[photo_id], index, photo))
        else:
            decorated.append((1, index, 0, photo))
    decorated.sort()
    return [item[3] for item in decorated]


def safe_photo_id(value: object, fallback: int) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", text):
        return text
    return f"{fallback:02d}"


def _stem_from_url(url: str) -> str:
    name = url.split("?", 1)[0].rstrip("/").split("/")[-1]
    return name.replace("_t.jpg", "").replace(".jpg", "")


def inbox_manifest(art: str) -> dict | None:
    path = ROOT / "inbox" / art / "manifest.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def _local_under_root(rel: str) -> Path | None:
    if not rel:
        return None
    candidate = (ROOT / rel.split("?", 1)[0].lstrip("./")).resolve()
    if not candidate.is_relative_to(ROOT.resolve()) or not candidate.is_file():
        return None
    return candidate


def ensure_model(catalog: dict, art: str, manifest: dict | None) -> dict:
    for model in catalog.get("models") or []:
        if model.get("art") == art:
            return model
    manifest = manifest or {}
    model = {
        "art": art,
        "name": manifest.get("name") or art,
        "format": manifest.get("format") or "",
        "surface": manifest.get("surface") or "",
        "packing": manifest.get("packing") or "",
        "pallet": manifest.get("pallet") or "",
        "is_new": True,
        "branded_photos": [],
        "clean_photos": [],
    }
    catalog.setdefault("models", []).append(model)
    return model


def _make_task(
    art: str,
    name: str,
    index: int,
    photo_id: str,
    source: dict,
    source_path: str,
    publish: bool,
    args: argparse.Namespace,
    prior: dict[tuple[str, int], str],
) -> dict:
    return {
        "art": art,
        "name": name,
        "position": index,
        "photo_id": photo_id,
        "source": source,
        "source_path": source_path,
        "publish": publish,
        "out_dir": str(args.out_dir),
        "cache": str(args.cache),
        "detect_only": args.detect_only,
        "prior_status": prior.get((art, index)),
    }


def _items_from_manifest(manifest: dict) -> list[dict]:
    items = []
    for raw in manifest.get("photos") or []:
        if not isinstance(raw, dict):
            continue
        url = str(raw.get("url") or "")
        rel = str(raw.get("file") or "")
        if not rel and (url.startswith("clean/") or url.startswith("./clean/")):
            rel = url
        local = _local_under_root(rel)
        https = url if url.startswith("https://") else ""
        if not https and not local:
            continue
        items.append(
            {
                "photo_id": safe_photo_id(
                    raw.get("photo_id") or _stem_from_url(https or rel),
                    len(items) + 1,
                ),
                "url": https,
                "local": str(local) if local else "",
                "tag": str(raw.get("tag") or ""),
            }
        )
    return items


def tasks_for_model(
    model: dict,
    dealer: dict[str, dict],
    args: argparse.Namespace,
    prior: dict[tuple[str, int], str],
) -> tuple[list[dict], list[str], bool]:
    """Вернуть задачи, порядок id и признак «это повтор раздела Без логотипа»."""
    art = model["art"]
    manifest = inbox_manifest(art)
    tile = dealer.get(art) or {}
    dealer_ids = [str(photo) for photo in (tile.get("photos") or [])]
    name = model.get("name") or (manifest or {}).get("name") or tile.get("name") or ""
    if manifest:
        items = order_like_dealer(_items_from_manifest(manifest), dealer_ids)
        tasks = []
        ids = []
        seen_ids: set[str] = set()
        for index, item in enumerate(items, start=1):
            photo_id = item["photo_id"]
            if photo_id in seen_ids:
                photo_id = safe_photo_id(f"{photo_id}-{index}", index)
            seen_ids.add(photo_id)
            ids.append(photo_id)
            source = {
                "url": item["url"],
                "thumb_url": item["url"],
                "tag": item["tag"] or ("cover" if index == 1 else "interior"),
                "sha256": "",
                "size_bytes": 0,
            }
            tasks.append(
                _make_task(art, name, index, photo_id, source, item["local"], True, args, prior)
            )
        return tasks, ids, True
    if not dealer_ids:
        return [], [], False
    branded_by_id = {}
    for photo in model.get("branded_photos") or []:
        stem = _stem_from_url(photo.get("url") or "")
        if stem:
            branded_by_id[stem] = photo
    tasks = []
    for index, photo_id in enumerate(dealer_ids, start=1):
        known = branded_by_id.get(photo_id) or {}
        url = DEALER_IMG.format(art=art, photo=photo_id)
        source = {
            "url": url,
            "thumb_url": DEALER_IMG.format(art=art, photo=f"{photo_id}_t"),
            "tag": known.get("tag") or ("cover" if index == 1 else "interior"),
            "sha256": known.get("sha256") or "",
            "size_bytes": known.get("size_bytes") or 0,
        }
        tasks.append(_make_task(art, name, index, photo_id, source, "", False, args, prior))
    return tasks, dealer_ids, False


def main() -> int:
    parser = argparse.ArgumentParser(description="Стереть название Алмалы/Almaly с кадров потока A и собрать поток B")
    parser.add_argument("--catalog", type=Path, default=ROOT / "seed-catalog.json")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "clean")
    parser.add_argument("--report", type=Path, default=ROOT / "reports" / "brand-removal.json")
    parser.add_argument(
        "--prior",
        type=Path,
        default=None,
        help="Прошлый отчёт для списка «раньше пропущено». По умолчанию --report.",
    )
    parser.add_argument("--arts", default="", help="Список артикулов через запятую. Пусто — все модели.")
    parser.add_argument("--workers", type=int, default=max(1, min(4, os.cpu_count() or 2)))
    parser.add_argument("--detect-only", action="store_true", help="Только отчёт OCR, файлы и каталог не менять")
    parser.add_argument("--examples", default="VHFZ612810,VHP600000,VHP612038,VHF612133", help="Артикулы для пар до/после")
    parser.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir()) / "almaly-brand-cache")
    args = parser.parse_args()

    if args.arts and not re.fullmatch(r"[A-Za-z0-9, _\-]+", args.arts):
        print("некорректный список артикулов", file=sys.stderr)
        return 2
    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    dealer = load_dealer_tiles(args.cache)
    wanted = {a.strip().upper() for a in args.arts.split(",") if a.strip()}
    prior: dict[tuple[str, int], str] = {}
    prior_path = args.prior or (ROOT / "reports" / "brand-round1-status.json")
    if not prior_path.exists():
        prior_path = args.report
    if prior_path.exists():
        old = json.loads(prior_path.read_text(encoding="utf-8"))
        if isinstance(old, dict) and "images" in old:
            for image in old.get("images") or []:
                prior[(image["art"], int(image["position"]))] = image.get("status") or ""
        elif isinstance(old, dict):
            for art, positions in old.items():
                if not isinstance(positions, dict):
                    continue
                for position, status in positions.items():
                    prior[(art, int(position))] = status or ""
    inbox_root = ROOT / "inbox"
    if inbox_root.is_dir():
        for child in inbox_root.iterdir():
            if (child / "manifest.json").is_file() and (not wanted or child.name in wanted):
                ensure_model(catalog, child.name, inbox_manifest(child.name))
    tasks = []
    order_plan: dict[str, list[str]] = {}
    manifest_arts: set[str] = set()
    for model in catalog.get("models") or []:
        art = model["art"]
        if wanted and art not in wanted:
            continue
        model_tasks, photo_ids, from_section = tasks_for_model(model, dealer, args, prior)
        if from_section and not model_tasks and art in wanted:
            print(f"{art}: в разделе «Без логотипа» нет кадров, которые можно прочитать", file=sys.stderr)
            return 1
        if not model_tasks and not photo_ids:
            if art in wanted and art not in dealer and not inbox_manifest(art):
                print(f"{art}: нет в каталоге дилера и нет кадров для повторной очистки", file=sys.stderr)
                return 1
            continue
        if from_section:
            manifest_arts.add(art)
        order_plan[art] = photo_ids
        tasks.extend(model_tasks)
    if not tasks and any(order_plan.values()):
        print("Нет кадров для очистки", file=sys.stderr)
        return 1

    started = time.time()
    records: list[dict] = []
    workers = 1 if len(tasks) < 3 else args.workers
    print(f"Кадров: {len(tasks)}, процессов: {workers}", flush=True)
    if workers == 1:
        for i, task in enumerate(tasks, 1):
            records.append(process_task(task))
            if i % 10 == 0 or i == len(tasks):
                print(f"  {i}/{len(tasks)}", flush=True)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(process_task, task) for task in tasks]
            done = 0
            for future in as_completed(futures):
                records.append(future.result())
                done += 1
                if done % 20 == 0 or done == len(tasks):
                    print(f"  {done}/{len(tasks)}", flush=True)
    records.sort(key=lambda r: (r["art"], r["position"]))

    for rec in records:
        rec["previous_status"] = prior.get((rec["art"], rec["position"]))
    previously_missed = [
        rec
        for rec in records
        if rec.get("previous_status") in {"no_brand", "uncertain"} and rec.get("detected_status") == "removed"
    ]
    still_uncertain = [
        rec
        for rec in records
        if rec.get("detected_status") == "uncertain" and not rec.get("kept_previous")
    ]
    added = [
        rec
        for rec in records
        if rec.get("previous_status") is None and rec.get("status") != "error"
    ]

    if not args.detect_only:
        by_key = {(r["art"], r["position"]): r for r in records}
        mismatches = []
        for model in catalog.get("models") or []:
            art = model["art"]
            if wanted and art not in wanted:
                continue
            if art not in order_plan:
                continue
            photos = order_plan[art]
            clean = []
            for index, photo_id in enumerate(photos, start=1):
                rec = by_key.get((art, index))
                if rec is None or rec.get("status") == "error" or not rec.get("output"):
                    mismatches.append(f"{art}#{photo_id}: нет кадра")
                    continue
                clean.append(build_clean_photo(rec, rec.get("source") or {}))
            if len(clean) != len(photos):
                mismatches.append(f"{art}: в потоке B {len(clean)} из {len(photos)}")
            model["clean_photos"] = clean
        if mismatches:
            print("Порядок потока B не совпал с каталогом дилера:", file=sys.stderr)
            for item in mismatches:
                print(f"  {item}", file=sys.stderr)
            return 1
        catalog["brand_clean_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        args.catalog.write_text(
            json.dumps(catalog, ensure_ascii=False, separators=(", ", ": ")) + "\n",
            encoding="utf-8",
        )
    else:
        mismatches = []

    fresh_records = records
    if wanted and args.report.exists():
        previous_report = json.loads(args.report.read_text(encoding="utf-8"))
        records, old_missed, old_unsure = merge_report(previous_report, fresh_records, wanted)
        previously_missed = old_missed + previously_missed
        still_uncertain = old_unsure + still_uncertain
    summary = summarize(records)
    summary["detected_now"] = sum(1 for r in fresh_records if r.get("detected_status") == "removed")
    summary["kept_previous"] = sum(1 for r in fresh_records if r.get("kept_previous"))
    summary["previously_missed"] = len(previously_missed)
    summary["still_uncertain"] = len(still_uncertain)
    summary["added_from_dealer"] = len(added)
    summary_ru = (
        f"Моделей: {summary['models']}. Кадров по каталогу дилера: {summary['images']}. "
        f"В потоке B без названия бренда: {summary['removed']}. "
        f"Из них заново найдено и стёрто в этом проходе: {summary['detected_now']}, "
        f"оставлен прошлый очищенный кадр: {summary['kept_previous']}. "
        f"Надписи не было: {summary['no_brand']}. "
        f"Ранее пропущены и теперь стёрты: {summary['previously_missed']}. "
        f"Новые кадры каталога дилера: {summary['added_from_dealer']}. "
        f"Всё ещё неуверенно и не стёрто: {summary['still_uncertain']}. "
        f"Нужна ручная проверка: {summary['needs_review']}. "
        f"Ошибок скачивания/OCR: {summary['errors']}."
    )
    payload = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "pipeline": "tesseract rus+eng, весь кадр, контраст и инверсия, порядок data.json дилера",
        "summary": summary,
        "summary_ru": summary_ru,
        "previously_missed": previously_missed,
        "still_uncertain": still_uncertain,
        "order_check": {
            "models": len(order_plan),
            "checked_now": len(order_plan),
            "mismatches": len(mismatches),
            "dealer": "https://almaliceramicc.github.io/almaly-dealers/data.json",
        },
        "images": records,
    }
    # В отчёт не кладём массивы пикселей — их там нет. На всякий случай уберём несериализуемое.
    for rec in records:
        rec.pop("image", None)
    write_report(args.report, payload)
    print(summary_ru, flush=True)
    print(f"Отчёт: {args.report} ({time.time() - started:.0f} с)", flush=True)

    if not args.detect_only:
        try:
            example_arts = [a.strip() for a in args.examples.split(",") if a.strip()]
            if wanted:
                example_arts = [art for art in example_arts if art in wanted] or sorted(wanted)
            saved = save_examples(fresh_records, args.cache, ROOT / "reports" / "examples", example_arts)
            for path in saved:
                print(f"пример: {path.relative_to(ROOT)}", flush=True)
        except Exception as exc:  # noqa: BLE001 — отчёт уже записан, примеры не должны отменять очистку
            print(f"Примеры до/после не собраны: {exc}", file=sys.stderr)
        for art in manifest_arts:
            folder = ROOT / "inbox" / art
            if folder.exists():
                shutil.rmtree(folder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
