"""Мия 4.1: чтение вслух с закладкой: буфер обмена, txt, md и docx."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable

from ..config import CONFIG_DIR
from ..voice.tts import sanitize, split_sentences
from .sessions import find_file, read_material

log = logging.getLogger("reader")

PATH = CONFIG_DIR / "reader.json"
MAX_CHARS = 400_000
_CLIP = re.compile(r"^(?:про|по)?читай (?:мне )?(?:вслух )?(?:текст )?(?:из )?(?:буфер\w*(?: обмена)?|скопированн\w+(?: текст)?)(?: вслух)?$")
_FILE = re.compile(r"^(?:про|по)?читай (?:мне )?(?:вслух )?(?:файл|документ|конспект|книгу|лекцию) (.+?)(?: вслух)?$")
_NEXT = re.compile(r"^(?:читай|продолжай читать|продолжи чтение|читай дальше|почитай дальше|продолжим чтение)$")


class Reader:
    """``say(text)`` ставит фразу в очередь; ``ready()`` просит следующую."""

    def __init__(self, say: Callable[[str], None], ready: Callable[[], bool], epoch: Callable[[], int],
                 clipboard: Callable[[], str], roots: Callable[[], list[str]], path: Path | None = None) -> None:
        self.say, self.ready, self.epoch = say, ready, epoch
        self.clipboard, self.roots = clipboard, roots
        self.path = Path(path or PATH)
        self.lines: list[str] = []
        self.index = 0
        self.source = ""
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _bookmark(self) -> None:
        if not self.source:
            return
        try:
            tmp = self.path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps({"file": self.source, "index": self.index}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            log.debug("cannot save bookmark", exc_info=True)

    def _load(self, text: str, source: str = "", index: int = 0) -> bool:
        lines = []
        for paragraph in text[:MAX_CHARS].splitlines():
            clean = sanitize(paragraph)
            if re.search(r"\w", clean):
                lines += [s for s in split_sentences(clean, 300) if re.search(r"\w", s)]
        if not lines:
            return False
        self.lines, self.source = lines, source
        self.index = index if 0 <= index < len(lines) else 0
        return True

    def _start(self) -> None:
        # Эпоха берётся сейчас: любая новая реплика или «стоп» остановит чтение.
        self._thread = threading.Thread(target=self._run, args=(self.epoch(),), daemon=True, name="reader")
        self._thread.start()

    def _run(self, epoch: int) -> None:
        time.sleep(0.4)
        while self.index < len(self.lines) and self.epoch() == epoch:
            if self.ready():
                self.say(self.lines[self.index])
                self.index += 1
                if self.index % 5 == 0:
                    self._bookmark()
            time.sleep(0.12)
        if self.epoch() == epoch:
            self.say("Всё, дочитала.")
            self.index = 0
        else:
            self.index = max(0, self.index - 2)  # последние фразы могли не прозвучать
        self._bookmark()

    def handle(self, text: str) -> str | None:
        norm = " ".join(re.findall(r"\w+", str(text or "").casefold().replace("ё", "е")))
        norm = re.sub(r"^(?:мия|миа) ", "", norm)
        if self.active and (_CLIP.match(norm) or _FILE.match(norm) or _NEXT.match(norm)):
            self._thread.join(1.5)  # реплика уже остановила прошлое чтение
        if _CLIP.match(norm):
            try:
                content = str(self.clipboard() or "")
            except Exception:
                content = ""
            if not self._load(content):
                return "В буфере нет текста. Скопируй его и скажи ещё раз."
            self._start()
            return "Читаю. Чтобы остановить, просто напиши мне или нажми стоп."
        match = _FILE.match(norm)
        if match:
            path = find_file(match.group(1), self.roots())
            if path is None:
                return "Не нашла такой файл. Я ищу текстовые и вордовские файлы на рабочем столе, в документах и загрузках."
            try:
                ok = self._load(read_material(path), str(path))
            except Exception:
                ok = False
            if not ok:
                return f"Нашла {path.name}, но прочитать не получилось."
            self._start()
            return f"Читаю «{path.stem}». Устанешь, останови меня, закладку я сохраню."
        if _NEXT.match(norm):
            if not self.lines:
                try:
                    saved = json.loads(self.path.read_text(encoding="utf-8"))
                    file = Path(str(saved["file"]))
                    if not self._load(read_material(file), str(file), int(saved["index"])):
                        return "В том файле больше нет текста."
                except Exception:
                    return "Закладки пока нет. Скажи «почитай файл» и его название."
            self._start()
            return "Продолжаю."
        return None


__all__ = ["Reader"]
