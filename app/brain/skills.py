"""Мия 4.4: команды, которым её научил человек («учёба»: дождь, потом фокус, потом очки)."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from ..config import CONFIG_DIR

log = logging.getLogger("skills")

PATH = CONFIG_DIR / "skills.json"
MAX_STEPS = 8
MAX_SKILLS = 60
TEACH_TIMEOUT = 240.0

_MIA = re.compile(r"^\s*(?:мия|миа)\b[\s,.!:—-]*|[\s,]*\b(?:пожалуйста)\b", re.IGNORECASE)
_START = re.compile(r"^(?:(?:я|хочу|давай|можно) )*(?:научу|научить|обучу|обучить) (?:тебя )?(?:еще )?(?:одной |новой )?"
                    r"(?:команд\w+|чему (?:нибудь|то)(?: новому)?)$"
                    r"|^(?:запомни|создай|добавь|выучи|новая) (?:новую )?команд[ау]$|^выучи новую команду$")
_NEW = re.compile(r"^(?:запомни|выучи|создай|добавь|новая)\s+(?:новую\s+)?команд[уа]\s+(.+)$", re.IGNORECASE | re.DOTALL)
_WHEN = re.compile(r"^(?:когда|если)\s+я\s+(?:скажу|говорю|напишу)\s*[:,]?\s+(.+)$", re.IGNORECASE | re.DOTALL)
_QUOTED = re.compile(r"^[«\"“„'](.+?)[»\"”“'][\s,:;—–-]*(?:то\b)?\s*(.*)$", re.DOTALL)
_PARTED = re.compile(r"^(.+?)\s*(?::|\s[—–-]\s|,)\s*(?:то\s+)?(.+)$", re.DOTALL)
_WORDED = re.compile(r"^(.+?)\s+(?:то|сделай так|выполни)\s+(.+)$", re.IGNORECASE | re.DOTALL)
_VERB = re.compile(
    r"^(?:сначала |то |ты )?(?:включи|выключи|открой|закрой|запусти|надень|сними|поставь|сделай|скажи|покажи|напомни|"
    r"почитай|найди|говори|фокус|не мешай|потанцуй|станцуй|расскажи|начни|давай|убери|верни|позови|покрась|сыграй|"
    r"сочини|проверь|напиши|отправь|громче|тише|сверни|разверни|спой|переключи|перейди|сфотографируй|создай)\b", re.IGNORECASE)
_THEN = re.compile(r"\s*[,;.]?\s*\b(?:(?:а|и)\s+)?(?:потом|затем|после этого|дальше)\b[\s,:]*|\s*;\s*|\s*\n+\s*", re.IGNORECASE)
_COMMA = re.compile(r"\s*,\s*(?!(?:что|чтобы|если|как|где|когда|котор\w+|но|а|потому)\b)(?:и\s+)?", re.IGNORECASE)
_DONE = re.compile(r"^(?:все|это все|вот и все|готово|хватит|конец|больше ничего|достаточно|сохрани|сохраняй)$")
_CANCEL = re.compile(r"^(?:отмена|отмени|не надо|передумал|передумала|забудь|стоп)$")
_LIST = re.compile(r"^(?:(?:покажи |какие )?мои команды|какие команды ты (?:выучила|знаешь|запомнила)|чему я тебя научил[аи]?|список (?:моих )?команд)$")
_FORGET = re.compile(r"^(?:забудь|удали|сотри) команду (.+)$")
_ABOUT = re.compile(r"^что (?:делает|умеет|в) команд[аеу] (.+)$")
_LEAD = re.compile(r"^(?:давай|включи|включай|запусти|запускай|сделай|выполни)(?: команду| режим)? |^(?:команда|режим) ")
_RESERVED = re.compile(r"^(?:да|нет|ага|угу|ок|окей|стоп|хватит|замолчи|тихо|отмена|перестань|мия|все|готово|мои команды|"
                       r"говори по русски|можешь говорить)$")


def norm(text: str) -> str:
    text = re.sub(r"[^\w\s]+", " ", str(text or "").casefold().replace("ё", "е"))
    return " ".join(re.sub(r"\b(?:мия|миа|пожалуйста)\b", " ", text).split())


def split_steps(text: str) -> list[str]:
    """«дождь, потом фокус» → шаги; запятая делит, только если нет «потом»."""
    text = str(text or "").strip()
    parts = _THEN.split(text)
    if len([p for p in parts if p.strip()]) < 2:
        parts = _COMMA.split(text)
    out = []
    for part in parts:
        part = re.sub(r"^(?:сначала|сперва|то|и)\s+", "", part.strip(" ,.;:—–-«»\"“”"), flags=re.IGNORECASE)
        if norm(part):
            out.append(part)
    return out


def _count(n: int) -> str:
    form = "шаг" if n % 10 == 1 and n % 100 != 11 else "шага" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "шагов"
    return f"{n} {form}"


class Skills:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or PATH)
        self._lock = threading.RLock()
        self.items: dict[str, dict] = {}
        self._teach: dict | None = None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for key, item in raw.items():
                steps = [str(s)[:300] for s in item["steps"] if str(s).strip()][:MAX_STEPS]
                if steps:
                    self.items[str(key)] = {"name": str(item.get("name") or key), "steps": steps}
        except FileNotFoundError:
            pass
        except Exception:
            log.warning("cannot read skills, keeping the old file aside")
            try:
                os.replace(self.path, self.path.with_suffix(".broken.json"))
            except OSError:
                pass

    @property
    def teaching(self) -> bool:
        return self._teach is not None and time.monotonic() - self._teach["at"] < TEACH_TIMEOUT

    def cancel(self) -> None:
        self._teach = None

    def names(self) -> list[str]:
        with self._lock:
            return [item["name"] for item in self.items.values()]

    def _save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except OSError:
            log.exception("cannot save skills")
            return False

    def _bad_name(self, name: str) -> str | None:
        key = norm(name)
        if len(key) < 3 or len(key.split()) > 6:
            return "Название должно быть коротким: от одного до шести слов. Как назовём?"
        if _RESERVED.match(key) or _START.match(key) or _LIST.match(key):
            return "Это слово мне нужно для другого. Придумай другое название?"
        return None

    def _learn(self, name: str, steps: list[str]) -> str:
        name, key = name.strip(" «»\"“”.,:"), norm(name)
        if any(self.find(step) is not None or norm(step) == key for step in steps):
            return "Внутри команды не может быть другая моя выученная команда, иначе я закручусь. Перечисли обычные действия."
        extra = len(steps) > MAX_STEPS
        steps = [s[:300] for s in steps[:MAX_STEPS]]
        with self._lock:
            old = self.items.get(key)
            if old is None and len(self.items) >= MAX_SKILLS:
                return "Команд уже шестьдесят, больше не помещается. Скажи «забудь команду» и название лишней."
            self.items[key] = {"name": name, "steps": steps}
            if not self._save():
                self.items.pop(key) if old is None else self.items.__setitem__(key, old)
                return "Не получилось сохранить команду на диск. Попробуй ещё раз."
        return (f"{'Переучилась' if old else 'Выучила'}! Команда «{name}», {_count(len(steps))}: {'; '.join(steps)}."
                + (f" Больше {MAX_STEPS} шагов я не беру, остальные отбросила." if extra else "")
                + f" Скажи «{name}», когда понадобится.")

    def find(self, text: str) -> dict | None:
        key = norm(text)
        with self._lock:
            return self.items.get(key) or self.items.get(_LEAD.sub("", key))

    # ------------------------------------------------------------- обучение
    def _begin(self, name: str = "") -> str:
        self._teach = {"name": "", "steps": [], "at": time.monotonic()}
        if name:
            bad = self._bad_name(name)
            if bad:
                return bad
            self._teach["name"] = name.strip(" «»\"“”.,:")
            return f"Хорошо, команда «{self._teach['name']}». Что сделать первым?"
        return "Ура, учусь! Как назовём команду?"

    def _dialog(self, text: str) -> str:
        teach, key = self._teach, norm(text)
        teach["at"] = time.monotonic()
        if _CANCEL.match(key):
            self._teach = None
            return "Хорошо, не запоминаю."
        if not teach["name"]:
            bad = self._bad_name(text)
            if bad:
                return bad
            teach["name"] = text.strip(" «»\"“”.,:!")
            return f"Команда «{teach['name']}». Что сделать первым?"
        if _DONE.match(key):
            if not teach["steps"]:
                return "Пока ни одного шага. Что сделать первым? Или скажи «отмена»."
            self._teach = None
            return self._learn(teach["name"], teach["steps"])
        teach["steps"] += split_steps(text)
        if len(teach["steps"]) >= MAX_STEPS:
            self._teach = None
            return self._learn(teach["name"], teach["steps"])
        return f"Записала: {'; '.join(split_steps(text))}. Что дальше? Если это всё, скажи «готово»."

    def handle(self, text: str) -> tuple[str, list[str]] | None:
        """(ответ, шаги для выполнения) или None, если это не про команды."""
        raw = _MIA.sub("", str(text or "")).strip()
        key = norm(raw)
        if not key:
            return None
        if self._teach is not None and not self.teaching:
            self._teach = None
        if self._teach is not None:
            return self._dialog(raw), []
        if _LIST.match(key):
            names = self.names()
            if not names:
                return "Пока ничему. Скажи «научу тебя новой команде», и начнём.", []
            return f"Ты научил меня вот чему: {', '.join(names)}. Спроси «что делает команда», если забудешь.", []
        for pattern, forget in ((_FORGET, True), (_ABOUT, False)):
            match = pattern.match(key)
            if not match:
                continue
            item = self.find(match.group(1))
            if item is None:
                return "Такой команды я не знаю. Скажи «мои команды», и я перечислю.", []
            if not forget:
                return f"«{item['name']}»: {'; '.join(item['steps'])}.", []
            with self._lock:
                self.items.pop(norm(item["name"]), None)
                self._save()
            return f"Забыла команду «{item['name']}».", []
        if _START.match(key):
            return self._begin(), []
        new = _NEW.match(raw)
        if new:
            return self._from_phrase(new.group(1)), []
        when = _WHEN.match(raw)
        if when:
            answer = self._from_when(when.group(1))
            if answer:
                return answer, []
        item = self.find(raw)
        if item is not None:
            return f"Выполняю «{item['name']}».", list(item["steps"])
        return None

    def _from_phrase(self, body: str) -> str:
        match = _QUOTED.match(body) or _PARTED.match(body)
        name, rest = (match.group(1), match.group(2)) if match else (body, "")
        steps = split_steps(rest)
        if not steps:
            return self._begin(name)
        return self._bad_name(name) or self._learn(name, steps)

    def _from_when(self, body: str) -> str | None:
        """«Когда я скажу ему правду, он обидится» — разговор, а не обучение."""
        match = _QUOTED.match(body) or _WORDED.match(body) or _PARTED.match(body)
        if not match or not _VERB.match(match.group(2).strip()):
            return None
        return self._bad_name(match.group(1)) or self._learn(match.group(1), split_steps(match.group(2)))


__all__ = ["Skills", "split_steps", "norm", "PATH"]
