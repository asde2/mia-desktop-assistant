"""Мия 4.3: на каком языке звучит каждый кусочек фразы и команды про язык."""
from __future__ import annotations

import re

RU = "ru"
LANGS: dict[str, dict] = {
    "en": {
        "name": "английский", "in": "английском", "menu": "Английский",
        "hello": "Okay, let's speak English! I'm listening.",
        "prompt": "Hi Mia, how are you today?",
        "think": ("Hmm, let me think…", "Give me a second."), "tool": ("One moment.", "Let me check."),
        "wake": ("mia", "miya", "meea", "mea"), "stop": ("stop", "be quiet", "enough", "shut up"),
        "sample": "Hi! I'm Mia. Now I can speak English with you.",
    },
    "zh": {
        "name": "китайский", "in": "китайском", "menu": "Китайский",
        "hello": "好呀，我们说中文吧！",
        "prompt": "米娅，你好！今天怎么样？",
        "think": ("嗯，让我想一想。", "稍等一下。"), "tool": ("等一下，我看看。",),
        "wake": ("米娅", "米亚", "蜜娅", "咪呀", "mia", "miya"), "stop": ("停", "停下", "别说了", "安静", "闭嘴"),
        "sample": "你好！我是米娅。现在我可以和你说中文了。",
    },
    "ja": {
        "name": "японский", "in": "японском", "menu": "Японский",
        "hello": "いいよ、日本語で話そう！",
        "prompt": "ミア、こんにちは。元気ですか？",
        "think": ("うーん、ちょっと考えさせて。", "少し待ってね。"), "tool": ("ちょっと見てみるね。",),
        "wake": ("ミア", "ミヤ", "みあ", "みや", "mia"), "stop": ("やめて", "止めて", "ストップ", "静かに"),
        "sample": "こんにちは！ミアです。これから日本語でも話せるよ。",
    },
    "ko": {
        "name": "корейский", "in": "корейском", "menu": "Корейский",
        "hello": "좋아, 이제 한국어로 말하자!",
        "prompt": "미아, 안녕? 오늘 어때?",
        "think": ("음, 잠깐 생각해 볼게.", "잠시만 기다려."), "tool": ("잠깐, 확인해 볼게.",),
        "wake": ("미아", "미야", "mia"), "stop": ("그만", "멈춰", "조용히 해", "조용"),
        "sample": "안녕! 나는 미아야. 이제 한국어로도 말할 수 있어.",
    },
    "de": {
        "name": "немецкий", "in": "немецком", "menu": "Немецкий",
        "hello": "Na gut, dann sprechen wir Deutsch!",
        "prompt": "Hallo Mia, wie geht es dir heute?",
        "think": ("Hm, lass mich kurz überlegen…", "Einen Moment."), "tool": ("Moment, ich schaue nach.",),
        "wake": ("mia", "mija", "miya", "mea"), "stop": ("stopp", "stop", "halt", "sei still", "ruhe"),
        "sample": "Hallo! Ich bin Mia. Jetzt kann ich auch Deutsch mit dir sprechen.",
    },
}
VOICES = ("F2", "F5", "F1", "F4", "F3")
VOICE_LABELS = {"F1": "спокойный, пониже", "F2": "звонкий и весёлый", "F3": "дикторский",
                "F4": "уверенный", "F5": "мягкий"}

