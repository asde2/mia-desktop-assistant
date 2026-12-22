"""Мия 4.1: гардероб и дружба.

Очки дружбы копятся за разговоры, занятия и поглаживания и никогда не сгорают:
отсутствие не наказывается. За очки открываются наряды. Под случай Мия
переодевается сама (сон, урок, танец, Новый год), если он не выбрал наряд.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import date
from pathlib import Path
from typing import Any

from ..config import CONFIG_DIR
from ..voice.normalize import plural

log = logging.getLogger("wardrobe")

PATH = CONFIG_DIR / "wardrobe.json"
# ключ: (как называет, корни для узнавания, место, цена в очках; None — особое условие)
ITEMS: dict[str, tuple[str, tuple[str, ...], str, int | None]] = {
    "flower": ("цветок", ("цвет",), "head", 0),
    "bow": ("бантик", ("бант",), "head", 0),
    "glasses": ("очки", ("очки", "очках"), "face", 0),
    "santa": ("шапка Санты", ("сант", "новогодн", "красную шап", "деда мороза"), "head", 0),
    "nightcap": ("ночной колпак", ("колпак",), "head", 0),
    "scarf": ("шарф", ("шарф",), "neck", 20),
    "headphones": ("наушники", ("наушник",), "head", 45),
    "wizard": ("шляпа волшебницы", ("волшебн", "ведьм", "шляп"), "head", 80),
    "crown": ("корона", ("корон",), "head", 140),
    "gradcap": ("шапка выпускницы", ("выпускн", "конфедератк", "академическ"), "head", None),
}
LEVELS = ((0, "знакомые"), (20, "приятели"), (45, "друзья"), (80, "близкие друзья"), (140, "команда мечты"))
_DAILY_CAP = {"talk": 15, "pet": 5, "lesson": 15, "day": 5}
_PUT_ON = re.compile(r"\b(?:надень|одень|примерь|носи|переоденься в)\b")
_TAKE_OFF = re.compile(r"\b(?:сними|убери|снимай)\b")
_LIST = re.compile(r"^(?:что (?:у тебя )?(?:есть )?в гардеробе|покажи гардероб|(?:твой |открой )?гардероб|какие у тебя (?:есть )?наряды|что ты можешь надеть)$")
_LEVEL = re.compile(r"^(?:какой у нас )?уровень дружбы$|^как(?:ая)? у нас (?:с тобой )?дружба$|^мы друзья$|^сколько у нас очков(?: дружбы)?$")
_AUTO = re.compile(r"^(?:переоденься|одевайся сама|выбери (?:наряд )?сама|одевайся как хочешь)$")
_ALL = re.compile(r"\b(?:все|всё|наряд|одежду|аксессуар\w*)\b")


def _norm(text: str) -> str:
    text = re.sub(r"[^\w\s]+", " ", str(text or "").casefold().replace("ё", "е"))
    return " ".join(re.sub(r"\b(?:мия|миа|пожалуйста)\b", " ", text).split())


def season_item(today: date) -> str | None:
    return "santa" if (today.month, today.day) >= (12, 15) or (today.month, today.day) <= (1, 14) else None


class Wardrobe:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or PATH)
        self._lock = threading.RLock()
        self.data: dict[str, Any] = {"points": 0, "special": [], "wear": None, "day": "", "today": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data["points"] = max(0, int(raw.get("points") or 0))
                self.data["special"] = [n for n in raw.get("special") or [] if n in ITEMS]
                wear = raw.get("wear")
                self.data["wear"] = [n for n in wear if n in ITEMS] if isinstance(wear, list) else None
                self.data["day"] = str(raw.get("day") or "")
                today = raw.get("today")
                self.data["today"] = today if isinstance(today, dict) else {}
        except FileNotFoundError:
            pass
        except Exception:
            log.warning("cannot read wardrobe, starting fresh")

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            log.warning("cannot save wardrobe")

    def owned(self, name: str) -> bool:
        price = ITEMS[name][3]
        return name in self.data["special"] or (price is not None and self.data["points"] >= price)

    def level(self) -> str:
        return [title for need, title in LEVELS if self.data["points"] >= need][-1]

    def earn(self, kind: str, amount: int = 1, today: date | None = None) -> list[str]:
        """Начислить очки; вернуть ключи только что открытых нарядов."""
        stamp = (today or date.today()).isoformat()
        with self._lock:
            if self.data["day"] != stamp:
                self.data["day"], self.data["today"] = stamp, {}
            used = int(self.data["today"].get(kind, 0))
            amount = max(0, min(amount, _DAILY_CAP.get(kind, 0) - used))
            if not amount:
                return []
            before = {name for name in ITEMS if self.owned(name)}
            self.data["today"][kind] = used + amount
            self.data["points"] += amount
            self._save()
            return [name for name in ITEMS if self.owned(name) and name not in before]

    def grant(self, name: str) -> bool:
        with self._lock:
            if self.owned(name):
                return False
            self.data["special"].append(name)
            self._save()
            return True

    def outfit(self, occasion: str = "", today: date | None = None) -> str:
        """Что сейчас надето, через запятую. ``occasion``: sleep, study, dance."""
        with self._lock:
            chosen = self.data["wear"]
            wear = list(chosen) if chosen is not None else [n for n in (season_item(today or date.today()),) if n]
        extra = {"sleep": "nightcap", "study": "glasses", "dance": "headphones"}.get(occasion)
        if extra and (extra != "headphones" or self.owned(extra)):
            slot = ITEMS[extra][2]
            wear = [n for n in wear if ITEMS[n][2] != slot] + [extra]
        return ",".join(wear)

    def handle(self, text: str) -> str | None:
        norm = _norm(text)
        if _LIST.match(norm):
            have = [ITEMS[n][0] for n in ITEMS if self.owned(n)]
            locked = [(ITEMS[n][3], ITEMS[n][0]) for n in ITEMS if not self.owned(n) and ITEMS[n][3] is not None]
            answer = "В гардеробе: " + ", ".join(have) + "."
            if locked:
                need, name = min(locked)
                left = need - self.data["points"]
                answer += f" Дальше откроется {name}, осталось {left} {plural(left, ('очко', 'очка', 'очков'))}."
            if not self.owned("gradcap"):
                answer += " А шапку выпускницы я надену, когда ты сдашь мне экзамен на пятёрку."
            return answer
        if _LEVEL.match(norm):
            points = self.data["points"]
            return f"Мы с тобой {self.level()}: {points} {plural(points, ('очко', 'очка', 'очков'))} дружбы. И они не сгорают."
        if _AUTO.match(norm):
            with self._lock:
                self.data["wear"] = None
                self._save()
            return "Хао, буду одеваться сама, под настроение и случай."
        off, on = bool(_TAKE_OFF.search(norm)), bool(_PUT_ON.search(norm))
        if not (off or on):
            return None
        found = [n for n, (_t, roots, _s, _p) in ITEMS.items() if any(re.search(rf"\b{r}", norm) for r in roots)]
        if not found and re.search(r"\bшапк", norm):
            found = [n for n in ("santa",) if on] or [n for n in self.outfit().split(",") if n and ITEMS[n][2] == "head"]
        with self._lock:
            current = [n for n in self.outfit().split(",") if n]
            if off and not on:
                if not found and not _ALL.search(norm):
                    return None
                self.data["wear"] = [n for n in current if found and n not in found]
                self._save()
                return "Готово, сняла."
            if not found:
                return None
            ready = [n for n in found if self.owned(n)]
            if not ready:
                name = found[0]
                price = ITEMS[name][3]
                if price is None:
                    return "Шапку выпускницы надо заслужить: сдай мне экзамен на пятёрку."
                left = price - self.data["points"]
                return (f"Ой, {ITEMS[name][0]} пока закрыта на ключик. Ещё {left} "
                        f"{plural(left, ('очко', 'очка', 'очков'))} дружбы, и примерю.")
            for name in ready:
                current = [n for n in current if ITEMS[n][2] != ITEMS[name][2]] + [name]
            self.data["wear"] = current
            self._save()
        return "Смотри! Мне идёт?"


__all__ = ["Wardrobe", "ITEMS", "LEVELS", "season_item"]
