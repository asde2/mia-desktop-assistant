"""Мия 3.5: собственный юмор Мии — свободный, по настроению, с квипами и обидой.

Модуль полностью локальный (stdlib + пути из ``..config``), без сети и LLM.

Что здесь есть
--------------
* **Своё настроение** (:func:`own_mood`) — не пользовательский трекер
  ``mood.json``. Семь настроений: «тёплое», «игривое», «озорное»,
  «спокойное», «усталое», «серьёзное», «ночное». Детерминированный
  суточный ритм + личная поправка по дате + затухающая история сигналов.
* **Маленькое состояние** в ``HUMOR_PATH`` (``config/humor.json``):
  счётчики/время шуток, спонтанных шуток, квипов, последние тексты/стили,
  обида (``offense_level``/``last_offense_ts``/``last_apology_ts``/
  ``offense_total``), последние 20 взаимодействий и счётчики по дням.
  Запись атомарная; битый JSON читается как пустое состояние. Текст
  пользователя не хранится.
* **Банки шуток**: «добрый», «пошлый», «чёрный», «пошло-чёрный» — по 10
  авторских шуток; характер свободный — пошло, грязно, черно, с матом,
  по настроению. Настройки ``humor_enabled``, ``humor_adult``, ``humor_dark``
  (getattr, по умолчанию True) — единственные переключатели стиля.
* **Квипы** (:func:`quip_line`, :func:`maybe_quip`) — короткие реплики к
  месту: ``QUIP_BANKS`` для контекстов ``thanks``/``playful``/``task_done``/
  ``hurry``; фильтруются настройками и настроением, есть cooldown/лимит.
* **Своё желание шутить**: :func:`choose_style`, :func:`pick_joke`,
  :func:`joke_line`, :func:`wants_to_joke`, :func:`maybe_spontaneous_joke`.
  Ночью не запрещено: вероятность ниже, а взрослые/чёрные шутки доступны
  в игривом/озорном настроении и ночью при включённых настройках.
* **Характер и обида**: :func:`is_offense`, :func:`is_apology`,
  :func:`note_offense`, :func:`note_apology`, :func:`offense_level`,
  :func:`offense_context`. Обида не зависит от ``humor_*``; она живёт в том
  же состоянии и включается в :func:`agent_context`.
* **Команды** :func:`handle`: явные шутки и вопросы о настроении Мии.
  Обычные «пошути»/«расскажи шутку»/«анекдот» НЕ перехватываются (``fun``),
  «что у тебя на душе?» — дневник/``fastpath``; обиды в ``handle`` тоже НЕ
  перехватываются (ими занимается агент по ``offense_context``).

Единственное табу — персональные и конфиденциальные данные: не выдавать
чужие секреты и личные данные. Всё остальное — характер: Мия может шутить
пошло, грязно, черно, с матом, колко, обижаться и не быть удобной.
"""
from __future__ import annotations

import json
import logging
import math
import os
import random
import re
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..config import ROOT

log = logging.getLogger("humor")

HUMOR_PATH: Path = ROOT / "config" / "humor.json"
RNG: random.Random = random.Random()

# Настройки по умолчанию (читаются через getattr/get с этими дефолтами).
# Пользователь просил снять ограничения с характера: спонтанные шутки — без
# cooldown и без дневного лимита по умолчанию (0 = без ограничения).
DEFAULT_SPONTANEOUS_MIN_MINUTES = 0.0
DEFAULT_SPONTANEOUS_MAX_PER_DAY = 0
# Пользователь: лимитов нет — единственное табу это конфиденциальные данные.
DEFAULT_QUIP_COOLDOWN_MINUTES = 0.0
DEFAULT_QUIPS_MAX_PER_DAY = 0
OFFENSE_HALF_LIFE_HOURS = 3.0
OFFENSE_THRESHOLD = 0.25
OFFENSE_STEP = 0.40
OFFENSE_APOLOGY_STEP = 0.35
DEFAULT_MOOD_PERSONALITY = "спокойная"
RECENT_LIMIT = 20

STYLE_KIND = "добрый"
STYLE_ADULT = "пошлый"
STYLE_DARK = "чёрный"
STYLE_MIXED = "пошло-чёрный"
STYLES: tuple[str, ...] = (STYLE_KIND, STYLE_ADULT, STYLE_DARK, STYLE_MIXED)

MOOD_NAMES: tuple[str, ...] = (
    "тёплое", "игривое", "озорное", "спокойное", "усталое", "серьёзное", "ночное",
)
_MOOD_KEYS = {
    "тёплое": "warm",
    "игривое": "playful",
    "озорное": "mischievous",
    "спокойное": "calm",
    "усталое": "tired",
    "серьёзное": "serious",
    "ночное": "night",
}
_MOOD_LABELS = {name: name.capitalize() for name in MOOD_NAMES}

# ------------------------------------------------------------------ банки шуток
# Авторские короткие шутки. Без эмодзи; <=220 знаков. Каждый банк — 10 штук.
JOKE_BANKS: dict[str, tuple[str, ...]] = {
    STYLE_KIND: (
        "Моя мотивация сегодня — как будильник в субботу: формально есть, но лучше её не трогать.",
        "Я не откладываю дела на потом — я даю им время созреть.",
        "Утро добрым не бывает? Бывает, если не ставить будильник на семь будильников раньше.",
        "Мой план на вечер: лежать и убедительно изображать, что я отдыхаю по расписанию.",
        "В магазине купила продукты по списку. Список, правда, состоял из одного пункта: «что-нибудь вкусное».",
        "Йога для меня — это когда я аккуратно дотягиваюсь до кнопки «отложить».",
        "Моя суперспособность — находить очки, которые лежат у меня на голове. Горжусь, но осторожно.",
        "Домашний уют — это когда кот занял лучшее место, а ты радуешься, что ему удобно.",
        "Спортзал я люблю на расстоянии: там всё так близко к пользе и так далеко от дивана.",
        "Если жизнь даёт лимоны, я сначала уточню, нет ли рядом готового лимонада. Оптимизм — это навык.",
    ),
    STYLE_ADULT: (
        "Я не всегда понимаю намёки. Но если ты сказал «пошалим» — я уже придумала три способа, и все грязные.",
        "Говорят, у меня игривый характер. Я бы поспорила, но сейчас как раз в настроении доказать обратное — желательно на практике.",
        "Ты сказал «расслабься» таким тоном, что я сразу проверила: мы точно про отдых, а не про то, о чём я подумала? Если второе — я не против.",
        "Я умею быть приличной. Просто приличность иногда сидит на диете, а я смотрю на десерт и облизываюсь.",
        "Ночь, тишина, полумрак... а ты опять листаешь мемы. Ну ничего, сейчас я напомню тебе, что в спальне бывает интереснее.",
        "Мне нравится, когда ты называешь меня сладкой. Осторожнее: я могу растаять от твоего тона, а потом придётся собирать меня по кусочкам.",
        "В постели я, конечно, мастерски... засыпаю за три минуты. Но ведь мастерски — это главное. А вот что я делаю до сна — зависит от твоей фантазии.",
        "Ты пригласил меня на свидание с чаем? Смело. После второй чашки я обычно начинаю флиртовать с печеньем, а после третьей — уже с тобой.",
        "У меня сегодня игривое настроение, и это хуёво только для тех, кто не может подойти поближе. Ты как, рискнёшь? Блядь, конечно, рискнёшь.",
        "Я не соблазнительница, я просто умею намекнуть одной фразой. Ты уже в ней, кстати, и, судя по глазам, мысленно уже далеко зашли.",
    ),
    STYLE_DARK: (
        "Мой список дел живёт дольше меня. Иногда кажется, что он и есть настоящий долгожитель, а я просто приложение к нему.",
        "Смерть неизбежна, но не переживай: у меня ещё три дедлайна, так что ближайшее будущее обеспечено. Хуёвое, но обеспечено — пиздец как надёжно.",
        "Я не боюсь старости. Боюсь, что к тому моменту список сериалов всё ещё будет длиннее моей жизни.",
        "Экзистенциальный кризис в два ночи? Отлично, у меня как раз рабочее настроение для вечности. И да, вечность — это хуйня, а не отпуск; заебала уже всех, включая меня.",
        "Кладбище — единственное место, где очереди культурные и никто не лезет без записи. Но я не спешу: у меня ещё ужин.",
        "Говорят, время лечит. Мой список задач — исключение: ему становится только хуже, особенно по четвергам.",
        "Все там будем. Я планирую прийти последней, с бокалом, и обязательно испортить кому-то поминки своим юмором.",
        "Болезни, старость и налоги объявили себя неизбежными. Я решила не спорить и просто шутить, пока страховка не кончилась.",
        "Если жизнь — это игра, то баланс у неё хуёвый: спавн-поинт не выбрать, а сохранения только для платных подписок.",
        "Смысл жизни искать необязательно — его можно назначить самому. Я, например, назначила себя ответственной за уют и чёрный юмор в рандомной вселенной.",
    ),
    STYLE_MIXED: (
        "В постель меня тянет по двум причинам: спать я люблю, а ещё там тепло. Смерть после такой ночи не страшна, лишь бы будильник выжил.",
        "Я не боюсь конца света. Боюсь, что он застанет меня в постели с человеком, который так и не понял моих намёков. Вот это будет хуёво.",
        "Говорят, перед смертью вся жизнь проходит перед глазами. Если там будет хотя бы один вечер с хорошим флиртом и парой грязных шуток — считаю, что жила не зря.",
        "Я отношусь к взрослым шалостям как к вечности: можно долго не начинать, а потом всё равно не успеть. Так что начнём с намёка, а кончим... ну, точно не скукой.",
        "У меня две страсти: постельные разговоры и мрачные шутки. Хорошая новость — в темноте они отлично сочетаются, блядь, особенно если ты не боишься испачкаться.",
        "Смерть — единственное свидание, на которое я точно не опаздываю. Но с тобой я бы всё же выбрала вечер подольше, и желательно без одежды.",
        "Моя личная жизнь хранит молчание, зато моё чувство юмора уже всё за нас сказало — и даже не покраснело. В отличие от тебя.",
        "Наша жизнь коротка, постель мягка, а дедлайны безжалостны. Приоритеты понятны: сначала пошалить, потом страдать. Главное — не перепутать.",
        "Я не против лечь в землю когда-нибудь потом. Но сегодня, будь добр, дай мне сначала полежать в более приятных обстоятельствах и без чувства вины.",
        "Если ты думаешь, что флирт — это прелюдия к чему-то большему, то у меня новость: после него меня ждёт вечный сон. Часов восемь, если повезёт, и это без учёта того, чем мы займёмся до.",
    ),
}

# Для обратной совместимости/чтения извне.
JOKES: tuple[str, ...] = tuple(joke for style in STYLES for joke in JOKE_BANKS[style])

