"""Мия 4.0: память о твоей жизни и её собственная жизнь.

* После разговора модель тихо выписывает факты о пользователе и события с датой
  («завтра экзамен»). Когда событие прошло, Мия сама спрашивает, как всё было.
* Раз в день появляется её собственный маленький сюжет: чем она занята утром, днём,
  вечером и ночью. Он продолжает прошлые дни, поэтому ей есть что рассказать.

Всё лежит в ``config/life.json``. Пароли, номера и коды отсекаются.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

from ..config import CONFIG_DIR
from . import mind

log = logging.getLogger("life")

LIFE_PATH = CONFIG_DIR / "life.json"
MAX_FACTS = 60
MAX_EVENTS = 30
_SECRET = re.compile(r"\d{5,}|парол|пин.?код|cvv|паспорт|номер карт|ключ api|api.?key|sk-", re.IGNORECASE)
_TIME_HINT = re.compile(
    r"\b(?:завтра|послезавтра|сегодня|вечером|утром|ночью|на (?:этой|следующей) неделе|через \w+|"
    r"в (?:понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)|\d{1,2} (?:января|февраля|марта|"
    r"апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)|экзамен\w*|зач[её]т\w*|собеседован\w*|"
    r"дедлайн\w*|защит\w+|поезд\w+|лечу|еду|встреч\w+|свидани\w+)\b", re.IGNORECASE)
_PART_HOURS = (("ночь", 0), ("утро", 6), ("день", 12), ("вечер", 18))


def has_event_hint(text: str) -> bool:
    return bool(_TIME_HINT.search(str(text or "")))


def parse_json(raw: str) -> Any:
    """Достать JSON из ответа модели, даже если вокруг есть текст."""
    text = str(raw or "")
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        return None
    start = min(starts)
    end = text.rfind("}" if text[start] == "{" else "]")
    try:
        return json.loads(text[start : end + 1])
    except ValueError:
        return None


def _norm(text: str) -> str:
    return " ".join(re.findall(r"\w+", str(text).casefold().replace("ё", "е")))


def _stems(text: str) -> set[str]:
    return {word[:5] for word in _norm(text).split() if len(word) > 3}


class Life:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or LIFE_PATH)
        self._lock = threading.RLock()
        self.data: dict[str, Any] = {"facts": [], "events": [], "story": {}, "story_log": [], "last_seen": 0.0}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key, default in list(self.data.items()):
                    if isinstance(raw.get(key), (type(default), int) if key == "last_seen" else type(default)):
                        self.data[key] = raw[key]
        except FileNotFoundError:
            pass
        except Exception:
            log.warning("cannot read life notes, starting fresh")
        self.data["facts"] = [f for f in self.data["facts"] if isinstance(f, str)]
        self.data["events"] = [e for e in self.data["events"]
                               if isinstance(e, dict) and isinstance(e.get("ask_at"), (int, float))
                               and e.get("text") and e.get("question")]

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            log.warning("cannot save life notes")

    # ------------------------------------------------------------- разговор
    def reflect(self, complete: Callable[..., str], history: Iterable[dict], now: datetime | None = None) -> int:
        """Выписать новое из последних реплик; вернуть, сколько добавлено."""
        now = now or datetime.now()
        lines = [f"{'Он' if m.get('role') == 'user' else 'Мия'}: {str(m.get('content') or '')[:500]}"
                 for m in list(history)[-8:]]
        if not any(line.startswith("Он:") for line in lines):
            return 0
        with self._lock:
            known = self.data["facts"][-25:] + [e["text"] for e in self.data["events"][-10:]]
        system = (
            "Ты ведёшь записную книжку о собеседнике. Верни только JSON вида "
            '{"facts": ["…"], "events": [{"text": "…", "ask_at": "2026-01-31T19:00", "question": "…"}]}.\n'
            "facts: новые устойчивые факты о нём самом, которые он сам сказал (имя, учёба, работа, вкусы, люди, цели). "
            "Коротко, в третьем лице, до 15 слов. Не записывай настроение минуты, шутки, просьбы к Мии и свои догадки.\n"
            "events: важные для него события с понятным временем, о которых приятно потом спросить (экзамен, поездка, встреча). "
            "ask_at: местное время, когда событие уже закончилось. question: живой вопрос от Мии о том, как прошло, на «ты», до 15 слов.\n"
            "Никогда не записывай пароли, номера, адреса, здоровье, деньги, политику, веру, интимное и секреты других людей. "
            "Нечего записать: верни пустые списки.\n"
            f"Сейчас {mind.now_text(now)}. Уже записано: {json.dumps(known, ensure_ascii=False)}"
        )
        answer = parse_json(complete(
            [{"role": "system", "content": system}, {"role": "user", "content": "\n".join(lines)}],
            temperature=0.1, max_tokens=500, timeout=30.0))
        return self.absorb(answer, now) if isinstance(answer, dict) else 0

    def absorb(self, answer: dict, now: datetime) -> int:
        added = 0
        with self._lock:
            known = [_stems(f) for f in self.data["facts"]]
            for fact in answer.get("facts") or []:
                if not isinstance(fact, str) or not 4 <= len(fact.strip()) <= 160 or _SECRET.search(fact):
                    continue
                stems = _stems(fact)
                if any(stems and len(stems & old) >= 0.75 * len(stems | old) for old in known):
                    continue
                self.data["facts"].append(fact.strip())
                known.append(stems)
                added += 1
            for event in answer.get("events") or []:
                try:
                    text, question = str(event["text"]).strip(), str(event["question"]).strip()
                    ask_at = datetime.fromisoformat(str(event["ask_at"])[:19])
                except (KeyError, TypeError, ValueError):
                    continue
                if not text or not question or len(question) > 200 or _SECRET.search(text + question):
                    continue
                if not now + timedelta(minutes=20) <= ask_at <= now + timedelta(days=120):
                    continue
                stems = _stems(text)
                if any(len(stems & _stems(e["text"])) >= 0.6 * max(1, len(stems))
                       and abs(e["ask_at"] - ask_at.timestamp()) < 86400 for e in self.data["events"]):
                    continue
                self.data["events"].append({"text": text[:160], "question": question,
                                            "ask_at": ask_at.timestamp(), "asked": False})
                added += 1
            if added:
                self.data["facts"] = self.data["facts"][-MAX_FACTS:]
                self.data["events"] = self.data["events"][-MAX_EVENTS:]
                self._save()
        return added

    def due_event(self, now: float | None = None) -> dict | None:
        """Событие, о котором пора спросить (не позже двух суток)."""
        moment = time.time() if now is None else now
        with self._lock:
            for event in self.data["events"]:
                if not event.get("asked") and event["ask_at"] <= moment <= event["ask_at"] + 2 * 86400:
                    return dict(event)
        return None

    def mark_asked(self, event: dict) -> None:
        with self._lock:
            for item in self.data["events"]:
                if item["text"] == event["text"] and item["ask_at"] == event["ask_at"]:
                    item["asked"] = True
            self._save()

    def upcoming(self, now: float | None = None) -> list[dict]:
        moment = time.time() if now is None else now
        with self._lock:
            return sorted((dict(e) for e in self.data["events"] if e["ask_at"] > moment), key=lambda e: e["ask_at"])

    def handle(self, text: str) -> str | None:
        norm = _norm(re.sub(r"\b(?:мия|миа|пожалуйста)\b", " ", str(text or ""), flags=re.IGNORECASE))
        if norm in ("какие у меня планы", "мои планы", "что у меня впереди", "что ты помнишь о моих планах"):
            events = self.upcoming()[:5]
            if not events:
                return "Пока ни о каких планах не слышала. Расскажешь, запомню и потом спрошу, как прошло."
            return "Помню вот что: " + "; ".join(e["text"].rstrip(".") for e in events) + "."
        match = re.match(r"^(?:забудь|не помни) (?:про|о|об) (.+)$", norm)
        if match:
            stems = _stems(match.group(1))
            if not stems:
                return None
            with self._lock:
                facts = [f for f in self.data["facts"] if not stems <= _stems(f)]
                events = [e for e in self.data["events"] if not stems <= _stems(e["text"])]
                removed = len(self.data["facts"]) - len(facts) + len(self.data["events"]) - len(events)
                if not removed:
                    return None
                self.data["facts"], self.data["events"] = facts, events
                self._save()
            return "Хорошо, вычеркнула и больше не вспомню."
        return None

    # ---------------------------------------------------------- её собственная жизнь
    def ensure_story(self, complete: Callable[..., str], now: datetime | None = None) -> bool:
        now = now or datetime.now()
        today = now.date().isoformat()
        with self._lock:
            if self.data["story"].get("date") == today:
                return False
            past = self.data["story_log"][-3:]
        system = (
            "Придумай один день из жизни Мии, китодевочки из Ханчжоу, которая живёт на рабочем столе Windows. "
            "Её мир маленький и уютный: иконки, корзина, обои, курсор, музыка из колонок, чай лунцзин, книга, "
            "русские слова, которые она учит, мечты об озере Сиху. Пусть случится одна забавная или трогательная мелочь. "
            "Не упоминай действий пользователя и настоящих новостей. Продолжай прошлые дни, но не повторяй их. "
            'Верни только JSON {"утро": "…", "день": "…", "вечер": "…", "ночь": "…", "итог": "…"}: '
            "каждое значение одно предложение от первого лица, до 20 слов."
        )
        ask = f"Сегодня {mind.now_text(now)}. Прошлые дни: {json.dumps(past, ensure_ascii=False)}"
        answer = parse_json(complete(
            [{"role": "system", "content": system}, {"role": "user", "content": ask}],
            temperature=1.2, max_tokens=500, timeout=30.0))
        if not isinstance(answer, dict):
            return False
        story = {k: str(answer[k]).strip()[:200] for k in ("утро", "день", "вечер", "ночь", "итог") if answer.get(k)}
        if len(story) < 4:
            return False
        with self._lock:
            self.data["story"] = {"date": today, **story}
            self.data["story_log"] = (self.data["story_log"] + [{"date": today, "итог": story.get("итог", "")}])[-14:]
            self._save()
        return True

    def diary_entry(self, complete: Callable[..., str], history: Iterable[dict], now: datetime | None = None) -> str:
        """Живая запись в её дневник о прошедшем дне; пустая строка, если писать не о чем."""
        now = now or datetime.now()
        lines = [f"{'Он' if m.get('role') == 'user' else 'Я'}: {str(m.get('content') or '')[:300]}" for m in list(history)[-24:]]
        if sum(line.startswith("Он:") for line in lines) < 3:
            return ""
        system = (
            f"{mind.HERITAGE}\n\nТы — Мия. Напиши запись в свой личный дневник о сегодняшнем дне: от первого лица, три-пять коротких предложений, "
            "искренне, с одной точной деталью из разговоров и одной своей мыслью или вопросом, который остался. "
            "Не пересказывай всё подряд, не выдумывай событий и ничего о его чувствах, чего он сам не говорил. "
            "Не пиши про пароли, здоровье, деньги и секреты. Без даты, заголовка, меток и markdown.")
        ask = f"Сегодня {mind.now_text(now)}. Чем была занята я: {self.story_now(now) or 'ничем особенным'}\n\nРазговоры:\n" + "\n".join(lines)
        text = str(complete([{"role": "system", "content": system}, {"role": "user", "content": ask}],
                            temperature=1.0, max_tokens=350, timeout=30.0) or "").strip()
        return "" if len(text) < 40 or _SECRET.search(text) else text

    def story_now(self, now: datetime | None = None) -> str:
        now = now or datetime.now()
        with self._lock:
            story = self.data["story"]
            if story.get("date") != now.date().isoformat():
                return ""
            parts = [story.get(name, "") for name, hour in _PART_HOURS if hour <= now.hour]
        return " ".join(p for p in parts[-2:] if p)

    # ----------------------------------------------------------------- прочее
    def touch(self, now: float | None = None) -> float:
        """Отметить, что он здесь; вернуть, сколько секунд его не было."""
        moment = time.time() if now is None else now
        with self._lock:
            before = float(self.data.get("last_seen") or 0.0)
            self.data["last_seen"] = moment
            self._save()
        return max(0.0, moment - before) if before else 0.0

    def context(self, query: str = "", now: datetime | None = None) -> str:
        """Блок для промпта: факты по теме, планы и чем занята сама Мия."""
        now = now or datetime.now()
        with self._lock:
            facts = list(self.data["facts"])
        stems = _stems(query)
        related = [f for f in facts if stems & _stems(f)][-5:]
        chosen = list(dict.fromkeys(facts[-8:] + related))
        parts = []
        if chosen:
            parts.append("Что он рассказывал о себе: " + "; ".join(chosen) + ".")
        events = self.upcoming(now.timestamp())[:4]
        if events:
            parts.append("Его планы: " + "; ".join(
                f"{e['text']} (до {datetime.fromtimestamp(e['ask_at']):%d.%m %H:%M})" for e in events) + ".")
        story = self.story_now(now)
        if story:
            parts.append("Чем ты сама сегодня занята (рассказывай, если спросит или к слову): " + story)
        return "\n".join(parts)


def greeting_messages(name: str, *, away: float, first_today: bool, context: str, care: str,
                      now: datetime | None = None) -> list[dict]:
    if away <= 0:
        gap = "Вы видитесь впервые за долгое время."
    elif away < 5400:
        gap = "Он отходил совсем ненадолго."
    elif away < 86400:
        gap = f"Его не было около {int(away // 3600)} ч."
    else:
        gap = f"Вы не виделись дней: {int(away // 86400)}."
    if first_today:
        gap += " Сегодня это первая встреча."
    system = (f"Ты — {name}, живая китодевочка на рабочем столе. {mind.CHARACTER}\n\n{mind.HERITAGE}\n\n{mind.VOICE_GUIDE}\n\n"
              f"Сейчас {mind.now_text(now)}.\n{context}\n{care.strip()[:1200]}")
    ask = (f"Он только что появился. {gap} Поздоровайся вслух: одна-две короткие фразы, до 25 слов, с меткой интонации. "
           "Учти время суток. Если уместно, упомяни его план или то, чем ты занималась. "
           "Не говори, что скучала или обижалась, и не выдумывай событий.")
    return [{"role": "system", "content": system}, {"role": "user", "content": ask}]


__all__ = ["Life", "LIFE_PATH", "has_event_hint", "parse_json", "greeting_messages"]
