"""Long-term fact memory: storage, relevance-ranked recall and prompt text.

Facts live in the historical JSON format::

    {"facts": [{"key": "...", "value": "...", "ts": 1234567890.0}]}

Reads are tolerant: a missing, empty or corrupted file simply means "no facts
yet".  Writes are atomic (temp file in the same directory + ``os.replace``).
Russian words are compared by normalised stems (stripped endings) so that
"собака", "собаку" and "собакой" match each other.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable

from .. import config as _config

log = logging.getLogger("memory")

# Default memory file.  Kept as a module attribute (tests/scripts may redirect
# it); while it is untouched the live ``app.config.MEMORY_PATH`` is followed.
MEMORY_PATH = _config.MEMORY_PATH
_INITIAL_MEMORY_PATH = MEMORY_PATH

MAX_FACTS = 60
DEFAULT_RECALL_LIMIT = 5
DEFAULT_TEXT_LIMIT = 10

PathLike = str | os.PathLike | None


# --------------------------------------------------------------------- paths
def _resolve_path(path: PathLike = None, memory_path: PathLike = None) -> Path:
    chosen = path if path is not None else memory_path
    if chosen is not None:
        return Path(chosen)
    if MEMORY_PATH != _INITIAL_MEMORY_PATH:
        return Path(MEMORY_PATH)
    return Path(_config.MEMORY_PATH)


# ------------------------------------------------------------------- storage
def _clean_facts(data: Any) -> list[dict]:
    """Normalise the loaded JSON into ``[{'key', 'value', 'ts'}, ...]``."""
    if isinstance(data, dict):
        items = data.get("facts")
    elif isinstance(data, list):
        items = data
    else:
        items = None
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not isinstance(key, str) or not key.strip():
            continue
        value = item.get("value", "")
        if value is None:
            value = ""
        elif not isinstance(value, str):
            value = str(value)
        try:
            ts = float(item.get("ts") or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        out.append({"key": key.strip(), "value": value.strip(), "ts": ts})
    return out


def load_facts(path: PathLike = None, memory_path: PathLike = None) -> list[dict]:
    """Return stored facts (oldest first).  Never raises on bad content."""
    target = _resolve_path(path, memory_path)
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        log.warning("cannot read memory file: %s", exc.__class__.__name__)
        return []
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        log.warning("memory file is not valid JSON; ignoring it")
        return []
    return _clean_facts(data)


def save_facts(facts: Iterable[dict], path: PathLike = None, memory_path: PathLike = None) -> None:
    """Atomically write facts in the ``{"facts": [...]}`` format."""
    target = _resolve_path(path, memory_path)
    payload = json.dumps({"facts": _clean_facts(list(facts or []))}, ensure_ascii=False, indent=2)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_memory(path: PathLike = None, memory_path: PathLike = None) -> dict:
    """Return the whole memory document ``{'facts': [...]}``."""
    return {"facts": load_facts(path, memory_path)}


def save_memory(data: Any, path: PathLike = None, memory_path: PathLike = None) -> None:
    """Save a memory document (dict with ``facts`` or a plain list)."""
    facts = data.get("facts") if isinstance(data, dict) else data
    save_facts(facts or [], path, memory_path)


# -------------------------------------------------------------------- recall
def remember_fact(
    key: str,
    value: str = "",
    path: PathLike = None,
    *,
    ts: float | None = None,
    memory_path: PathLike = None,
) -> dict:
    """Remember ``key: value``; an existing fact with the same key is replaced.

    Returns the stored entry.  The number of facts is capped at ``MAX_FACTS``.
    """
    key_text = str(key or "").strip()
    if not key_text:
        raise ValueError("memory key must not be empty")
    value_text = "" if value is None else str(value).strip()
    entry = {
        "key": key_text,
        "value": value_text,
        "ts": float(ts) if ts is not None else time.time(),
    }
    facts = load_facts(path, memory_path=memory_path)
    facts = [f for f in facts if f["key"].casefold() != key_text.casefold()]
    facts.append(entry)
    facts = facts[-MAX_FACTS:]
    save_facts(facts, path, memory_path=memory_path)
    return entry


# ------------------------------------------------------------- tokenisation
_WORD_RE = re.compile(r"[a-zа-я0-9]+", re.IGNORECASE)

_STOPWORDS = frozenset(
    """
    я ты он она оно мы вы они меня мне мной тебя тебе тобой его ему им ее ей ею их им
    нас нам нами вас вам вами себя себе собой мой моя мое мои мою моего моей моему моим моих
    моем твой твоя твое твои твою твоего твоей твоему твоим твоих твоем свой своя свое свои
    свою своего своей своему своим своих своем наш наша наше наши нашу нашего нашей нашему нашим
    наших вашем ваш ваша ваше ваши вашу вашего вашей вашему вашим ваших
    этот эта это эти этого этой этому этим этих эту тот та то те того той тому тем тех та
    такой такая такое такие такого такой такую таких таком
    как какой какая какое какие какого какой какому каким каких каком какую
    что чем чего чему кто кого кому кем где куда откуда когда почему зачем сколько
    ли же бы не нет да и а но или в во на с со к ко по из от до за под над при для без через
    между перед после около возле есть был была было были быть будет будут будешь буду
    скажи расскажи напомни подскажи пожалуйста вспомни помнишь помню знаешь
    про обо об о у уже еще только очень все всех всего всей там тут здесь туда сюда
    можно нужно надо хочу хотела хочешь давай
    what is are the a an of to in and i you me my do does for about on with have has was were
    """.split()
)

_ENDINGS = tuple(
    sorted(
        {
            "иями", "ями", "ами", "его", "ого", "ому", "ему", "ыми", "ими", "ешь", "ишь",
            "ете", "ите", "ется", "ются", "ится", "ться", "тся", "ая", "яя", "ое", "ее",
            "ые", "ие", "ый", "ий", "ой", "ей", "ую", "юю", "ою", "ею", "ов", "ев",
            "ам", "ям", "ах", "ях", "ом", "ем", "ут", "ют", "ат", "ят", "ет", "ит",
            "ла", "ло", "ли", "ть", "ся", "сь", "а", "я", "о", "е", "у", "ю", "ы", "и",
            "ь", "й",
        },
        key=len,
        reverse=True,
    )
)


def _normalize(text: Any) -> str:
    return str(text or "").lower().replace("ё", "е")


def _raw_tokens(text: Any) -> list[str]:
    return _WORD_RE.findall(_normalize(text))


def _content_tokens(text: Any) -> list[str]:
    """Normalised, stop-word-free, de-duplicated tokens."""
    seen: set[str] = set()
    out: list[str] = []
    for token in _raw_tokens(text):
        if len(token) < 2 or token in _STOPWORDS:
            continue
        if token not in seen:
            seen.add(token)
            out.append(token)
    return out


def _stem(word: str) -> str:
    """A small Russian stemmer: strip a known ending, keep a 3-letter root."""
    if len(word) <= 3:
        return word
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


def _score_tokens(query_tokens: list[str], fact_tokens: list[str]) -> float:
    if not query_tokens or not fact_tokens:
        return 0.0
    fact_info = [(t, _stem(t)) for t in fact_tokens]
    total = 0.0
    for q_token in query_tokens:
        q_stem = _stem(q_token)
        best = 0.0
        for f_token, f_stem in fact_info:
            if q_token == f_token:
                score = 3.0 + min(len(q_token), 12) * 0.05
            elif q_stem == f_stem:
                score = 2.5 + min(len(q_stem), 12) * 0.05
            elif len(q_stem) >= 3 and len(f_stem) >= 3 and (
                q_stem.startswith(f_stem) or f_stem.startswith(q_stem)
            ):
                score = 1.5
            elif len(q_token) >= 4 and len(f_token) >= 4 and (
                q_token in f_token or f_token in q_token
            ):
                score = 1.0
            else:
                score = 0.0
            if score > best:
                best = score
        total += best
    return total


def _fact_ts(fact: dict) -> float:
    try:
        return float(fact.get("ts") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _rank(facts: list[dict], query: str) -> tuple[list[tuple[float, float, int, dict]], bool]:
    """Return ``(items, has_relevant)``; items sorted best-first.

    Relevant items come first (score, then recency); when nothing matches the
    order is purely by recency.  Equal timestamps fall back to insertion order.
    """
    query_tokens = _content_tokens(query)
    items: list[tuple[float, float, int, dict]] = []
    for idx, fact in enumerate(facts):
        fact_tokens = _content_tokens(f"{fact.get('key', '')} {fact.get('value', '')}")
        score = _score_tokens(query_tokens, fact_tokens) if query_tokens else 0.0
        items.append((score, _fact_ts(fact), idx, fact))
    has_relevant = any(item[0] > 0 for item in items)
    if has_relevant:
        items.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    else:
        items.sort(key=lambda item: (item[1], item[2]), reverse=True)
    return items, has_relevant


def recall_facts(
    query: str = "",
    limit: int = DEFAULT_RECALL_LIMIT,
    path: PathLike = None,
    *,
    memory_path: PathLike = None,
    fallback: bool = True,
) -> list[dict]:
    """Return facts relevant to ``query``.

    If nothing matches (or the query is empty), the latest facts are returned
    instead, unless ``fallback=False``: then a non-empty query without matches
    returns ``[]`` (useful for an explicit ``recall(query)`` tool that wants to
    honestly say "ничего не нашла").  ``limit`` caps the number of facts.
    """
    facts = load_facts(path, memory_path=memory_path)
    try:
        limit_int = int(limit)
    except (TypeError, ValueError):
        limit_int = DEFAULT_RECALL_LIMIT
    if limit_int <= 0 or not facts:
        return []
    items, has_relevant = _rank(facts, query)
    if has_relevant:
        items = [item for item in items if item[0] > 0]
    elif not fallback and _content_tokens(query):
        return []
    return [item[3] for item in items[:limit_int]]


def _format_fact(fact: dict) -> str:
    return f"{fact.get('key', '')}: {fact.get('value', '') or 'да'}"


def memory_text(
    query: str = "",
    limit: int = DEFAULT_TEXT_LIMIT,
    path: PathLike = None,
    *,
    memory_path: PathLike = None,
) -> str:
    """Prompt-ready memory text: relevant facts first, topped up with fresh ones.

    With an empty query (or no matching facts) this is simply the latest
    ``limit`` facts.  Returns ``""`` when there is nothing to remember.
    """
    facts = load_facts(path, memory_path=memory_path)
    try:
        limit_int = int(limit)
    except (TypeError, ValueError):
        limit_int = DEFAULT_TEXT_LIMIT
    if limit_int <= 0 or not facts:
        return ""
    items, has_relevant = _rank(facts, query)
    if has_relevant:
        relevant = [item for item in items if item[0] > 0]
        fresh = sorted(
            (item for item in items if item[0] <= 0),
            key=lambda item: (item[1], item[2]),
            reverse=True,
        )
        chosen = relevant[:limit_int]
        if len(chosen) < limit_int:
            chosen = chosen + fresh[: limit_int - len(chosen)]
    else:
        chosen = items[:limit_int]
    return "; ".join(_format_fact(item[3]) for item in chosen)