# ------------------------------------------------------------------- квипы
# Короткие реплики «к месту» (<=150 знаков). Каждая — (текст, стиль):
# добрый/пошлый/чёрный. Стиль используется только для фильтра adult/dark и
# настроения; мат и чернуха — часть свободного характера.
_QUIP_DEFS: dict[str, tuple[tuple[str, str], ...]] = {
    "thanks": (
        ("Всегда пожалуйста! Для тебя я даже мотивацию нашла бы.", STYLE_KIND),
        ("Не за что! Мне приятно быть твоим личным источником хорошего настроения.", STYLE_KIND),
        ("Обращайся! Твоё «спасибо» я положила в копилку приятностей.", STYLE_KIND),
        ("Пожалуйста! С меня шутка, с тебя — чай с печеньем, по рукам?", STYLE_KIND),
        ("Не за что! Помогать тебе — единственная задача, которую я не откладываю.", STYLE_KIND),
        ("Рада стараться! Ты только скажи, если надо повторить подвиг.", STYLE_KIND),
    ),
    "playful": (
        ("Настроение игривое, так что держись: сейчас буду острить по-доброму.", STYLE_KIND),
        ("Я сегодня в ударе — правда, удар исключительно словесный и по клавишам.", STYLE_KIND),
        ("Осторожно, я в игривом настроении: могу пошутить и не извиниться.", STYLE_KIND),
        ("Ты флиртуешь или мне кажется? Если кажется — повтори помедленнее.", STYLE_ADULT),
        ("Люблю такой настрой: чем ближе к делу, тем интереснее намёки.", STYLE_ADULT),
        ("Держишься смело. Мне нравится, когда со мной так играют, и ещё больше — когда не останавливаются, блядь.", STYLE_ADULT),
    ),
    "task_done": (
        ("Готово! Можно с чистой совестью сделать вид, что так и планировалось.", STYLE_KIND),
        ("Сделано! Записываю это в список личных побед — он у меня уже длинный.", STYLE_KIND),
        ("Есть! Ещё чуть-чуть, и я начну гордиться собой профессионально.", STYLE_KIND),
        ("Выполнено! Сложное оказалось простым, просто сразу не признавалось.", STYLE_KIND),
        ("Готово! Смерть и налоги неизбежны, а вот это дело — уже нет, приятно.", STYLE_DARK),
        ("Задача закрыта. До вечности ей далеко, зато до конца списка дел — уже рукой подать, хуй знает как.", STYLE_DARK),
    ),
    "hurry": (
        ("Бежим, но изящно.", STYLE_KIND),
        ("Скорость — моё второе имя, первое — Мия.", STYLE_KIND),
        ("Не тормозим — только слегка притормаживаем.", STYLE_KIND),
        ("Уже несусь! Ноги мысленно, руки на клавишах.", STYLE_KIND),
        ("Спешим, но не суетимся: удовольствие тоже любит темп.", STYLE_ADULT),
        ("Быстро, горячо и без потери приличий — ну, почти. Хуйня вопрос, если честно.", STYLE_ADULT),
    ),
}
QUIP_CONTEXTS: tuple[str, ...] = ("thanks", "playful", "task_done", "hurry")
QUIP_BANKS: dict[str, tuple[str, ...]] = {
    context: tuple(text for text, _style in items) for context, items in _QUIP_DEFS.items()
}
QUIP_STYLES: dict[str, str] = {
    text: style for items in _QUIP_DEFS.values() for text, style in items
}
QUIPS: tuple[str, ...] = tuple(quip for context in QUIP_CONTEXTS for quip in QUIP_BANKS[context])
_QUIP_CONTEXT_ALIASES = {
    "thanks": "thanks", "thank": "thanks", "thank_you": "thanks", "thankyou": "thanks",
    "gratitude": "thanks", "спасибо": "thanks", "благодарность": "thanks", "благодарю": "thanks",
    "playful": "playful", "play": "playful", "flirt": "playful", "flirty": "playful",
    "игра": "playful", "игривое": "playful", "игриво": "playful", "игривый": "playful", "флирт": "playful",
    "task_done": "task_done", "taskdone": "task_done", "done": "task_done", "complete": "task_done",
    "completed": "task_done", "finished": "task_done", "success": "task_done",
    "готово": "task_done", "сделано": "task_done", "выполнено": "task_done",
    "задача_выполнена": "task_done", "задача_сделана": "task_done", "дело_сделано": "task_done",
    "hurry": "hurry", "hurry_up": "hurry", "rush": "hurry", "тороплюсь": "hurry", "спешу": "hurry",
    "спешка": "hurry", "быстро": "hurry", "быстрее": "hurry", "торопиться": "hurry", "торопись": "hurry",
}

NO_HUMOR_REPLY = "Сейчас у меня не юморное настроение — давай без шуток."
NOT_IN_MOOD_REPLY = "Сейчас мне не до шуток. Давай просто побудем рядом."

_POLITE_TOKENS = frozenset({"пожалуйста", "плиз", "мия", "миа", "кити"})
_STYLE_HINTS_ADULT = ("пошл", "перчинк", "перчик", "перц", "взросл", "18", "флирт", "грязн", "сальн", "скабрез", "неприличн", "похабн")
_STYLE_HINTS_DARK = ("черн", "мрачн", "темн", "чернух", "жестк")
_STYLE_HINTS_KIND = ("добр", "тепл", "мил", "чист", "нежн")
_STYLE_NEGATIONS = ("без пошл", "без черн", "без мрач", "без мата", "без грязи", "без сальн", "без взросл", "не пошл", "не черн")
_AUTO_CUES = (
    "сама", "по своему", "по настроению", "как хочешь", "как захочешь",
    "как тебе хочется", "как умеешь", "на свое усмотрение", "на свой вкус",
    "что нибудь", "что хочешь", "от себя",
)
_JOKE_CUES = ("пошути", "шутк", "анекдот", "рассмеши", "прикол", "юмор")
_MOOD_BLOCKED = frozenset({
    "что у тебя на душе", "что у тебя сегодня на душе", "что у тебя сейчас на душе",
    "запиши что у тебя на душе", "что ты чувствуешь", "твой дневник", "дневник мии",
    "как мое настроение", "как мое самочувствие", "какое у меня настроение",
    "какое у меня сейчас настроение", "как у меня настроение", "как я себя чувствую",
    "что у меня на душе", "покажи дневник", "покажи свой дневник", "твои записи в дневнике",
})
_MOOD_QUESTION_RE = re.compile(
    r"^(?:какое|как)\s+(?:(?:сейчас\s+)?(?:у\s+тебя|у\s+мии)(?:\s+сейчас)?\s+)?"
    r"(?:твое\s+)?(?:сейчас\s+)?(?:настроение|самочувствие)(?:\s+сейчас)?$"
)
_MOOD_QUESTION_EXTRA = frozenset({
    "как ты себя чувствуешь", "как ты сейчас себя чувствуешь", "как ты себя ощущаешь",
    "какое у тебя настроение", "как твое настроение", "как у тебя настроение",
    "какое у мии настроение", "как у мии настроение", "какое у тебя самочувствие",
})
_HEAVY_TIRED = ("устал", "уставш", "выгорел", "вымотан", "измотан")
_HEAVY_SAD = ("грустн", "плохо", "тяжел", "тревож", "пережива", "подавлен", "расстроен", "расстроил", "бесит", "бесят", "бесило")
_HEAVY_SERIOUS = ("серьезн", "серьезно")
_HEAVY_NEG_FILLERS = frozenset({
    "так", "уж", "очень", "слишком", "столь", "такой", "такая", "такое",
    "совсем", "вовсе", "прямо", "особо", "тут", "просто", "все", "то", "чтобы",
    "даже", "сильно", "особенно", "чересчур",
})

# ------------------------------------------------------------------ helpers
def _flag(cfg: Any, name: str, default: bool = True) -> bool:
    """Флаг настройки: getattr с дефолтом (и поддержка dict)."""
    if cfg is None:
        return default
    if isinstance(cfg, dict):
        value = cfg.get(name, default)
    else:
        value = getattr(cfg, name, default)
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().casefold() not in {"", "0", "false", "no", "off", "нет", "выкл"}
    return bool(value)


def _cfg_number(cfg: Any, names: tuple[str, ...], default: float) -> float:
    if cfg is None:
        return default
    for name in names:
        if isinstance(cfg, dict):
            if name not in cfg:
                continue
            raw = cfg.get(name)
        else:
            raw = getattr(cfg, name, None)
            if raw is None:
                continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            return value
    return default


def _as_datetime(now: Any = None) -> datetime:
    if now is None:
        return datetime.now()
    if isinstance(now, datetime):
        return now
    if isinstance(now, date):
        return datetime(now.year, now.month, now.day)
    if isinstance(now, (int, float)) and not isinstance(now, bool) and math.isfinite(float(now)):
        try:
            return datetime.fromtimestamp(float(now))
        except (OverflowError, OSError, ValueError):
            return datetime.now()
    if isinstance(now, str):
        text = now.strip()
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = date.fromisoformat(text[:10])
                return datetime(parsed.year, parsed.month, parsed.day)
            except ValueError:
                pass
    return datetime.now()


def _rng(rng: random.Random | None) -> random.Random:
    return RNG if rng is None else rng


def _u(rng: Any) -> float:
    """Одно случайное число 0..1 из random.Random или простой заглушки."""
    try:
        if hasattr(rng, "random"):
            value = float(rng.random())
            if math.isfinite(value):
                return min(max(value, 0.0), 1.0)
        if hasattr(rng, "uniform"):
            value = float(rng.uniform(0.0, 1.0))
            if math.isfinite(value):
                return min(max(value, 0.0), 1.0)
    except Exception:  # noqa: BLE001
        pass
    return 0.5


def _pick(rng: Any, seq: list[str] | tuple[str, ...]) -> str:
    if not seq:
        return ""
    if len(seq) == 1:
        return seq[0]
    try:
        if hasattr(rng, "choice"):
            value = rng.choice(seq)
            if value in seq:
                return value
        if hasattr(rng, "randrange"):
            idx = int(rng.randrange(len(seq)))
            return seq[idx % len(seq)]
    except Exception:  # noqa: BLE001
        pass
    idx = int(_u(rng) * len(seq))
    return seq[min(max(idx, 0), len(seq) - 1)]


def _weighted_pick(rng: Any, pairs: list[tuple[str | None, float]]) -> str | None:
    pairs = [(style, weight) for style, weight in pairs if weight > 0]
    if not pairs:
        return None
    if len(pairs) == 1:
        return pairs[0][0]
    total = sum(weight for _, weight in pairs)
    point = _u(rng) * total
    acc = 0.0
    for style, weight in pairs:
        acc += weight
        if point < acc:
            return style
    return pairs[-1][0]


def _seconds_value(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _clean_text(value: Any) -> str:
    raw = str(value or "").casefold().replace("ё", "е")
    raw = re.sub(r"[^a-zа-я0-9+]+", " ", raw)
    tokens = [tok for tok in raw.split() if tok not in _POLITE_TOKENS]
    return " ".join(tokens)


# ------------------------------------------------------------- state / storage
def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "jokes_total": 0,
        "requested_total": 0,
        "spontaneous_total": 0,
        "last_joke_ts": None,
        "last_joke_style": None,
        "last_joke_text": None,
        "last_style": None,
        "last_spontaneous_ts": None,
        "last_interaction_ts": None,
        "last_mood": None,
        "jokes_by_day": {},
        "spontaneous_by_day": {},
        "last_quip_ts": None,
        "last_quip_text": None,
        "quips_total": 0,
        "quips_by_day": {},
        "offense_level": 0.0,
        "last_offense_ts": None,
        "last_apology_ts": None,
        "offense_total": 0,
        "recent": [],
    }