# ------------------------------------------------------------ чей это кусочек
_CLASS = (
    ("cyr", re.compile(r"[\u0400-\u04ff]")),
    ("kana", re.compile(r"[\u3041-\u30ff\u31f0-\u31ff\uff66-\uff9f]")),
    ("han", re.compile(r"[\u3005\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")),
    ("ko", re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")),
    ("lat", re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]")),
)
# Знаки тонов пиньиня и долгие гласные ромадзи: это подсказка для глаз, а не речь.
_PINYIN = re.compile(r"[āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜ]", re.IGNORECASE)
_GERMAN = re.compile(r"[äöüß]", re.IGNORECASE)
_EN = frozenset("the a an you your is are am was were i i'm i'll it's don't my me we they he she it to of in on for "
                "and not do does did have has can will would should what how why where when who this that hello hi "
                "good morning night thank thanks please love see sorry yes no with be go let's from at".split())
_DE = frozenset("ich du er sie wir ihr der die das den dem ein eine einen ist bin bist sind war nicht kein und oder "
                "aber mit für auf zu wie was wo wer warum geht es dir mir mich dich guten gute morgen tag abend nacht "
                "danke bitte hallo ja nein liebe haben habe hast heute sehr gut tschüss wiedersehen von im am".split())


def _kind(char: str) -> str:
    for name, pattern in _CLASS:
        if pattern.match(char):
            return name
    return ""


def _latin_language(run: str, *, alone: bool) -> str:
    words = [w.casefold() for w in re.findall(r"[A-Za-z\u00c0-\u024f]+(?:['’][A-Za-z]+)?", run)]
    words = [w.replace("’", "'") for w in words]
    if _GERMAN.search(run) and not _PINYIN.search(run):
        return "de"
    if len(words) < 2 or _PINYIN.search(run):
        return RU
    german, english = sum(w in _DE for w in words), sum(w in _EN for w in words)
    if german > english:
        return "de"
    # «Visual Studio Code» посреди русской фразы остаётся русским голосом.
    return "en" if english or alone else RU


def split_speech(text: str, *, mode: str = RU, hint: str = "", available=()) -> list[tuple[str, str]]:
    """[(язык, кусочек)]: каждый кусочек прочитает голос своего языка.

    ``mode`` — язык разговора, ``hint`` — язык, о котором только что просили.
    Без нужного голоса кусочек остаётся за русским, как и раньше.
    """
    text = str(text or "")
    runs: list[list[str]] = []  # [вид, текст]; знаки и цифры примыкают к соседу слева
    lead = ""
    for char in text:
        kind = _kind(char)
        if kind in ("han", "kana"):
            kind = "cjk"
        if not kind:
            if runs:
                runs[-1][1] += char
            else:
                lead += char
        elif runs and runs[-1][0] == kind:
            runs[-1][1] += char
        else:
            runs.append([kind, char])
    if not runs:
        return [(mode if mode in available else RU, text)] if text.strip() else []
    runs[0][1] = lead + runs[0][1]
    russian = any(kind == "cyr" for kind, _ in runs)
    kana = any(_CLASS[1][1].search(run) for _, run in runs)
    labels: list[str] = []
    for kind, run in runs:
        if kind == "cyr":
            label = RU
        elif kind == "ko":
            label = "ko"
        elif kind == "cjk":
            label = "ja" if kana or "ja" in (mode, hint) and "zh" not in (hint,) else "zh"
        elif not russian and mode != RU:
            label = mode
        elif hint in ("en", "de") and not _PINYIN.search(run):
            label = hint
        else:
            label = _latin_language(run, alone=not russian)
        labels.append(label)
    if not russian:  # латиница внутри иероглифов («我喜欢 Python») звучит тем же голосом
        asian = [label for label in labels if label in ("zh", "ja", "ko")]
        if asian:
            labels = [label if label in ("zh", "ja", "ko") else asian[0] for label in labels]
    out: list[tuple[str, str]] = []
    for label, (_, run) in zip(labels, runs):
        label = label if label in available else RU
        if out and out[-1][0] == label:
            out[-1] = (label, out[-1][1] + run)
        else:
            out.append((label, run))
    return [(label, part.strip()) for label, part in out if re.search(r"\w", part)]


def tidy(text: str) -> str:
    """Чужая фраза без скобок и кавычек, которые прицепились от русской."""
    text = re.sub(r"[()\[\]{}«»„“”\"「」『』<>|]+", " ", text)
    text = re.sub(r"\s*[—–]\s*", ", ", text)
    return re.sub(r"\s+", " ", text).strip(" ,;:，、；：-/")


# -------------------------------------------------------------------- команды
_STEMS = (("en", "английск"), ("en", "инглиш"), ("zh", "китайск"), ("ja", "японск"), ("ko", "корейск"),
          ("de", "немецк"), (RU, "русск"))
_STEM_ALT = "|".join(stem for _, stem in _STEMS)
_LEAD = r"(?:(?:а|ну|так|все|давай|давайте|теперь|дальше|можешь|хочу|попробуем|снова|опять)\s+)*"
_LANG = rf"({_STEM_ALT})\w*(?:\s+язык\w*)?(?:\s+(?:теперь|снова|опять|дальше))?$"
_SWITCH = (
    re.compile(
        rf"^{_LEAD}(?:говори(?:м|ть|те)?|поговори(?:м|ть)?|общайся|общаемся|пообщаемся|общаться|отвечай|разговаривай|"
        rf"разговариваем|болтаем|поболтаем|переключись|перейди|переходи|перейдем|вернись|возвращайся|верни|включи)"
        rf"(?:\s+(?:со мной|мне|теперь|только|снова|опять|обратно|дальше))*\s+(?:(?:по|на)\s+)?{_LANG}"),
    # Без глагола нужен предлог и «давай»: «а по-английски?» — это вопрос о переводе, а «давай китайский» — урок.
    re.compile(rf"^(?:(?:а|ну|так|все|теперь)\s+)*(?:давай|давайте|хочу|обратно|назад)\s+"
               rf"(?:(?:теперь|снова|опять|обратно)\s+)*(?:по|на)\s+{_LANG}"),
)
_NATIVE = (
    ("en", re.compile(r"^(?:(?:please|can you|could you|let's|lets|let us|now) )*(?:speak|talk|switch to)(?: to me)?(?: in)? english(?: please| now)?$")),
    (RU, re.compile(r"^(?:(?:please|can you|could you|let's|lets|now) )*(?:speak|talk|switch to|back to)(?: to me)?(?: in)? russian(?: please| now)?$")),
    ("de", re.compile(r"^(?:bitte )?(?:sprich|sprechen wir|rede)(?: bitte)?(?: auf)? deutsch(?: bitte)?$")),
    (RU, re.compile(r"^(?:bitte )?(?:sprich|sprechen wir|rede)(?: bitte)?(?: wieder)?(?: auf)? russisch(?: bitte)?$")),
    ("zh", re.compile(r"^(?:请|我们)?(?:说|讲)(?:中文|汉语|普通话)(?:吧)?$")), (RU, re.compile(r"^(?:请|我们)?(?:说|讲)俄语(?:吧)?$")),
    ("ja", re.compile(r"^日本語で(?:話して|話そう|お願い)?$")), (RU, re.compile(r"^ロシア語で(?:話して|話そう|お願い)?$")),
    ("ko", re.compile(r"^한국어로 ?(?:말해|말하자|해)?(?: ?줘)?$")), (RU, re.compile(r"^러시아어로 ?(?:말해|말하자|해)?(?: ?줘)?$")),
)
_LIST = re.compile(r"^(?:на каких языках ты (?:говоришь|умеешь говорить|можешь говорить)|какие (?:языки ты знаешь|у тебя языки)"
                   r"|(?:список|покажи) язык(?:ов|и))$")
_VOICE = re.compile(r"^(?:смени|поменяй|измени|другой|давай другой) иностранный голос$|^иностранный голос (?:номер )?([1-5])$")
NOT_INSTALLED = ("Иностранные голоса ещё не установлены. Запусти файл install_languages в моей папке, "
                 "и я заговорю на английском, китайском, японском, корейском и немецком.")


def _norm(text: str) -> str:
    text = str(text or "").casefold().replace("ё", "е").replace("’", "'")
    text = re.sub(r"[^\w\s']+", " ", text)
    return " ".join(re.sub(r"\b(?:мия|миа|mia|пожалуйста)\b", " ", text).split())


def requested(text: str) -> str | None:
    """Язык, на который просят перейти («говори по-немецки»), или None."""
    norm = _norm(text)
    match = _SWITCH[0].match(norm) or _SWITCH[1].match(norm)
    if match:
        return next(code for code, stem in _STEMS if stem == match.group(1))
    return next((code for code, pattern in _NATIVE if pattern.match(norm)), None)


def mentioned(text: str) -> str:
    """Язык, о котором идёт речь: «как по-японски „кошка“» → ja."""
    norm = _norm(text)
    found = [(norm.rfind(stem), code) for code, stem in _STEMS if code != RU and stem in norm]
    return max(found)[1] if found else ""


def handle(text: str, cfg, tts) -> str | None:
    norm = _norm(text)
    ready = tts.foreign.languages()
    if _LIST.match(norm):
        if not ready:
            return "Пока только на русском. " + NOT_INSTALLED
        names = ", ".join(LANGS[code]["name"] for code in LANGS if code in ready)
        return f"Русский, {names}. Скажи, например: говори по-английски."
    voice = _VOICE.match(norm)
    if voice:
        if not set(ready) - {"zh"}:
            return NOT_INSTALLED
        current = str(getattr(cfg, "foreign_voice", VOICES[0]))
        chosen = (f"F{voice.group(1)}" if voice.group(1)
                  else VOICES[(VOICES.index(current) + 1) % len(VOICES)] if current in VOICES else VOICES[0])
        cfg.foreign_voice = tts.foreign_voice = chosen
        cfg.save()
        sample = LANGS[tts.language if tts.language in ready and tts.language not in (RU, "zh") else "en"]["sample"]
        return f"Иностранный голос номер {chosen[1]}, {VOICE_LABELS[chosen]}. {sample}"
    code = requested(text)
    if code is None:
        return None
    if code != RU and code not in ready:
        return NOT_INSTALLED if not ready else (
            f"Голос для языка «{LANGS[code]['name']}» не установлен. Запусти install_languages ещё раз.")
    was = tts.language
    cfg.speak_language = tts.language = code
    cfg.save()
    if code == RU:
        return "Хорошо, снова говорю по-русски." if was != RU else "Я и так говорю по-русски."
    tts.foreign.warm(code)
    return f"{LANGS[code]['hello']} Чтобы вернуться, скажи: говори по-русски."


# ------------------------------------------------------------------ на слух
def strip_wake(text: str, code: str) -> tuple[bool, str]:
    """Имя «Мия», записанное распознаванием на другом языке."""
    if code not in LANGS:
        return False, ""
    low = str(text or "").strip()
    head = re.sub(r"^(?:hey|hi|hello|ok|okay|hallo|嘿|你好|ねえ|ねぇ|안녕)[\s,，、!！]*", "", low, flags=re.IGNORECASE)
    for candidate in (low, head):
        for name in LANGS[code]["wake"]:
            if not candidate.casefold().startswith(name):
                continue
            rest = candidate[len(name):]
            if name.isascii() and rest[:1].isalpha():
                continue
            return True, rest.strip(" ,.!?，。！？、…") if candidate is low else low
    tail = re.sub(r"[\s.!?。！？]+$", "", low).casefold()
    for name in LANGS[code]["wake"]:
        if tail.endswith(name) and (not name.isascii() or not tail[: -len(name)][-1:].isalpha()):
            return True, low
    return False, ""


def is_stop(text: str, code: str) -> bool:
    if code not in LANGS:
        return False
    norm = " ".join(re.sub(r"[^\w\s]+", " ", str(text or "").casefold()).split())
    norm = re.sub(r"^(?:mia|miya)\s+|\s+(?:mia|please|bitte)$", "", norm)
    return norm in LANGS[code]["stop"]


# ------------------------------------------------------------------ для ума
def prompt_note(mode: str, available=()) -> str:
    """Что модель должна знать о языках; пусто, если голосов нет."""
    ready = [code for code in LANGS if code in available]
    if not ready:
        return ""
    names = ", ".join(LANGS[code]["name"] for code in ready)
    note = (f"Языки: кроме русского, у тебя есть настоящие голоса для языков: {names}. Просят что-то сказать, перевести "
            "или научить — пиши саму фразу родным письмом (латиницей, иероглифами, каной, хангылем), и она прозвучит "
            "с правильным произношением. Запись русскими буквами добавляй, только если о ней просят.")
    if mode in ready:
        name = LANGS[mode]["in"]
        note += (f"\n\nСЕЙЧАС ВЫ РАЗГОВАРИВАЕТЕ НА {name.upper()} ЯЗЫКЕ. Отвечай на {name}, живо и простыми короткими "
                 "фразами, даже если он пишет по-русски. Характер тот же. Метки интонации оставляй русскими, как в списке. "
                 "Русские слова и китайские словечки русскими буквами не вставляй. Если он ошибся в языке, поправь мягко "
                 "и коротко. Просит перевести или объяснить по-русски — сделай это по-русски.")
    return note


def reminder(mode: str, available=()) -> str:
    return f"\n\n(Ответь на {LANGS[mode]['in']} языке.)" if mode in LANGS and mode in available else ""


__all__ = ["LANGS", "RU", "VOICES", "split_speech", "tidy", "requested", "mentioned", "handle",
           "strip_wake", "is_stop", "prompt_note", "reminder", "NOT_INSTALLED"]
