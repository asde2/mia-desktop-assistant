"""Мия 4.2: краска для волос, платья и глаз и ручной китёнок."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

from ..config import CONFIG_DIR

log = logging.getLogger("looks")

PATH = CONFIG_DIR / "looks.json"
WHALE_NAME = "Пузырик"
# Ключи совпадают с таблицами HAIR/DRESS/EYES в assets/chan3d_pet/outfits.js.
COLORS: tuple[tuple[str, str], ...] = (
    ("pink", r"розов\w*"), ("lilac", r"сирен\w*|фиолетов\w*|лилов\w*|пурпурн\w*"), ("mint", r"мятн\w*|бирюзов\w*"),
    ("red", r"красн\w*|рубинов\w*|ал(?:ый|ая|ое|ые|ого|ую)"), ("blonde", r"блонд\w*|светл\w*|желт\w*|золот\w*"),
    ("silver", r"бел(?:ый|ая|ое|ые|ую|ого|ым|ыми)|серебр\w*|сед\w*|пепельн\w*"), ("black", r"черн\w*"),
    ("green", r"зелен\w*"), ("orange", r"рыж\w*|оранжев\w*"), ("", r"син\w*|голуб\w*|родн\w*|обычн\w*|сво[йюеи]\w*"),
)
PARTS = (("hair", r"волос\w*|прическ\w*"), ("dress", r"плать\w*|наряд\w*"), ("eyes", r"глаз\w*"))
_ACT = re.compile(r"\b(?:покрась|перекрась|покрасься|перекрасься|сделай|смени|поменяй|хочу|надень|одень|пусть будут|пусть будет|верни)\b")
_RESET = re.compile(r"^(?:верни (?:свои |обычные |родные |прежние )?(?:цвета|цвет|краски|как было)|смой краску|стань как раньше)$")
_KIT = r"(?:кит[её]н\w*|кит(?:а|у|ом)?\b|кить?к\w*)"


def _norm(text: str) -> str:
    text = re.sub(r"[^\w\s]+", " ", str(text or "").casefold().replace("ё", "е"))
    return " ".join(re.sub(r"\b(?:мия|миа|пожалуйста)\b", " ", text).split())


class Looks:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or PATH)
        self._lock = threading.RLock()
        self.data: dict[str, Any] = {"dye": {}, "whale": True, "name": WHALE_NAME}
        keys = {key for key, _ in COLORS if key}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                dye = raw.get("dye")
                if isinstance(dye, dict):
                    self.data["dye"] = {p: dye[p] for p, _ in PARTS if dye.get(p) in keys}
                self.data["whale"] = bool(raw.get("whale", True))
                self.data["name"] = str(raw.get("name") or WHALE_NAME)[:24]
        except FileNotFoundError:
            pass
        except Exception:
            log.warning("cannot read looks, starting fresh")

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            log.warning("cannot save looks")

    def dye(self) -> str:
        """«hair-pink,eyes-green» для страницы с моделью."""
        with self._lock:
            return ",".join(f"{part}-{color}" for part, color in self.data["dye"].items())

    def context(self) -> str:
        if not self.data["whale"]:
            return ""
        return f"Рядом с тобой живёт ручной летающий китёнок по имени {self.data['name']}. Вспоминай о нём изредка и к слову."

    def handle(self, text: str) -> tuple[str, str] | None:
        """(ответ, трюк китёнка) или None."""
        norm = _norm(text)
        if _RESET.match(norm):
            with self._lock:
                self.data["dye"] = {}
                self._save()
            return "Снова синяя, как море. Родное всё-таки роднее.", ""
        whale = self._whale(norm, str(text))
        if whale is not None:
            return whale
        parts = [part for part, pattern in PARTS if re.search(rf"\b(?:{pattern})\b", norm)]
        if not parts:
            return None
        # У каждой части берём ближайший цвет: «волосы розовые, а глаза зелёные».
        found: dict[str, str] = {}
        colors = [(m.start(), key) for key, pattern in COLORS for m in re.finditer(rf"\b(?:{pattern})\b", norm)]
        if not colors or not (_ACT.search(norm) or len(norm.split()) <= 3):
            return None
        if re.search(r"\b(?:почему|какие|какого|зачем|нравятся|люблю|что|чьи|мои|моя|мне|мо[йе])\b", norm):
            return None
        for part, pattern in PARTS:
            place = re.search(rf"\b(?:{pattern})\b", norm)
            if place:
                found[part] = min(colors, key=lambda c: abs(c[0] - place.start()))[1]
        with self._lock:
            for part, color in found.items():
                if color:
                    self.data["dye"][part] = color
                else:
                    self.data["dye"].pop(part, None)
            self._save()
        return "Готово! Ну как, узнаёшь меня?", "flip"

    def _whale(self, norm: str, original: str) -> tuple[str, str] | None:
        name = _norm(self.data["name"])
        who = rf"(?:{_KIT}|{re.escape(name)}\w*)"
        called = re.match(rf"^(?:назови|переименуй) {_KIT} (?:в )?(.+)$", norm)
        if called:
            size = len(called.group(1).split())
            words = re.findall(r"[^\W_]+(?:-[^\W_]+)*", original)[-size:]
            fresh = " ".join(words)[:24].strip()
            with self._lock:
                self.data["name"], self.data["whale"] = fresh[:1].upper() + fresh[1:], True
                self._save()
            return f"Теперь его зовут {self.data['name']}. Кажется, ему нравится!", "flip"
        if re.match(rf"^(?:убери|спрячь|прогони) {who}$", norm):
            with self._lock:
                self.data["whale"] = False
                self._save()
            return f"{self.data['name']} уплыл отдыхать. Позовёшь, вернётся.", ""
        if re.match(rf"^(?:позови|верни|покажи|где) {who}$", norm):
            with self._lock:
                self.data["whale"] = True
                self._save()
            return f"{self.data['name']}, плыви сюда!", "flip"
        if not self.data["whale"]:
            return None
        if re.match(rf"^(?:покорми|накорми) {who}$", norm):
            return f"{self.data['name']} слопал рачка и просит ещё. Обжора!", "flip"
        if re.match(rf"^(?:погладь|обними|поиграй с) {who}$", norm) or norm == f"{name} сальто" or re.match(rf"^{who} (?:сделай )?(?:трюк|сальто)$", norm):
            return f"Смотри, как {self.data['name']} кувыркается!", "flip"
        if re.match(rf"^как зовут (?:твоего )?{_KIT}$", norm):
            return f"Его зовут {self.data['name']}. Можешь переименовать: скажи «назови китёнка», и имя.", "flip"
        return None


__all__ = ["Looks", "COLORS"]