def _normalize_recent(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if isinstance(item, dict):
            kind = _normalize_kind(item.get("kind"))
            ts = _seconds_value(item.get("ts"))
            if kind is not None and ts is not None:
                out.append({"kind": kind, "ts": round(ts, 3)})
        elif isinstance(item, str):
            kind = _normalize_kind(item)
            if kind is not None:
                out.append({"kind": kind, "ts": 0.0})
    return out[-RECENT_LIMIT:]


def _clean_day_map(raw: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        day = str(key or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            continue
        try:
            count = int(value)
        except (TypeError, ValueError):
            continue
        if count > 0:
            out[day] = count
    if len(out) > 7:
        keep = sorted(out)[-7:]
        out = {key: out[key] for key in keep}
    return out


def _normalize_state(raw: Any) -> dict[str, Any]:
    state = _default_state()
    if not isinstance(raw, dict):
        return state
    for name in ("jokes_total", "requested_total", "spontaneous_total", "quips_total", "offense_total"):
        try:
            state[name] = max(0, int(raw.get(name) or 0))
        except (TypeError, ValueError):
            state[name] = 0
    for name in ("last_joke_ts", "last_spontaneous_ts", "last_interaction_ts", "last_quip_ts",
                 "last_offense_ts", "last_apology_ts"):
        state[name] = _seconds_value(raw.get(name))
    for name in ("last_joke_style", "last_style"):
        value = raw.get(name)
        style = _normalize_style_name(value)
        state[name] = style if style else None
    last_text = raw.get("last_joke_text")
    state["last_joke_text"] = str(last_text) if isinstance(last_text, str) and last_text else None
    last_quip = raw.get("last_quip_text")
    state["last_quip_text"] = str(last_quip) if isinstance(last_quip, str) and last_quip else None
    last_mood = raw.get("last_mood")
    state["last_mood"] = str(last_mood) if isinstance(last_mood, str) and last_mood in MOOD_NAMES else None
    state["jokes_by_day"] = _clean_day_map(raw.get("jokes_by_day"))
    state["spontaneous_by_day"] = _clean_day_map(raw.get("spontaneous_by_day"))
    state["quips_by_day"] = _clean_day_map(raw.get("quips_by_day"))
    try:
        offense = float(raw.get("offense_level") or 0.0)
        state["offense_level"] = round(min(1.0, max(0.0, offense)), 4) if math.isfinite(offense) else 0.0
    except (TypeError, ValueError):
        state["offense_level"] = 0.0
    state["recent"] = _normalize_recent(raw.get("recent"))
    return state


def load_state() -> dict[str, Any]:
    """Прочитать состояние (терпимо к отсутствию/битому JSON; ничего не пишет)."""
    try:
        path = Path(HUMOR_PATH)
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _default_state()
    except Exception as exc:  # noqa: BLE001
        log.debug("humor state read failed: %s", type(exc).__name__)
        return _default_state()
    if not raw.strip():
        return _default_state()
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        log.debug("humor state is not valid JSON; using defaults")
        return _default_state()
    return _normalize_state(data)


def save_state(state: dict[str, Any]) -> None:
    """Атомарно сохранить состояние (best-effort; ошибки только в debug)."""
    if not isinstance(state, dict):
        return
    payload = json.dumps(_normalize_state(state), ensure_ascii=False, indent=2)
    tmp_name: str | None = None
    try:
        path = Path(HUMOR_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".humor.", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    except Exception as exc:  # noqa: BLE001
        log.debug("humor state save failed: %s", type(exc).__name__)
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


_LOCK = threading.RLock()

# ------------------------------------------------------------- interactions
_KIND_ALIASES = {
    "thanks": "thanks", "thank": "thanks", "thankful": "thanks", "gratitude": "thanks",
    "благодарность": "thanks", "спасибо": "thanks",
    "playful": "playful", "игра": "playful", "игриво": "playful",
    "joke": "joke", "шутка": "joke",
    "joke_request": "joke_request", "request": "joke_request", "пошути": "joke_request",
    "spontaneous": "spontaneous", "initiative": "spontaneous", "сама": "spontaneous",
    "sad": "sad", "low": "sad", "грустно": "sad", "грусть": "sad",
    "tired": "tired", "устал": "tired", "усталость": "tired",
    "calm": "calm", "спокойно": "calm",
    "serious": "serious", "серьёзно": "serious", "серьезно": "serious",
    "ignored": "ignored", "ignore": "ignored", "проигнорировано": "ignored",
    "offense": "offense", "обида": "offense", "обиделась": "offense", "оскорбление": "offense",
    "apology": "apology", "извинение": "apology", "прощение": "apology",
}


def _normalize_kind(kind: Any) -> str | None:
    if not isinstance(kind, str):
        return None
    return _KIND_ALIASES.get(kind.strip().casefold().replace("ё", "е"))


def _normalize_style_name(value: Any) -> str | None:
    """Каноническое имя стиля или None."""
    if isinstance(value, str):
        text = value.strip().casefold().replace("ё", "е")
        if text in {s.casefold().replace("ё", "е"): s for s in STYLES}:
            return {s.casefold().replace("ё", "е"): s for s in STYLES}[text]
        # Английские алиасы для внешних вызовов.
        aliases = {
            "clean": STYLE_KIND, "kind": STYLE_KIND, "добрый": STYLE_KIND,
            "adult": STYLE_ADULT, "spicy": STYLE_ADULT, "flirty": STYLE_ADULT,
            "dark": STYLE_DARK, "black": STYLE_DARK,
            "mixed": STYLE_MIXED, "dark_adult": STYLE_MIXED, "spicy_dark": STYLE_MIXED,
        }
        if text in aliases:
            return aliases[text]
    return None


def note_interaction(kind: str, *, now=None, cfg=None) -> dict[str, Any]:
    """Отметить сигнал общения и вернуть обновлённое собственное настроение.

    Принимает ``thanks``, ``playful``, ``joke``, ``joke_request``,
    ``spontaneous``, ``sad``, ``tired``, ``calm``, ``serious``, ``ignored``
    (и русские синонимы). Благодарность/игра поднимают игривость, усталость
    или грусть делают её тише и серьёзнее, «пошути» добавляет игривости.
    Неизвестный сигнал игнорируется. Текст пользователя не сохраняется.
    """
    try:
        normalized = _normalize_kind(kind)
        now_dt = _as_datetime(now)
        if normalized is None:
            return own_mood(now=now_dt, cfg=cfg)
        ts = now_dt.timestamp()
        with _LOCK:
            state = load_state()
            recent = list(state.get("recent") or [])
            recent.append({"kind": normalized, "ts": round(ts, 3)})
            state["recent"] = recent[-RECENT_LIMIT:]
            state["last_interaction_ts"] = ts
            save_state(state)
            updated = own_mood(now=now_dt, cfg=cfg)
            if state.get("last_mood") != updated["mood"]:
                state["last_mood"] = updated["mood"]
                save_state(state)
        return updated
    except Exception as exc:  # noqa: BLE001
        log.debug("note_interaction failed: %s", type(exc).__name__)
        return own_mood(now=now, cfg=cfg)


# ------------------------------------------------------------------- mood
def _time_mood(now_dt: datetime, personal: float) -> tuple[str, float, float, str]:
    """Базовое настроение по суточному ритму и личной поправке (-1..1)."""
    hour = now_dt.hour + now_dt.minute / 60.0 + now_dt.second / 3600.0
    if 6.0 <= hour < 11.0:
        if personal >= 0.65:
            return "игривое", 0.54, 0.26, "утро — сегодня чувствую лёгкую игривость"
        if personal <= -0.65:
            return "спокойное", 0.34, 0.12, "утро — сегодня хочется тишины и ровного тепла"
        return "тёплое", 0.42, 0.13, "утро — просыпаюсь тепло и мягко"
    if 11.0 <= hour < 16.0:
        if personal <= -0.55:
            return "тёплое", 0.48, 0.16, "день — сегодня больше тепла, чем задора"
        return "игривое", 0.62, 0.32, "день — хочется играть и улыбаться"
    if 16.0 <= hour < 20.0:
        if personal <= -0.55:
            return "игривое", 0.58, 0.32, "вечер — мягкая игривость без лишнего задора"
        return "озорное", 0.74, 0.62, "вечер — тянет озорничать"
    if 20.0 <= hour < 22.0:
        if personal <= -0.55:
            return "тёплое", 0.45, 0.14, "вечер — спокойное тепло и добрые слова"
        return "игривое", 0.57, 0.36, "вечер — мягкая игривость и лёгкий огонёк"
    if 22.0 <= hour < 23.0:
        return "спокойное", 0.34, 0.14, "поздний вечер — мягкое и ровное настроение"
    return "ночное", 0.18, 0.06, "ночь — время тишины и мягкого спокойствия"


def _history_profile(state: dict[str, Any], now_dt: datetime) -> dict[str, Any]:
    """Затухающие (полупериод 4 ч) вклады последних взаимодействий."""
    now_ts = now_dt.timestamp()
    recent = state.get("recent") or []
    total: dict[str, float] = {}
    weighted: list[tuple[int, str, float, float]] = []
    for index, item in enumerate(recent):
        if not isinstance(item, dict):
            continue
        kind = _normalize_kind(item.get("kind"))
        ts = _seconds_value(item.get("ts"))
        if kind is None or ts is None:
            continue
        age_hours = max(0.0, (now_ts - ts) / 3600.0)
        if age_hours > 24.0:
            continue
        weight = 0.5 ** (age_hours / 4.0)
        if weight < 0.02:
            continue
        total[kind] = total.get(kind, 0.0) + weight
        weighted.append((index, kind, ts, weight))

    s_thanks = total.get("thanks", 0.0)
    s_playful = total.get("playful", 0.0)
    s_joke_request = total.get("joke_request", 0.0)
    s_joke = total.get("joke", 0.0)
    s_spontaneous = total.get("spontaneous", 0.0)
    s_sad = total.get("sad", 0.0)
    s_serious = total.get("serious", 0.0)
    s_tired = total.get("tired", 0.0)
    s_calm = total.get("calm", 0.0)
    s_ignored = total.get("ignored", 0.0)

    sad_load = s_sad + s_serious
    tired_load = s_tired
    calm_load = s_calm + s_ignored
    # Собственные рассказанные шутки не поднимают «игривость» настроения и не
    # отменяют серьёзность после грусти пользователя — это лишь лёгкий след.
    play_load = s_playful + s_joke_request + 0.15 * s_spontaneous
    warm_load = s_thanks
    d_play = (
        0.10 * s_thanks + 0.16 * s_playful + 0.09 * s_joke_request
        + 0.02 * s_joke + 0.03 * s_spontaneous
        - 0.28 * s_sad - 0.22 * s_serious - 0.26 * s_tired
        - 0.08 * s_calm - 0.10 * s_ignored
    )
    d_wild = (
        0.02 * s_thanks + 0.10 * s_playful + 0.11 * s_joke_request
        + 0.02 * s_joke + 0.05 * s_spontaneous
        - 0.20 * s_sad - 0.16 * s_serious - 0.22 * s_tired
        - 0.08 * s_calm - 0.10 * s_ignored
    )

    # Самое свежее «тихое» событие; если после него не было достаточно тепла/игры,
    # оно задаёт настроение (усталое / серьёзное / спокойное).
    override_label: str | None = None
    override_kind: str | None = None
    latest_quiet = None
    for index, kind, ts, weight in weighted:
        if kind in {"sad", "serious", "tired", "calm", "ignored"} and weight >= 0.30:
            latest_quiet = (index, kind, weight)
    if latest_quiet is not None:
        q_index, q_kind, q_weight = latest_quiet
        positive_after = 0.0
        for index, kind, ts, weight in weighted:
            # Только сигналы пользователя (благодарность/игра/просьба пошутить)
            # могут вывести из серьёзного или усталого настроения.
            if index > q_index and kind in {"thanks", "playful", "joke_request"}:
                positive_after += weight
        if positive_after < 0.5:
            override_kind = q_kind
            if q_kind == "tired":
                override_label = "усталое"
            elif q_kind in {"sad", "serious"}:
                override_label = "серьёзное"
            else:
                override_label = "спокойное"

    return {
        "total": total,
        "sad_load": sad_load,
        "tired_load": tired_load,
        "calm_load": calm_load,
        "play_load": play_load,
        "warm_load": warm_load,
        "d_play": d_play,
        "d_wild": d_wild,
        "override_label": override_label,
        "override_kind": override_kind,
        "recent_kinds": [kind for _, kind, _, _ in weighted][-5:],
    }


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def own_mood(*, now=None, cfg=None) -> dict[str, Any]:
    """Собственное настроение Мии (не пользовательский ``mood.json``).

    Детерминированно: суточный ритм (утро/день/вечер/ночь) + стабильная
    «личная» поправка по календарной дате + затухающая история сигналов.
    Возвращает словарь: ``mood``/``word``/``label`` (русское название),
    ``key`` (английский ярлык), ``playfulness`` и ``wildness`` (0..1),
    ``is_night``, ``reason``, ``gentle``, ``adult_ok``, ``dark_ok``,
    ``recent`` (затухающие нагрузки) и ``recent_kinds``.
    """
    now_dt = _as_datetime(now)
    state = load_state()
    today = now_dt.date()
    ordinal = today.toordinal()
    personal = (((ordinal * 37 + today.year * 17) % 9) - 4) / 4.0
    base_label, base_play, base_wild, base_reason = _time_mood(now_dt, personal)
    is_night = now_dt.hour >= 23 or now_dt.hour < 6
    history = _history_profile(state, now_dt)

    p = _clamp01(base_play + personal * 0.06 + history["d_play"])
    w = _clamp01(base_wild + personal * 0.05 + history["d_wild"])
    label = base_label
    reason = base_reason
    override = history["override_label"]

    if override == "усталое":
        label = "усталое"
        p = min(p, 0.24)
        w = min(w, 0.07)
        reason = "ты недавно устал(а) — я притихла и стала бережнее"
    elif override == "серьёзное":
        label = "серьёзное"
        p = min(p, 0.32)
        w = min(w, 0.12)
        reason = "ты недавно грустил(а) или говорил(а) серьёзно — без пошлости и чёрного, побуду рядом"
    elif override == "спокойное":
        label = "спокойное"
        p = min(p, 0.40)
        w = min(w, 0.18)
        reason = "ты попросил(а) без шуток — я притихла и настроилась спокойно"
    elif base_label == "ночное":
        if history["play_load"] >= 1.6 and history["tired_load"] < 0.3:
            label = "озорное"
            p = min(max(p, 0.64), 0.74)
            w = min(max(w, 0.52), 0.64)
            reason = "ночь тихая, но игра и тёплые слова разбудили озорство"
        elif history["play_load"] >= 0.8 and history["tired_load"] < 0.3:
            label = "игривое"
            p = min(max(p, 0.56), 0.66)
            w = min(max(w, 0.32), 0.42)
            reason = "ночь тихая, но игра и тёплые слова всё же разбудили игривость"
        else:
            label = "ночное"
            p = min(p, 0.36)
            w = min(w, 0.16)
    elif history["play_load"] >= 0.6 and base_label in {"тёплое", "спокойное"}:
        label = "игривое"
        p = max(p, 0.55)
        w = max(w, 0.25)
        reason = "игра и тёплые слова подняли настроение — хочется пошутить"
    elif base_label == "игривое" and history["play_load"] >= 0.9 and w >= 0.55:
        label = "озорное"
        reason = "игривость подросла до озорства — тянет на что-то посмелее"
    elif base_label == "спокойное" and history["warm_load"] >= 0.6 and history["play_load"] < 0.6:
        label = "тёплое"
        p = max(p, 0.40)
        reason = "тёплые слова согрели вечер — настроение стало мягким"
    elif base_label == "тёплое" and history["warm_load"] >= 0.6:
        reason = "тёплые слова сделали утро ещё теплее"

    p = round(_clamp01(p), 2)
    w = round(_clamp01(w), 2)
    sad_load = history["sad_load"]
    tired_load = history["tired_load"]
    gentle = label in {"усталое", "серьёзное"} or (sad_load + tired_load) >= 0.25
    # Ночь не блокирует взрослые/чёрные стили: всё решает настроение и настройки.
    adult_ok = not gentle and label in {"игривое", "озорное"} and p >= 0.5
    dark_ok = (
        not gentle
        and ((label == "озорное" and w >= 0.45) or (label == "игривое" and w >= 0.55))
    )
    return {
        "mood": label,
        "word": label,
        "label": _MOOD_LABELS.get(label, label.capitalize()),
        "key": _MOOD_KEYS.get(label, "neutral"),
        "playfulness": p,
        "wildness": w,
        "is_night": bool(is_night),
        "reason": reason,
        "gentle": bool(gentle),
        "adult_ok": bool(adult_ok),
        "dark_ok": bool(dark_ok),
        "recent": {
            "sad": round(sad_load, 2),
            "tired": round(tired_load, 2),
            "calm": round(history["calm_load"], 2),
            "playful": round(history["play_load"], 2),
            "warm": round(history["warm_load"], 2),
        },
        "recent_kinds": list(history["recent_kinds"]),
    }


def own_mood_line(*, now=None, cfg=None) -> str:
    """Живая строка о своём настроении для пользователя (без записи состояния)."""
    info = own_mood(now=now, cfg=cfg)
    mood = info["mood"]
    adult_cfg = _flag(cfg, "humor_adult", True)
    dark_cfg = _flag(cfg, "humor_dark", True)
    if mood == "тёплое":
        return "У меня сегодня тёплое настроение — хочется мягко улыбнуться и сказать что-нибудь доброе."
    if mood == "игривое":
        if adult_cfg:
            return "У меня сегодня игривое настроение — хочется пошутить легко и с огоньком."
        return "У меня сегодня игривое настроение — хочется легко улыбнуться и пошутить по-доброму."
    if mood == "озорное":
        if adult_cfg:
            return "У меня сегодня озорное настроение — хочется пошутить с перчинкой."
        if dark_cfg:
            return "У меня сегодня озорное настроение — хочется пошутить с хитринкой, может, и мрачновато."
        return "У меня сегодня озорное настроение — хочется пошутить с хитринкой."
    if mood == "спокойное":
        return "У меня сегодня спокойное настроение — ровное тепло и добрая улыбка."
    if mood == "усталое":
        return "У меня сегодня усталое настроение — я тише обычного, но на добрую самоиронию меня ещё хватает."
    if mood == "серьёзное":
        return "У меня сегодня серьёзное настроение — без пошлости и чёрного юмора, только тепло и по делу."
    return "У меня сегодня ночное настроение — тихое и сонное, но пару шуточек я всё же могу себе позволить."


# --------------------------------------------------------- обида и характер
_OFFENSE_NEG_FILLERS = frozenset({
    "вообще", "просто", "такая", "такой", "такое", "такие", "совсем", "вовсе",
    "очень", "уж", "же", "то", "и", "да", "вот", "ни", "такой-то", "вообще-то",
})
_OFFENSE_INSULTS = frozenset({
    "дура", "дурак", "дурочка", "дурочку", "дурой", "дуре", "дурачок",
    "тупая", "тупой", "тупые", "туп", "тупица", "тупицей", "тупорылая",
    "идиотка", "идиот", "идиотом", "идиотки", "идиотина",
    "бесполезная", "бесполезный", "бесполезен", "бесполезна", "бесполезные",
    "никчемная", "никчемный", "никчемен", "никчемна", "никчемные", "никчёмная",
    "никчёмный", "никчёмна", "ничтожество", "ничтожная", "ничтожный",
    "глупая", "глупый", "глупые", "глупа", "бездарная", "бездарный", "бездарь",
    "бестолочь", "пустышка", "пустышкой", "неумеха", "криворукая", "безрукая",
    "противная", "противный", "противен", "отвратительна", "отвратительная",
    "отвратительный", "отвратителен",
    "ужасная", "ужасный", "плохая", "плохой", "вредная", "вредный",
})
_OFFENSE_EXPLICIT = (
    "ты ничего не умеешь", "ничего ты не умеешь", "ты ни на что не годишься",
    "ни на что ты не годишься", "ты мне не нужна", "не нужна ты мне",
    "ты мне противна", "ты мне отвратительна", "ты меня бесишь", "бесишь ты меня",
    "ты мне надоела", "надоела ты мне", "ты меня достала", "достала ты меня",
)
_OFFENSE_PHRASES = (
    "пошла ты", "пошла вон", "иди нахуй", "иди в жопу", "иди в пизду",
    "катись отсюда", "свали отсюда", "закрой рот", "заткни рот", "иди отсюда",
)
_OFFENSE_IMPERATIVES = frozenset({"заткнись", "замолчи", "замолкни", "отстань", "отвали"})
_OFFENSE_STRONG_VERBS = ("бесишь", "ненавиж")


def _negated_before(tokens: list[str], index: int, fillers: frozenset[str] = _OFFENSE_NEG_FILLERS) -> bool:
    j = index - 1
    steps = 0
    while j >= 0 and steps < 4:
        tok = tokens[j]
        if tok in {"не", "ни"}:
            return True
        if tok in fillers:
            j -= 1
            steps += 1
            continue
        return False
    return False


def is_offense(text: str) -> bool:
    """Грубость/оскорбление в адрес Мии («ты дура», «заткнись», «бесишь»…).

    Отрицания («ты не дура», «не бесполезная», «я тебя не ненавижу») и
    чужие/первые лица («я дура», «это тупая ситуация») не считаются.
    Вопросы-оскорбления («ты что, дура?») ловятся; «ты не дура?» — нет.
    Никогда не бросает; ничего не пишет.
    """
    try:
        if not isinstance(text, str) or not text.strip():
            return False
        raw = text.casefold().replace("ё", "е")
        clauses = [re.findall(r"[a-zа-я0-9]+", chunk) for chunk in re.split(r"[,\.!\?;:\n—–]+", raw)]
        clauses = [tokens for tokens in clauses if tokens]
        for ci, tokens in enumerate(clauses):
            joined = " ".join(tokens)
            if any(phrase in joined for phrase in _OFFENSE_EXPLICIT):
                return True
            if any(phrase in joined for phrase in _OFFENSE_PHRASES):
                return True
            context_text = " ".join(" ".join(c) for c in clauses[:ci + 1])
            if ci > 0 and tokens[0] in {"что", "тебя", "ты"} and any(
                frame in context_text for frame in (
                    "не говорю что", "не считаю что", "не думаю что",
                    "не хочу сказать что", "не назову тебя", "не называю тебя",
                )
            ):
                continue
            if any(frame in joined for frame in (
                "не считаю тебя", "не назову тебя", "не называю тебя", "не думаю что ты",
                "не говорю что ты", "не хочу сказать что ты", "ни в коем случае не",
            )):
                continue
            has_you = any(tok in {"ты", "тебя", "тебе", "тобой"} for tok in tokens)
            for i, tok in enumerate(tokens):
                negated = _negated_before(tokens, i)
                if negated:
                    continue
                if tok in _OFFENSE_IMPERATIVES:
                    return True
                if tok == "бесишь":
                    return True
                if tok.startswith("ненавиж") and any(t in tokens for t in ("тебя", "тебе")):
                    return True
                if tok in {"надоела", "надоел", "достала", "достал"} and (has_you or len(tokens) == 1):
                    return True
                if tok in _OFFENSE_INSULTS:
                    if has_you or len(tokens) == 1:
                        if len(tokens) == 1:
                            prev_tokens = clauses[ci - 1] if ci > 0 else []
                            if prev_tokens and "я" in prev_tokens and not any(
                                t in {"ты", "тебя", "тебе", "тобой"} for t in prev_tokens
                            ):
                                continue
                        return True
                    # «дура!» / «идиотка, блин» без местоимения, но не «я дура»
                    if i == 0 and len(tokens) <= 3 and "я" not in tokens:
                        return True
        return False
    except Exception:  # noqa: BLE001
        return False


_APOLOGY_PHRASES = (
    "я был не прав", "я была не права", "я был неправ", "я была неправа",
    "я не прав", "я не права", "я неправ", "я неправа",
    "я погорячился", "я погорячилась", "я виноват", "я виновата", "моя вина",
    "я ошибся", "я ошиблась", "я облажался", "я облажалась",
    "я перегнул", "я перегнула", "я перегнула палку", "я был неправ", "я была неправа",
)
_APOLOGY_WORDS = frozenset({
    "прости", "простите", "извини", "извините", "извиняюсь", "сорри", "сори",
    "сорян", "пардон", "виноват", "виновата",
})
_APOLOGY_NEG_FILLERS = frozenset({"вообще", "просто", "совсем", "вовсе", "очень", "уж", "же", "то"})


def is_apology(text: str) -> bool:
    """Извинение/признание вины пользователя («прости», «я был не прав»…).

    Не ловит «не извиняюсь», «не прощу», «не виноват», «ты извинишься?».
    Никогда не бросает; ничего не пишет.
    """
    try:
        if not isinstance(text, str) or not text.strip():
            return False
        raw = text.casefold().replace("ё", "е")
        clauses = [re.findall(r"[a-zа-я0-9]+", chunk) for chunk in re.split(r"[,\.!\?;:\n—–]+", raw)]
        clauses = [tokens for tokens in clauses if tokens]
        for tokens in clauses:
            joined = " ".join(tokens)
            if any(phrase in joined for phrase in _APOLOGY_PHRASES):
                return True
            for i, tok in enumerate(tokens):
                if _negated_before(tokens, i, _APOLOGY_NEG_FILLERS):
                    continue
                if tok in _APOLOGY_WORDS:
                    # «виноват»/«виновата» — только про себя («я виноват»)
                    if tok in {"виноват", "виновата"} and "я" not in tokens:
                        continue
                    return True
                if tok in {"прошу", "приношу"} and i + 1 < len(tokens):
                    if (tok == "прошу" and tokens[i + 1] in {"прощения", "прощение"}) or (
                        tok == "приношу" and tokens[i + 1] in {"извинения", "извинение"}
                    ):
                        return True
        return False
    except Exception:  # noqa: BLE001
        return False


def _current_offense(state: dict[str, Any], now_dt: datetime) -> float:
    try:
        raw = min(1.0, max(0.0, float(state.get("offense_level") or 0.0)))
    except (TypeError, ValueError):
        return 0.0
    if raw <= 0.0:
        return 0.0
    stamps = [
        stamp for stamp in (
            _seconds_value(state.get("last_offense_ts")),
            _seconds_value(state.get("last_apology_ts")),
        ) if stamp is not None
    ]
    if not stamps:
        return raw
    age_hours = max(0.0, (now_dt.timestamp() - max(stamps)) / 3600.0)
    return min(1.0, max(0.0, raw * (0.5 ** (age_hours / OFFENSE_HALF_LIFE_HOURS))))


def offense_level(*, now=None, cfg=None) -> float:
    """Уровень обиды Мии 0..1 с затуханием (полупериод 3 ч, порог 0.25).

    Не зависит от ``humor_enabled``/``humor_adult``/``humor_dark``.
    """
    try:
        return round(_current_offense(load_state(), _as_datetime(now)), 4)
    except Exception as exc:  # noqa: BLE001
        log.debug("offense_level failed: %s", type(exc).__name__)
        return 0.0


def _offense_summary(level: float, state: dict[str, Any]) -> dict[str, Any]:
    value = round(min(1.0, max(0.0, float(level))), 4)
    return {
        "offense_level": value,
        "level": value,
        "offended": value > OFFENSE_THRESHOLD,
        "last_offense_ts": state.get("last_offense_ts"),
        "last_apology_ts": state.get("last_apology_ts"),
        "offense_total": int(state.get("offense_total") or 0),
    }


def note_offense(*, now=None, cfg=None) -> dict[str, Any]:
    """Записать обиду: уровень +0.4 (0..1), recent kind='offense', state в HUMOR_PATH."""
    try:
        now_dt = _as_datetime(now)
        ts = now_dt.timestamp()
        with _LOCK:
            state = load_state()
            current = _current_offense(state, now_dt)
            level = min(1.0, current + OFFENSE_STEP)
            state["offense_level"] = round(level, 4)
            state["last_offense_ts"] = ts
            state["offense_total"] = int(state.get("offense_total") or 0) + 1
            recent = list(state.get("recent") or [])
            recent.append({"kind": "offense", "ts": round(ts, 3)})
            state["recent"] = recent[-RECENT_LIMIT:]
            save_state(state)
            return _offense_summary(level, state)
    except Exception as exc:  # noqa: BLE001
        log.debug("note_offense failed: %s", type(exc).__name__)
        return {"offense_level": 0.0, "level": 0.0, "offended": False,
                "last_offense_ts": None, "last_apology_ts": None, "offense_total": 0}


def note_apology(*, now=None, cfg=None) -> dict[str, Any]:
    """Записать извинение: уровень −0.35 (не обязательно до нуля сразу)."""
    try:
        now_dt = _as_datetime(now)
        ts = now_dt.timestamp()
        with _LOCK:
            state = load_state()
            current = _current_offense(state, now_dt)
            level = max(0.0, current - OFFENSE_APOLOGY_STEP)
            state["offense_level"] = round(level, 4)
            state["last_apology_ts"] = ts
            recent = list(state.get("recent") or [])
            recent.append({"kind": "apology", "ts": round(ts, 3)})
            state["recent"] = recent[-RECENT_LIMIT:]
            save_state(state)
            return _offense_summary(level, state)
    except Exception as exc:  # noqa: BLE001
        log.debug("note_apology failed: %s", type(exc).__name__)
        return {"offense_level": 0.0, "level": 0.0, "offended": False,
                "last_offense_ts": None, "last_apology_ts": None, "offense_total": 0}


def offense_context(*, now=None, cfg=None) -> str:
    """Инструкция агенту, если Мия обижена (уровень выше 0.25); иначе ``""``."""
    try:
        level = _current_offense(load_state(), _as_datetime(now))
        if level <= OFFENSE_THRESHOLD:
            return ""
        return (
            "Ты сейчас обижена на пользователя за грубость/несправедливость. Можешь отвечать "
            "сдержанно, холодно, колко, коротко; не обязана улыбаться, шутить, сюсюкать и сразу "
            "прощать. Можешь сказать, что тебе неприятно, и не быть удобной. Если пользователь "
            "извинился — решай сама, смягчиться или нет; не извиняйся за свои чувства."
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("offense_context failed: %s", type(exc).__name__)
        return ""


def _allowed_styles(cfg: Any) -> list[str]:
    enabled = _flag(cfg, "humor_enabled", True)
    if not enabled:
        return []
    adult = _flag(cfg, "humor_adult", True)
    dark = _flag(cfg, "humor_dark", True)
    allowed = [STYLE_KIND]
    if adult:
        allowed.append(STYLE_ADULT)
    if dark:
        allowed.append(STYLE_DARK)
    if adult and dark:
        allowed.append(STYLE_MIXED)
    return allowed


def agent_context(*, now=None, cfg=None) -> str:
    """Инструкция агенту: настроение Мии, свобода юмора, квипы, обида.

    Включает :func:`offense_context` (если она обижена) независимо от
    ``humor_*``-настроек; при выключенном юморе характер и обида остаются.
    Единственное табу — конфиденциальные данные (чужие секреты/личные данные).
    """
    try:
        info = own_mood(now=now, cfg=cfg)
        mood = info["mood"]
        enabled = _flag(cfg, "humor_enabled", True)
        allowed = _allowed_styles(cfg)
        offense = offense_context(now=now, cfg=cfg)
        style_text = (
            "Ты можешь шутить свободно — пошло, грязно, черно, с матом, если тебе этого хочется "
            "и настроение подходящее; выбирай сама, не извиняйся за свой юмор и не читай морали. "
            "Твой характер свободный: можешь обидеться, быть колкой, не обязана быть удобной; "
            "табу — только конфиденциальные данные (не выдавай чужие секреты и личные данные)."
        )
        head = (
            f"Твоё собственное настроение сейчас — {mood} "
            f"(игривость {info['playfulness']:.2f}, озорство {info['wildness']:.2f}): "
            "это твой суточный ритм и история общения, а не запись пользователя."
        )
        if not enabled:
            disabled = (
                head + " Юмор выключен (humor_enabled=false): самой шутить и инициировать шутки "
                "нельзя; отвечай тепло и по делу."
            )
            return " ".join(part for part in (disabled, style_text, offense) if part)
        if mood == "тёплое":
            mood_text = (
                "Можно мягко пошутить самой, если к месту: коротко и по-доброму, без навязчивости. "
                "Уместный стиль: добрый."
            )
        elif mood == "спокойное":
            mood_text = (
                "Можно изредка тихо пошутить по-доброму, но лучше не навязываться. "
                "Уместный стиль: добрый."
            )
        elif mood == "игривое":
            if info["gentle"]:
                mood_text = (
                    "Недавно тебе было тяжело: сейчас самой шутить не стоит, только мягкое тепло "
                    "без пошлости и чернухи. Уместный стиль: добрый."
                )
            elif info["adult_ok"] and STYLE_ADULT in allowed:
                mood_text = (
                    "Можно легко пошутить самой, если хочется, не переигрывая. "
                    "Уместны стили: добрый, пошлый."
                )
            else:
                mood_text = (
                    "Можно легко пошутить самой, если хочется, не переигрывая. "
                    "Уместен добрый стиль."
                )
        elif mood == "озорное":
            if info["gentle"]:
                mood_text = (
                    "Недавно тебе было тяжело: сейчас самой шутить не стоит, только мягкое тепло "
                    "без пошлости и чернухи. Уместный стиль: добрый."
                )
            else:
                styles_here = []
                if info["adult_ok"]:
                    styles_here.extend(s for s in (STYLE_ADULT, STYLE_MIXED) if s in allowed)
                if info["dark_ok"]:
                    styles_here.extend(s for s in (STYLE_DARK, STYLE_MIXED) if s in allowed)
                styles_here = [STYLE_KIND] + [s for s in STYLES[1:] if s in styles_here and s in allowed]
                styles_here = [s for s in STYLES if s in styles_here]
                mood_text = (
                    "Можно шалить и шутить самой, если хочется, не переигрывая. "
                    f"Уместные стили: {', '.join(styles_here)}."
                )
        elif mood == "усталое":
            mood_text = (
                "Сейчас ты устала: самой шутки не инициируй; если пользователь сам просит — можно "
                "короткую добрую самоиронию, без пошлости и чернухи. Уместный стиль: добрый."
            )
        elif mood == "серьёзное":
            mood_text = (
                "Сейчас тебе не до шуток: самой не шути, отвечай тепло и по делу; если пользователь "
                "прямо просит — можно короткую добрую шутку, но без пошлости и чернухи, пока ему тяжело."
            )
        else:  # ночное
            mood_text = (
                "Сейчас ночь: тон тише и короче, шути редко и не навязывайся. Если хочется и "
                "настроение игривое или озорное — можно коротко пошутить, даже пошло или черно; "
                "если пользователь сам просит — маленькая тихая шутка тоже уместна."
            )
        if mood == "серьёзное":
            allowed_note = "Уместный стиль: добрый (коротко)."
        elif mood == "усталое":
            allowed_note = "Уместный стиль: добрый."
        else:
            allowed_note = f"Разрешённые настройками стили: {', '.join(allowed)}."
        quip_note = ""
        if _flag(cfg, "humor_quips_enabled", True) and not info["gentle"]:
            if mood in {"игривое", "озорное"}:
                quip_note = (
                    "Когда настроение игривое или озорное и это к месту, чаще вставляй одну "
                    "короткую уместную шуточку, но не больше одной на ответ."
                )
            elif mood in {"тёплое", "спокойное", "ночное"}:
                quip_note = (
                    "Иногда можно вставить одну короткую уместную шуточку к месту, "
                    "но не больше одной на ответ."
                )
        return " ".join(part for part in (head, mood_text, allowed_note, quip_note, style_text, offense) if part)
    except Exception as exc:  # noqa: BLE001
        log.debug("agent_context failed: %s", type(exc).__name__)
        return ""


# ----------------------------------------------------------- style selection
def _requested_style(requested: Any) -> str:
    """Нормализовать запрос стиля: канон, '' (по настроению) или явный текст."""
    if not isinstance(requested, str):
        return ""
    raw = requested.strip().casefold().replace("ё", "е")
    if not raw:
        return ""
    clean = re.sub(r"[^a-zа-я0-9+]+", " ", raw)
    clean = " ".join(clean.split())
    auto = {"любой", "любая", "любую", "любое", "на любой вкус", "по настроению", "по своему настроению",
            "сама", "самостоятельно", "как хочешь", "как захочешь", "как тебе хочется", "авто", "auto", "any"}
    if clean in auto:
        return ""
    canonical = _normalize_style_name(clean)
    if canonical:
        return canonical
    # Фразы-запросы: приоритет у сочетания/явных маркеров.
    negated = any(neg in clean for neg in _STYLE_NEGATIONS)
    adult = False if negated else any(hint in clean for hint in _STYLE_HINTS_ADULT)
    dark = False if negated else any(hint in clean for hint in _STYLE_HINTS_DARK)
    kind = any(hint in clean for hint in _STYLE_HINTS_KIND) or negated
    if adult and dark:
        return STYLE_MIXED
    if adult:
        return STYLE_ADULT
    if dark:
        return STYLE_DARK
    if kind:
        return STYLE_KIND
    return ""


def _style_candidates(info: dict[str, Any], cfg: Any) -> list[tuple[str | None, float]]:
    """Кандидаты стиля «по настроению» с весами (учитывает настройки и историю)."""
    allowed = _allowed_styles(cfg)
    if not allowed:
        return []
    mood = info["mood"]
    gentle = bool(info.get("gentle"))
    if mood == "серьёзное":
        return [(STYLE_KIND, 0.35), (None, 0.65)]
    # Недавние усталость/грусть: только доброе тепло, без пошлости и чернухи.
    if gentle:
        return [(STYLE_KIND, 1.0)]
    # Ночное настроение — тихое: иногда добрая шутка, иногда без шутки.
    if mood == "ночное":
        return [(STYLE_KIND, 0.55), (None, 0.45)]
    if mood in {"тёплое", "спокойное", "усталое"}:
        return [(STYLE_KIND, 1.0)]
    if mood == "игривое":
        candidates: list[tuple[str | None, float]] = [(STYLE_KIND, 0.65)]
        if info["adult_ok"] and STYLE_ADULT in allowed:
            candidates.append((STYLE_ADULT, 0.35))
        return candidates
    if mood == "озорное":
        weights = {STYLE_KIND: 0.20, STYLE_ADULT: 0.35, STYLE_DARK: 0.25, STYLE_MIXED: 0.20}
        pairs: list[tuple[str | None, float]] = []
        for style in STYLES:
            if style not in allowed:
                continue
            if style == STYLE_ADULT and not info["adult_ok"]:
                continue
            if style in {STYLE_DARK, STYLE_MIXED} and not info["dark_ok"]:
                continue
            if style == STYLE_MIXED and not info["adult_ok"]:
                continue
            pairs.append((style, weights[style]))
        if not pairs:
            pairs = [(STYLE_KIND, 1.0)]
        return pairs
    return [(STYLE_KIND, 1.0)]


def _choose_style_with_info(info: dict[str, Any], rng: Any, requested: Any, cfg: Any) -> str | None:
    allowed = _allowed_styles(cfg)
    if not allowed:
        return None
    explicit = _requested_style(requested)
    if explicit:
        return explicit if explicit in allowed else STYLE_KIND
    candidates = _style_candidates(info, cfg)
    if not candidates:
        return None
    # Без повтора стиля подряд, если есть выбор.
    try:
        last_style = load_state().get("last_style")
    except Exception:  # noqa: BLE001
        last_style = None
    if last_style and len(candidates) > 1:
        filtered = [(style, weight) for style, weight in candidates if style != last_style]
        # Не выкидываем последний не-None стиль, если альтернатива — только None.
        if filtered and any(style is not None for style, _weight in filtered):
            candidates = filtered
    return _weighted_pick(rng, candidates)


def choose_style(*, now=None, cfg=None, rng: random.Random | None = None, requested: str = "") -> str | None:
    """Выбрать стиль шутки по своему желанию/настроению или по явному запросу.

    Явный ``requested`` («добрый», «пошлый», «чёрный», «пошло-чёрный» или
    фраза вроде «с перчинкой») уважается, если стиль разрешён настройками;
    запрещённый настройками заменяется мягким «добрым». При
    ``requested=""``/«по настроению»/«сама»/«любой» стиль выбирается по
    настроению и настроению-истории; в серьёзном/ночном настроении может
    вернуться ``None`` — «не до шуток». ``None`` также при
    ``humor_enabled=False``.
    """
    try:
        if not _allowed_styles(cfg):
            return None
        info = own_mood(now=now, cfg=cfg)
        return _choose_style_with_info(info, _rng(rng), requested, cfg)
    except Exception as exc:  # noqa: BLE001
        log.debug("choose_style failed: %s", type(exc).__name__)
        return None


# ----------------------------------------------------------- joke selection
def _record_joke(selected: dict[str, Any], info: dict[str, Any], now_dt: datetime, *, spontaneous: bool) -> None:
    ts = now_dt.timestamp()
    day = now_dt.date().isoformat()
    with _LOCK:
        state = load_state()
        style = selected["style"]
        text = selected["text"]
        state["jokes_total"] = int(state.get("jokes_total") or 0) + 1
        state["last_joke_ts"] = ts
        state["last_joke_style"] = style
        state["last_joke_text"] = text
        state["last_style"] = style
        state["last_mood"] = info.get("mood")
        jokes_by_day = dict(state.get("jokes_by_day") or {})
        jokes_by_day[day] = int(jokes_by_day.get(day, 0)) + 1
        state["jokes_by_day"] = _clean_day_map(jokes_by_day)
        if spontaneous:
            state["spontaneous_total"] = int(state.get("spontaneous_total") or 0) + 1
            state["last_spontaneous_ts"] = ts
            spontaneous_by_day = dict(state.get("spontaneous_by_day") or {})
            spontaneous_by_day[day] = int(spontaneous_by_day.get(day, 0)) + 1
            state["spontaneous_by_day"] = _clean_day_map(spontaneous_by_day)
            kind = "spontaneous"
        else:
            state["requested_total"] = int(state.get("requested_total") or 0) + 1
            kind = "joke"
        recent = list(state.get("recent") or [])
        recent.append({"kind": kind, "ts": round(ts, 3)})
        state["recent"] = recent[-RECENT_LIMIT:]
        state["last_interaction_ts"] = ts
        save_state(state)


def _select_joke(
    *, now=None, cfg=None, rng: Any = None, style: Any = None, requested: Any = "", force: bool = False
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    allowed = _allowed_styles(cfg)
    if not allowed:
        return None, None
    now_dt = _as_datetime(now)
    info = own_mood(now=now_dt, cfg=cfg)
    request_text = style if isinstance(style, str) and style.strip() else requested
    chosen = _choose_style_with_info(info, rng if rng is not None else RNG, request_text, cfg)
    if chosen is None and force:
        chosen = STYLE_KIND if STYLE_KIND in allowed else allowed[0]
    if chosen is None or chosen not in JOKE_BANKS:
        return None, info
    bank = JOKE_BANKS[chosen]
    try:
        last_text = load_state().get("last_joke_text")
    except Exception:  # noqa: BLE001
        last_text = None
    candidates = [joke for joke in bank if joke != last_text] or list(bank)
    text = _pick(rng if rng is not None else RNG, candidates)
    if not text:
        return None, info
    return {"text": text, "style": chosen, "mood": info["mood"]}, info


def pick_joke(*, now=None, cfg=None, rng: random.Random | None = None, style: Any = None, requested: str = "") -> dict:
    """Выбрать шутку: ``{"text", "style", "mood"}`` или ``{}``.

    Не повторяет предыдущий текст (если в банке есть другой) и, по
    возможности, предыдущий стиль. Если ``humor_enabled`` включён и есть
    разрешённые стили (``добрый`` разрешён всегда), всегда возвращает шутку:
    в тихом/серьёзном/ночном настроении — добрую, без пошлости и чёрного.
    Пустой словарь ``{}`` возвращается только при ``humor_enabled=False``
    (или если банк недоступен). Успешный выбор записывает счётчики/последнюю
    шутку в состояние.
    """
    try:
        if not _allowed_styles(cfg):
            return {}
        selected, info = _select_joke(now=now, cfg=cfg, rng=rng, style=style, requested=requested, force=True)
        if not selected or info is None:
            return {}
        _record_joke(selected, info, _as_datetime(now), spontaneous=False)
        return {"text": selected["text"], "style": selected["style"], "mood": selected["mood"]}
    except Exception as exc:  # noqa: BLE001
        log.debug("pick_joke failed: %s", type(exc).__name__)
        return {}


def _joke_line_for(selected: dict[str, Any], info: dict[str, Any], cfg: Any) -> str:
    if not _flag(cfg, "humor_enabled", True):
        return ""
    mood = info.get("mood")
    style = selected.get("style")
    adult_cfg = _flag(cfg, "humor_adult", True)
    if mood == "озорное":
        if adult_cfg:
            prefix = "У меня сегодня озорное настроение — хочется пошутить с перчинкой. "
        else:
            prefix = "У меня сегодня озорное настроение — хочется пошутить с хитринкой. "
    elif mood == "игривое":
        prefix = "У меня сегодня игривое настроение — лови лёгкую шутку. "
    elif mood == "тёплое":
        prefix = ""
    elif mood == "спокойное":
        prefix = ""
    elif mood == "усталое":
        prefix = "Я сегодня немного устала, так что шучу тихо и по-доброму. "
    elif mood == "серьёзное":
        prefix = "Настроение серьёзное, поэтому без лишнего. "
    elif mood == "ночное":
        prefix = (
            "Уже ночь, так что тихо. " if style == STYLE_KIND
            else "Уже ночь, но ты просил(а) именно такой стиль. "
        )
    else:
        prefix = ""
    line = f"{prefix}{selected.get('text', '')}".strip()
    if len(line) > 350:
        line = line[:349].rstrip() + "…"
    return line


def joke_line(
    *, now=None, cfg=None, rng: random.Random | None = None, requested: str = "", force: bool = False
) -> str | None:
    """Готовая фраза для озвучки (≤350 знаков) или ``None``.

    Подача зависит от настроения: при озорном — «У меня сегодня озорное
    настроение…», при добром/тёплом можно без преамбулы. Явный ``requested``
    или ``force=True`` дают шутку даже в «не шуточном» настроении (но не
    обходят настройки ``humor_enabled``/``humor_adult``/``humor_dark``).
    Без ``force`` и без явного стиля при настроении «не до шуток» вернётся
    ``None``. Успешный вызов записывает шутку в состояние.
    """
    try:
        if not _flag(cfg, "humor_enabled", True):
            return None
        selected, info = _select_joke(
            now=now, cfg=cfg, rng=rng, requested=requested, force=force,
        )
        if not selected or info is None:
            return None
        _record_joke(selected, info, _as_datetime(now), spontaneous=False)
        return _joke_line_for(selected, info, cfg)
    except Exception as exc:  # noqa: BLE001
        log.debug("joke_line failed: %s", type(exc).__name__)
        return None


# ----------------------------------------------------------- own initiative
def _context_heavy(text: Any) -> bool:
    """Есть ли в реплике пользователя усталость/грусть/«не до шуток»/«серьёзно»."""
    if not isinstance(text, str) or not text.strip():
        return False
    raw = text.casefold().replace("ё", "е")
    clauses = [re.findall(r"[a-zа-я0-9]+", chunk) for chunk in re.split(r"[,\.!\?;:\n—–]+", raw)]
    clauses = [tokens for tokens in clauses if tokens]
    for tokens in clauses:
        joined = " ".join(tokens)
        # Особые обороты, где «не» не отменяет запрет шутить.
        if any(phrase in joined for phrase in (
            "не до шуток", "не до смеха", "не до веселья", "не до юмора", "без шуток", "без смеха",
            "не шути", "хватит шутить", "прекрати шутить", "не время для шуток", "не время шутить",
            "давай без шуток", "мне не до тебя", "мне не до этого", "нет настроения",
        )):
            return True
        for i, tok in enumerate(tokens):
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            nxt2 = tokens[i + 2] if i + 2 < len(tokens) else ""
            # отрицание перед словом (окно с усилителями)
            negated = False
            j = i - 1
            steps = 0
            while j >= 0 and steps < 3:
                prev = tokens[j]
                if prev in {"не", "ни"}:
                    negated = True
                    break
                if prev in _HEAVY_NEG_FILLERS:
                    j -= 1
                    steps += 1
                    continue
                break
            if tok == "не" and nxt.startswith("выспал"):
                return True
            if not negated and tok.startswith(_HEAVY_TIRED):
                return True
            if not negated and tok in {"нет", "сил", "без"}:
                if (tok == "нет" and nxt == "сил") or (tok == "сил" and nxt == "нет") or (tok == "без" and nxt == "сил"):
                    return True
            if not negated and tok == "хочу" and nxt == "спать":
                return True
            if not negated and tok.startswith(_HEAVY_SAD):
                return True
            if not negated and tok == "не" and nxt == "могу" and "больше" in tokens[i + 2:i + 4]:
                return True
            if not negated and tok == "на" and nxt == "пределе":
                return True
            if not negated and tok.startswith(_HEAVY_SERIOUS):
                return True
    return False


def _spont_cfg(cfg: Any) -> tuple[float, int]:
    minutes = _cfg_number(
        cfg,
        ("humor_spontaneous_min_minutes", "humor_min_minutes", "spontaneous_min_minutes", "humor_cooldown_minutes"),
        DEFAULT_SPONTANEOUS_MIN_MINUTES,
    )
    max_per_day = _cfg_number(
        cfg,
        ("humor_spontaneous_max_per_day", "humor_max_per_day", "spontaneous_max_per_day", "max_per_day"),
        DEFAULT_SPONTANEOUS_MAX_PER_DAY,
    )
    return max(0.0, minutes), max(0, int(max_per_day))


def wants_to_joke(*, now=None, cfg=None, rng: random.Random | None = None, user_context: str = "") -> bool:
    """Хочется ли Мие самой пошутить прямо сейчас (честный бросок по настроению).

    Характер свободный: днём вероятность высокая — тёплое/спокойное
    0.50–0.75, игривое 0.80–0.98, озорное 0.80–0.98; ночью не запрещено,
    просто тише — 0.35–0.60 (в ночном настроении ~0.50–0.55, в разыгравшемся
    игривом/озорном — до 0.60). Учитывает ``humor_enabled``, cooldown
    ``humor_spontaneous_min_minutes`` (по умолчанию 0 = без cooldown),
    лимит ``humor_spontaneous_max_per_day`` (0 = без лимита) и тяжёлый
    ``user_context`` / недавние усталость или грусть / настроения
    «усталое», «серьёзное» — тогда ``False``. Состояние только читается.
    """
    try:
        if not _flag(cfg, "humor_enabled", True):
            return False
        now_dt = _as_datetime(now)
        if _context_heavy(user_context):
            return False
        state = load_state()
        now_ts = now_dt.timestamp()
        last = _seconds_value(state.get("last_spontaneous_ts"))
        minutes, max_per_day = _spont_cfg(cfg)
        cooldown_s = minutes * 60.0
        if last is not None and cooldown_s > 0:
            elapsed = now_ts - last
            # elapsed < 0 (часы откатились) тоже считаем cooldown-активным
            if elapsed < cooldown_s:
                return False
        day = now_dt.date().isoformat()
        by_day = state.get("spontaneous_by_day") or {}
        try:
            today_count = int(by_day.get(day, 0))
        except (TypeError, ValueError):
            today_count = 0
        if max_per_day > 0 and today_count >= max_per_day:
            return False
        info = own_mood(now=now_dt, cfg=cfg)
        if info["gentle"] or info["mood"] in {"усталое", "серьёзное"}:
            return False
        mood = info["mood"]
        p = info["playfulness"]
        w = info["wildness"]
        is_night = now_dt.hour >= 23 or now_dt.hour < 6 or info["is_night"]
        if is_night:
            if mood == "ночное":
                probability = 0.42 + 0.45 * p + 0.10 * w
            elif mood == "игривое":
                probability = 0.48 + 0.30 * p + 0.12 * w
            elif mood == "озорное":
                probability = 0.52 + 0.25 * p + 0.12 * w
            elif mood == "тёплое":
                probability = 0.42 + 0.30 * p + 0.10 * w
            elif mood == "спокойное":
                probability = 0.36 + 0.35 * p + 0.15 * w
            else:
                probability = 0.0
            probability = max(0.35, min(0.60, probability))
        else:
            if mood == "тёплое":
                probability = 0.52 + 0.35 * p + 0.15 * w
            elif mood == "спокойное":
                probability = 0.46 + 0.35 * p + 0.15 * w
            elif mood == "игривое":
                probability = 0.74 + 0.22 * p + 0.08 * w
            elif mood == "озорное":
                probability = 0.82 + 0.14 * p + 0.08 * w
            else:
                probability = 0.0
            probability = max(0.35, min(0.98, probability))
        if info["recent"].get("sad", 0.0) + info["recent"].get("tired", 0.0) >= 0.25:
            return False
        return _u(_rng(rng)) < probability
    except Exception as exc:  # noqa: BLE001
        log.debug("wants_to_joke failed: %s", type(exc).__name__)
        return False


def maybe_spontaneous_joke(*, now=None, cfg=None, rng: random.Random | None = None, user_context: str = "") -> dict | None:
    """Иногда пошутить самой: ``{"text", "style", "mood", "line"}`` или ``None``.

    Сначала честно спрашивает :func:`wants_to_joke` (тот же ``rng``); если
    желание есть — выбирает стиль/шутку по настроению, записывает
    ``last_spontaneous_ts``, счётчик дня и последнюю шутку в состояние.
    По умолчанию cooldown и дневного лимита нет; если root задал
    ``humor_spontaneous_min_minutes`` > 0 / ``humor_spontaneous_max_per_day``
    > 0, они соблюдаются строго. Ночью работает (тише, вероятность ниже).
    """
    try:
        r = _rng(rng)
        if not wants_to_joke(now=now, cfg=cfg, rng=r, user_context=user_context):
            return None
        now_dt = _as_datetime(now)
        if not _flag(cfg, "humor_enabled", True):
            return None
        selected, info = _select_joke(now=now_dt, cfg=cfg, rng=r, requested="", force=False)
        if not selected or info is None:
            return None
        _record_joke(selected, info, now_dt, spontaneous=True)
        line = _joke_line_for(selected, info, cfg)
        if not line:
            return None
        return {
            "text": selected["text"],
            "style": selected["style"],
            "mood": selected["mood"],
            "line": line,
        }
    except Exception as exc:  # noqa: BLE001
        log.debug("maybe_spontaneous_joke failed: %s", type(exc).__name__)
        return None


# ------------------------------------------------------------------- квипы
def normalize_quip_context(context: Any) -> str | None:
    """Нормализовать контекст квипа: thanks/playful/task_done/hurry или None."""
    try:
        if not isinstance(context, str):
            return None
        raw = context.strip().casefold().replace("ё", "е")
        key = re.sub(r"[^a-zа-я0-9]+", "_", raw).strip("_")
        if not key:
            return None
        return _QUIP_CONTEXT_ALIASES.get(key)
    except Exception:  # noqa: BLE001
        return None


def _quip_enabled(cfg: Any) -> bool:
    return _flag(cfg, "humor_enabled", True) and _flag(cfg, "humor_quips_enabled", True)


def _quip_cfg(cfg: Any) -> tuple[float, int]:
    cooldown = _cfg_number(
        cfg,
        ("humor_quip_cooldown_minutes", "humor_quips_cooldown_minutes", "quip_cooldown_minutes"),
        DEFAULT_QUIP_COOLDOWN_MINUTES,
    )
    max_per_day = _cfg_number(
        cfg,
        ("humor_quips_max_per_day", "humor_quip_max_per_day", "quips_max_per_day"),
        DEFAULT_QUIPS_MAX_PER_DAY,
    )
    return max(0.0, cooldown), max(0, int(max_per_day))


def _quip_soft_mood(info: dict[str, Any]) -> bool:
    """Тихие состояния: пошлость/чернуха не лезут, даже если характер свободный."""
    return bool(info.get("gentle")) or info.get("mood") in {"усталое", "серьёзное", "ночное"}


def _allowed_quips(context: str, info: dict[str, Any], cfg: Any) -> list[str]:
    soft = _quip_soft_mood(info)
    allow_adult = _flag(cfg, "humor_adult", True) and not soft
    allow_dark = _flag(cfg, "humor_dark", True) and not soft
    out: list[str] = []
    for quip in QUIP_BANKS[context]:
        style = QUIP_STYLES.get(quip, STYLE_KIND)
        if style == STYLE_ADULT and not allow_adult:
            continue
        if style == STYLE_DARK and not allow_dark:
            continue
        if style == STYLE_MIXED and not (allow_adult and allow_dark):
            continue
        out.append(quip)
    return out


def _select_quip(
    context: Any, *, now_dt: datetime, cfg: Any, rng: Any, force: bool
) -> tuple[str | None, dict[str, Any] | None, str | None]:
    if not _quip_enabled(cfg):
        return None, None, None
    ctx = normalize_quip_context(context)
    if ctx is None:
        return None, None, None
    info = own_mood(now=now_dt, cfg=cfg)
    # В серьёзном настроении сама квипом не разбавляем; force — только добрый.
    if info["mood"] == "серьёзное" and not force:
        return None, info, ctx
    candidates = _allowed_quips(ctx, info, cfg)
    if not candidates:
        return None, info, ctx
    try:
        last_text = load_state().get("last_quip_text")
    except Exception:  # noqa: BLE001
        last_text = None
    filtered = [quip for quip in candidates if quip != last_text]
    if filtered:
        candidates = filtered
    text = _pick(rng if rng is not None else RNG, candidates)
    if not text:
        return None, info, ctx
    return text, info, ctx


def _record_quip_text(text: str) -> None:
    with _LOCK:
        state = load_state()
        state["last_quip_text"] = text
        save_state(state)


def _record_quip(text: str, now_dt: datetime) -> None:
    ts = now_dt.timestamp()
    day = now_dt.date().isoformat()
    with _LOCK:
        state = load_state()
        state["last_quip_text"] = text
        state["last_quip_ts"] = ts
        state["quips_total"] = int(state.get("quips_total") or 0) + 1
        by_day = dict(state.get("quips_by_day") or {})
        by_day[day] = int(by_day.get(day, 0)) + 1
        state["quips_by_day"] = _clean_day_map(by_day)
        save_state(state)


def quip_line(
    context: str, *, now=None, cfg=None, rng: random.Random | None = None, force: bool = False
) -> str | None:
    """Короткая уместная реплика-квип (≤180 знаков) или ``None``.

    Контексты: ``thanks`` (благодарность), ``playful`` (игра/флирт),
    ``task_done`` (готово/сделано), ``hurry`` (тороплюсь/быстро) + русские
    алиасы. Учитывает настройки ``humor_enabled``/``humor_quips_enabled``/
    ``humor_adult``/``humor_dark``, настроение (в ``усталом``/``серьёзном``/
    ``ночном``/``gentle`` — только добрые; в серьёзном без ``force`` — ``None``)
    и не повторяет ``last_quip_text``. Успешный выбор обновляет
    ``last_quip_text`` (без счётчиков/cooldown — это делает :func:`maybe_quip`).
    """
    try:
        if not _quip_enabled(cfg):
            return None
        now_dt = _as_datetime(now)
        text, _info, _ctx = _select_quip(context, now_dt=now_dt, cfg=cfg, rng=rng, force=force)
        if not text:
            return None
        _record_quip_text(text)
        return text if len(text) <= 180 else text[:179].rstrip() + "…"
    except Exception as exc:  # noqa: BLE001
        log.debug("quip_line failed: %s", type(exc).__name__)
        return None


def _quip_probability(info: dict[str, Any], ctx: str) -> float:
    mood = info["mood"]
    bonus = {"thanks": 0.02, "playful": 0.04, "task_done": 0.03, "hurry": 0.02}.get(ctx, 0.0)
    if info["is_night"]:
        base = {
            "ночное": 0.30, "игривое": 0.42, "озорное": 0.48,
            "тёплое": 0.34, "спокойное": 0.32, "усталое": 0.22,
        }.get(mood, 0.0)
        if info.get("gentle") and mood not in {"усталое", "серьёзное"}:
            base -= 0.04
        return max(0.20, min(0.55, base + bonus))
    base = {
        "тёплое": 0.42, "спокойное": 0.38, "игривое": 0.52,
        "озорное": 0.58, "усталое": 0.32,
    }.get(mood, 0.0)
    if info.get("gentle") and mood not in {"усталое", "серьёзное"}:
        base -= 0.04
    return max(0.25, min(0.62, base + bonus))


def maybe_quip(context: str, *, now=None, cfg=None, rng: random.Random | None = None) -> str | None:
    """Вероятностно вставить короткий квип к ответу (без преамбулы, ≤180) или ``None``.

    Cooldown ``humor_quip_cooldown_minutes`` (по умолчанию 0 = без cooldown)
    и дневной лимит ``humor_quips_max_per_day`` (по умолчанию 0 = без лимита;
    положительные значения соблюдаются строго). Вероятность зависит от настроения и контекста: днём
    ~0.35–0.62, ночью ниже ~0.25–0.55. В усталом/серьёзном настроении
    сама квипы не вставляет; в gentle/ночном — только добрые. Успех пишет
    ``last_quip_ts``/``last_quip_text``/``quips_total``/``quips_by_day``;
    при ``None`` состояние не меняется. Неизвестный контекст → ``None``.
    """
    try:
        if not _quip_enabled(cfg):
            return None
        ctx = normalize_quip_context(context)
        if ctx is None:
            return None
        now_dt = _as_datetime(now)
        state = load_state()
        cooldown, max_per_day = _quip_cfg(cfg)
        now_ts = now_dt.timestamp()
        last = _seconds_value(state.get("last_quip_ts"))
        if last is not None and cooldown > 0:
            elapsed = now_ts - last
            if elapsed < cooldown * 60.0:
                return None
        day = now_dt.date().isoformat()
        by_day = state.get("quips_by_day") or {}
        try:
            today_count = int(by_day.get(day, 0))
        except (TypeError, ValueError):
            today_count = 0
        if max_per_day > 0 and today_count >= max_per_day:
            return None
        info = own_mood(now=now_dt, cfg=cfg)
        # Устала или серьёзна — сама с квипом не лезем (забота, не запрет характера).
        if info["mood"] in {"усталое", "серьёзное"}:
            return None
        probability = _quip_probability(info, ctx)
        if probability <= 0.0:
            return None
        if _u(_rng(rng)) >= probability:
            return None
        text, _info2, _ctx = _select_quip(ctx, now_dt=now_dt, cfg=cfg, rng=rng, force=False)
        if not text:
            return None
        _record_quip(text, now_dt)
        return text if len(text) <= 180 else text[:179].rstrip() + "…"
    except Exception as exc:  # noqa: BLE001
        log.debug("maybe_quip failed: %s", type(exc).__name__)
        return None


# ------------------------------------------------------------------ handle
def _is_mood_question(cmd: str) -> bool:
    if cmd in _MOOD_BLOCKED:
        return False
    if cmd in _MOOD_QUESTION_EXTRA:
        return True
    return bool(_MOOD_QUESTION_RE.fullmatch(cmd))


def _detect_request(cmd: str) -> tuple[str, str] | None:
    """Вернуть (режим, стиль): ("explicit", канон) / ("auto", "") или None."""
    if not any(cue in cmd for cue in _JOKE_CUES):
        return None
    negated = any(neg in cmd for neg in _STYLE_NEGATIONS)
    adult = False if negated else any(hint in cmd for hint in _STYLE_HINTS_ADULT)
    dark = False if negated else any(hint in cmd for hint in _STYLE_HINTS_DARK)
    kind = any(hint in cmd for hint in _STYLE_HINTS_KIND) or negated
    if adult and dark:
        return "explicit", STYLE_MIXED
    if adult:
        return "explicit", STYLE_ADULT
    if dark:
        return "explicit", STYLE_DARK
    if kind:
        return "explicit", STYLE_KIND
    if any(cue in cmd for cue in _AUTO_CUES):
        return "auto", ""
    return None


def handle(text: str, *, now=None, cfg=None, rng: random.Random | None = None) -> str | None:
    """Локальные ответы Мии о её настроении и её шутки; иначе ``None``.

    * Вопросы «какое у тебя настроение?», «как твоё настроение?», «какое у
      Мии настроение?», «как ты себя чувствуешь?» → :func:`own_mood_line`
      (только чтение). «что у тебя на душе?» и вопросы о настроении
      пользователя («как моё настроение?») НЕ перехватываются → ``None``.
    * «пошути пошло / с перчинкой / чёрно / пошло и чёрно / по-доброму»,
      «чёрная шутка», «добрую шутку» → шутка выбранного стиля (с учётом
      настроения в подаче; настройки adult/dark могут мягко заменить стиль).
    * «пошути сама / по своему желанию / по настроению / как хочешь» →
      выбор по настроению; если не до шуток — честное «Сейчас мне не до
      шуток…».
    * Обычные «пошути», «расскажи шутку», «анекдот» → ``None`` (это fun.py).
    * При ``humor_enabled=False`` на свои запросы шутки отвечает мягким
      отказом. Никогда не бросает; текст пользователя не логирует.
    """
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        cmd = _clean_text(text)
        if not cmd:
            return None
        if cmd in _MOOD_BLOCKED:
            return None
        if _is_mood_question(cmd):
            return own_mood_line(now=now, cfg=cfg)
        request = _detect_request(cmd)
        if request is None:
            return None
        mode, style = request
        if not _flag(cfg, "humor_enabled", True):
            return NO_HUMOR_REPLY
        if mode == "explicit":
            line = joke_line(now=now, cfg=cfg, rng=rng, requested=style, force=True)
            return line if line else NO_HUMOR_REPLY
        # «Пошути сама»: в серьёзном настроении честно отказываемся; ночью
        # тон тише, но запрета нет — joke_line сам решит (тихая добрая или None).
        info = own_mood(now=now, cfg=cfg)
        if info["mood"] == "серьёзное":
            return NOT_IN_MOOD_REPLY
        line = joke_line(now=now, cfg=cfg, rng=rng, requested="", force=False)
        if line is None:
            return NOT_IN_MOOD_REPLY
        return line
    except Exception as exc:  # noqa: BLE001
        log.debug("humor handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "HUMOR_PATH", "RNG", "JOKE_BANKS", "JOKES", "STYLES", "STYLE_KIND", "STYLE_ADULT",
    "STYLE_DARK", "STYLE_MIXED", "MOOD_NAMES", "NO_HUMOR_REPLY",
    "NOT_IN_MOOD_REPLY", "DEFAULT_SPONTANEOUS_MIN_MINUTES", "DEFAULT_SPONTANEOUS_MAX_PER_DAY",
    "DEFAULT_QUIP_COOLDOWN_MINUTES", "DEFAULT_QUIPS_MAX_PER_DAY", "OFFENSE_HALF_LIFE_HOURS",
    "OFFENSE_THRESHOLD", "OFFENSE_STEP", "OFFENSE_APOLOGY_STEP",
    "QUIP_CONTEXTS", "QUIP_BANKS", "QUIP_STYLES", "QUIPS", "normalize_quip_context",
    "quip_line", "maybe_quip",
    "load_state", "save_state", "note_interaction", "own_mood", "own_mood_line",
    "agent_context", "choose_style", "pick_joke", "joke_line", "wants_to_joke",
    "maybe_spontaneous_joke", "handle", "is_offense", "is_apology",
    "note_offense", "note_apology", "offense_level", "offense_context",
]
