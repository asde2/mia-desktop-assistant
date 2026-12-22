"""Мия 3.2: раскладка, Base64/URL, хеши, UUID и парольные фразы — офлайн."""
from __future__ import annotations

import hashlib
import random
import re
import uuid as uuid_lib
from pathlib import Path

import pytest

from app.brain import coder
from app.brain.coder import (
    CoderError,
    WORDLIST,
    b64_decode,
    b64_encode,
    en_to_ru,
    generate_passphrase,
    generate_uuid,
    generate_uuids,
    handle,
    hash_text,
    layout_switch,
    resolve_hash_algo,
    ru_to_en,
    url_decode,
    url_encode,
)

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


# ------------------------------------------------------------------ раскладка
@pytest.mark.parametrize(
    "source, expected",
    [
        ("ghbdtn", "привет"),
        ("[jhjij", "хорошо"),
        ("Ghbdtn", "Привет"),
        ("GHBDTN", "ПРИВЕТ"),
        ("ghbdtn? vbh!", "привет, мир!"),
        ("Ghbdtn? vbh!", "Привет, мир!"),
        ("ctrhtn", "секрет"),
        ("c`rhn", "сёкрт"),  # стандартная карта: ` → ё, c → с, r → к, h → р, n → т
    ],
)
def test_en_to_ru(source, expected) -> None:
    assert en_to_ru(source) == expected
    assert layout_switch(source) == expected  # auto по латинице


@pytest.mark.parametrize(
    "source, expected",
    [
        ("руддщ", "hello"),
        ("Руддщ", "Hello"),
        ("РУДДЩ", "HELLO"),
        ("ощощ", "jojo"),
        ("сщььщт", "common"),
    ],
)
def test_ru_to_en(source, expected) -> None:
    assert ru_to_en(source) == expected
    assert layout_switch(source) == expected  # auto по кириллице


def test_layout_preserves_case_digits_and_roundtrips() -> None:
    cyrillic_text = "Привет, мир! Ёжик и ёлка — 2026?"
    latin_text = "Hello, world! 2026?"
    assert en_to_ru(ru_to_en(cyrillic_text)) == cyrillic_text
    assert ru_to_en(en_to_ru(latin_text)) == latin_text
    assert en_to_ru("ghbdtn 2026!") == "привет 2026!"
    assert en_to_ru("123 + 456 = 579") == "123 + 456 = 579"
    assert en_to_ru("😀 ghbdtn 😀") == "😀 привет 😀"
    assert layout_switch("12345", "auto") == "12345"
    assert layout_switch("ghbdtn", "ru-en") == "ghbdtn"  # латиница при ru-en не меняется


def test_layout_punctuation_and_extra_symbols() -> None:
    assert en_to_ru("[];',./`~") == "хъжэбю.ёЁ"
    assert ru_to_en("хъжэбю.ёЁ") == "[];',./`~"
    assert en_to_ru("@#$^&|") == '"№;:?/'
    assert ru_to_en('"№;:?/') == "@#$^&|"
    assert en_to_ru("!%*()_+-=") == "!%*()_+-="  # общие для обеих раскладок символы
    assert ru_to_en("Ёлка, ёж!") == "~krf? `;!"


def test_layout_map_is_bijective_and_errors() -> None:
    assert len(coder._EN_TO_RU_MAP) == len(coder._RU_TO_EN_MAP) == 74
    with pytest.raises(CoderError):
        layout_switch("ghbdtn", "left-right")
    with pytest.raises(CoderError):
        layout_switch(123)  # type: ignore[arg-type]


def test_layout_handle_phrases() -> None:
    assert handle("переведи раскладку ghbdtn") == "Вот что получается: привет"
    assert handle("исправь раскладку руддщ") == "Вот что получается: hello"
    assert handle("набери неправильной раскладкой Ghbdtn? vbh!") == "Вот что получается: Привет, мир!"
    assert handle("переведи ghbdtn в русскую раскладку") == "Вот что получается: привет"
    assert handle("переведи руддщ из русской раскладки в английскую") == "Вот что получается: hello"
    assert handle("переведи раскладку руддщ на английскую") == "Вот что получается: hello"
    assert handle("переведи раскладку ghbdtn на русскую") == "Вот что получается: привет"
    assert handle("Мия, переведи раскладку ghbdtn") == "Вот что получается: привет"
    assert handle("переведи раскладку с английской на русскую ghbdtn") == "Вот что получается: привет"
    assert handle("исправь раскладку [jhjij") == "Вот что получается: хорошо"


def test_layout_handle_help_messages() -> None:
    reply = handle("переведи раскладку")
    assert isinstance(reply, str) and "Что перевести?" in reply
    reply = handle("переведи раскладку 12345")
    assert isinstance(reply, str) and "нет букв" in reply


# ------------------------------------------------------------------ Base64
def test_base64_functions() -> None:
    assert b64_encode("привет") == "0L/RgNC40LLQtdGC"
    assert b64_decode("0L/RgNC40LLQtdGC") == "привет"
    assert b64_encode("") == "" and b64_decode("") == ""
    for text in ("Hello, мир! 123 😀", "строка\nс переносом\tи табом", "a", "ab", "abc"):
        assert b64_decode(b64_encode(text)) == text


def test_base64_decode_is_tolerant() -> None:
    encoded = b64_encode("привет")
    assert b64_decode("  " + encoded + "\n") == "привет"
    assert b64_decode("0L/RgNC40LLQtd GC") == "привет"  # пробел внутри
    assert b64_encode("a") == "YQ=="
    assert b64_decode("YQ") == "a"  # без padding
    assert b64_decode("YQ=") == "a"
    assert b64_decode(encoded.replace("/", "_")) == "привет"  # URL-safe алфавит


@pytest.mark.parametrize("bad", ["привет", "!!!", "A", "/w==", "0L/RgNC40LLQtdG!"])
def test_base64_decode_errors(bad) -> None:
    with pytest.raises(CoderError):
        b64_decode(bad)


def test_base64_type_errors() -> None:
    with pytest.raises(CoderError):
        b64_encode(None)  # type: ignore[arg-type]
    with pytest.raises(CoderError):
        b64_decode(None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "phrase, expected",
    [
        ("закодируй в base64 привет", "0L/RgNC40LLQtdGC"),
        ("закодируй base64 привет", "0L/RgNC40LLQtdGC"),
        ("закодируй привет в base64", "0L/RgNC40LLQtdGC"),
        ("Base64 закодируй привет", "0L/RgNC40LLQtdGC"),
        ("закодируй в base64 привет мир", b64_encode("привет мир")),
    ],
)
def test_base64_handle_encode(phrase, expected) -> None:
    assert handle(phrase) == f"Base64: {expected}"


def test_base64_handle_decode_and_errors() -> None:
    assert handle("декодируй base64 0L/RgNC40LLQtdGC") == "Декодировано: привет"
    assert handle("расшифруй base64 0L/RgNC40LLQtdGC?") == "Декодировано: привет"
    assert handle("декодируй из base64 0L/RgNC40LLQtdGC") == "Декодировано: привет"
    bad = handle("декодируй base64 привет")
    assert isinstance(bad, str) and "не похоже" in bad
    assert "Traceback" not in bad
    reply = handle("декодируй base64")
    assert isinstance(reply, str) and "Что декодировать" in reply
    reply = handle("закодируй в base64")
    assert isinstance(reply, str) and "Что закодировать" in reply


# ------------------------------------------------------------------ URL
def test_url_functions() -> None:
    encoded = url_encode("привет мир")
    assert encoded == "%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82%20%D0%BC%D0%B8%D1%80"
    assert url_decode(encoded) == "привет мир"
    assert url_encode("a+b/c?d=e&f=g") == "a%2Bb%2Fc%3Fd%3De%26f%3Dg"
    assert url_decode("hello%2C%20world%21") == "hello, world!"
    assert url_decode("просто текст") == "просто текст"
    assert url_decode("a+b") == "a+b"  # unquote, не unquote_plus
    for text in ("привет мир", "a/b?c=d&e=ж", "100% готово", "😀 ok"):
        assert url_decode(url_encode(text)) == text


def test_url_decode_errors() -> None:
    with pytest.raises(CoderError):
        url_decode("%ZZ")
    with pytest.raises(CoderError):
        url_decode("100%")
    with pytest.raises(CoderError):
        url_decode("%D0")  # обрезанный UTF-8
    with pytest.raises(CoderError):
        url_encode(None)  # type: ignore[arg-type]


def test_url_handle_phrases() -> None:
    assert handle("url-кодируй привет мир") == f"URL-кодировано: {url_encode('привет мир')}"
    assert handle("URL-кодируй привет мир") == f"URL-кодировано: {url_encode('привет мир')}"
    assert handle("процентно кодируй привет мир") == f"URL-кодировано: {url_encode('привет мир')}"
    assert handle("url-декодируй привет%20мир") == "URL-декодировано: привет мир"
    assert handle("URL-декодируй %D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82") == "URL-декодировано: привет"
    bad = handle("url-декодируй %ZZ")
    assert isinstance(bad, str) and "не похоже" in bad
    reply = handle("url-кодируй")
    assert isinstance(reply, str) and "Что закодировать" in reply
    reply = handle("url-декодируй")
    assert isinstance(reply, str) and "Что декодировать" in reply
    # «url» внутри самого адреса не вырезается
    assert handle("url-кодируй https://ya.ru/url?a=1") == f"URL-кодировано: {url_encode('https://ya.ru/url?a=1')}"


# ------------------------------------------------------------------ хеши
@pytest.mark.parametrize(
    "algo, known",
    [
        ("sha256", "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"),
        ("sha1", "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d"),
        ("md5", "5d41402abc4b2a76b9719d911017c592"),
        ("sha512", hashlib.sha512(b"hello").hexdigest()),
    ],
)
def test_hash_text_known_vectors(algo, known) -> None:
    assert hash_text("hello", algo) == known


@pytest.mark.parametrize("algo", ["sha256", "sha1", "md5", "sha512"])
def test_hash_text_matches_hashlib_for_utf8(algo) -> None:
    text = "Привет, мир! Hello 😀"
    assert hash_text(text, algo) == hashlib.new(algo, text.encode("utf-8")).hexdigest()
    assert len(hash_text(text, algo)) == hashlib.new(algo).digest_size * 2


def test_hash_text_default_and_algo_aliases() -> None:
    assert hash_text("hello") == hash_text("hello", "sha256")
    assert resolve_hash_algo("SHA-256") == "sha256"
    assert resolve_hash_algo("sha_512") == "sha512"
    assert resolve_hash_algo("MD5") == "md5"
    assert resolve_hash_algo("sha1") == "sha1"
    assert resolve_hash_algo("sha2") == "sha256"
    with pytest.raises(CoderError):
        resolve_hash_algo("sha384")
    with pytest.raises(CoderError):
        resolve_hash_algo("md4")


def test_hash_text_errors() -> None:
    for empty in ("", "   ", "\n\t"):
        with pytest.raises(CoderError):
            hash_text(empty)
    with pytest.raises(CoderError):
        hash_text(None)  # type: ignore[arg-type]
    with pytest.raises(CoderError):
        hash_text("hello", "sha384")


def test_hash_handle_phrases() -> None:
    sha_privet = hashlib.sha256("привет".encode("utf-8")).hexdigest()
    assert handle("посчитай sha256 от текста привет") == f"sha256: {sha_privet}"
    assert handle("md5 привет") == f"md5: {hashlib.md5('привет'.encode()).hexdigest()}"
    assert handle("sha256: привет") == f"sha256: {sha_privet}"
    assert handle("sha256 - привет") == f"sha256: {sha_privet}"
    assert handle("md5: hello") == "md5: 5d41402abc4b2a76b9719d911017c592"
    assert handle("посчитай хэш sha256 от текста hello") == (
        "sha256: 2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
    )
    assert handle("sha-512: hello") == f"sha512: {hashlib.sha512(b'hello').hexdigest()}"
    assert handle("md5 от привет") == f"md5: {hashlib.md5('привет'.encode()).hexdigest()}"
    assert handle("md5 sha256: привет") == f"md5: {hashlib.md5('sha256: привет'.encode()).hexdigest()}"


def test_hash_handle_help_and_foreign() -> None:
    for phrase in ("md5", "sha256", "sha256:"):
        reply = handle(phrase)
        assert isinstance(reply, str) and "Что хешировать" in reply
    assert handle("sha256 — это алгоритм") is None
    assert handle("что такое md5") is None
    assert handle("расскажи про sha512") is None


# ------------------------------------------------------------------ UUID
def test_uuid_format_and_version() -> None:
    value = generate_uuid()
    assert UUID_RE.match(value), value
    parsed = uuid_lib.UUID(value)
    assert parsed.version == 4 and parsed.variant == uuid_lib.RFC_4122


def test_uuid_deterministic_with_rng_and_counts() -> None:
    first = generate_uuids(3, random.Random(42))
    assert first == generate_uuids(3, random.Random(42))
    assert first != generate_uuids(3, random.Random(43))
    assert len(first) == 3 and len(set(first)) == 3
    assert all(UUID_RE.match(item) for item in first)
    assert len(generate_uuids(0, random.Random(1))) == 1
    assert len(generate_uuids(100, random.Random(1))) == 20


def test_uuid_handle_single_and_multiple() -> None:
    reply = handle("сгенерируй uuid")
    assert isinstance(reply, str) and reply.startswith("UUID: ")
    value = reply.split("UUID: ", 1)[1]
    assert UUID_RE.match(value) and uuid_lib.UUID(value).version == 4
    assert handle("Мия, сгенерируй uuid").startswith("UUID: ")
    assert handle("нужен uuid").startswith("UUID: ")
    reply = handle("создай 3 uuid")
    lines = reply.splitlines()
    assert lines[0] == "UUID:" and len(lines) == 4
    assert all(UUID_RE.match(line) for line in lines[1:])
    assert len(set(lines[1:])) == 3
    reply = handle("сгенерируй 2 guid")
    assert len(reply.splitlines()) == 3
    reply = handle("сгенерируй 50 uuid")
    lines = reply.splitlines()
    assert lines[0] == "Максимум 20 за раз. UUID:"
    assert len(lines) == 21 and all(UUID_RE.match(line) for line in lines[1:])


def test_uuid_handle_is_deterministic_with_patched_rng(monkeypatch) -> None:
    monkeypatch.setattr(coder, "_RNG", random.Random(123))
    reply = handle("сгенерируй 2 uuid")
    assert reply.splitlines()[1:] == generate_uuids(2, random.Random(123))


def test_uuid_foreign_phrases() -> None:
    assert handle("что такое uuid") is None
    assert handle("расскажи про uuid") is None
    assert handle("придумай историю про uuid") is None  # нет команды «сгенерируй/создай/нужен»


# ------------------------------------------------------------------ парольные фразы
def test_wordlist_is_own_and_big_enough() -> None:
    assert len(WORDLIST) >= 128
    assert len(set(WORDLIST)) == len(WORDLIST)
    assert all(word == word.casefold() and word.isalpha() for word in WORDLIST)
    assert all(3 <= len(word) <= 10 for word in WORDLIST)
    cyrillic = [w for w in WORDLIST if re.search(r"[а-я]", w)]
    latin = [w for w in WORDLIST if re.search(r"[a-z]", w)]
    assert len(cyrillic) >= 60 and len(latin) >= 40
    assert "кот" in WORDLIST and "apple" in WORDLIST


def test_generate_passphrase_pure() -> None:
    phrase, count = generate_passphrase(5, "-", random.Random(7))
    assert count == 5
    words = phrase.split("-")
    assert len(words) == 5 and len(set(words)) == 5
    assert all(word in WORDLIST for word in words)
    assert (phrase, count) == generate_passphrase(5, "-", random.Random(7))
    assert generate_passphrase(5, "-", random.Random(8))[0] != phrase
    spaced, count = generate_passphrase(4, " ", random.Random(7))
    assert count == 4 and len(spaced.split(" ")) == 4


def test_generate_passphrase_clamps_and_validates() -> None:
    phrase, count = generate_passphrase(1, "-", random.Random(1))
    assert count == 3 and len(phrase.split("-")) == 3
    assert generate_passphrase(2, "-", random.Random(1))[1] == 3
    phrase, count = generate_passphrase(99, " ", random.Random(1))
    assert count == 12 and len(phrase.split(" ")) == 12 and len(set(phrase.split(" "))) == 12
    with pytest.raises(CoderError):
        generate_passphrase(5, "!", random.Random(1))


def _passphrase_from_reply(reply: str) -> tuple[int, str]:
    match = re.search(r"Парольная фраза из (\d+) слов: ([^\n]+)", reply)
    assert match is not None, reply
    return int(match.group(1)), match.group(2)


def test_passphrase_handle_default_and_warning(monkeypatch) -> None:
    monkeypatch.setattr(coder, "_RNG", random.Random(11))
    reply = handle("сгенерируй парольную фразу из 5 слов")
    assert isinstance(reply, str)
    count, phrase = _passphrase_from_reply(reply)
    assert count == 5 and len(phrase.split("-")) == 5
    assert all(word in WORDLIST for word in phrase.split("-"))
    assert "показывается здесь" in reply and "менеджере паролей" in reply
    monkeypatch.setattr(coder, "_RNG", random.Random(11))
    assert reply == handle("сгенерируй парольную фразу из 5 слов")  # тот же seed → та же фраза
    default_reply = handle("придумай парольную фразу")
    assert _passphrase_from_reply(default_reply)[0] == 5


@pytest.mark.parametrize("separator_word, joiner", [("через пробел", " "), ("через дефис", "-"), ("", "-")])
def test_passphrase_handle_separators(separator_word, joiner) -> None:
    phrase_text = "сгенерируй парольную фразу из 4 слов"
    if separator_word:
        phrase_text += " " + separator_word
    reply = handle(phrase_text)
    count, phrase = _passphrase_from_reply(reply)
    assert count == 4 and len(phrase.split(joiner)) == 4
    assert all(word in WORDLIST for word in phrase.split(joiner))


def test_passphrase_handle_clamps_and_counts() -> None:
    reply = handle("создай парольную фразу из 2 слов")
    assert "Минимум — 3 слова." in reply
    count, phrase = _passphrase_from_reply(reply)
    assert count == 3 and len(phrase.split("-")) == 3
    reply = handle("создай парольную фразу из 20 слов")
    assert "Максимум — 12 слов." in reply
    count, phrase = _passphrase_from_reply(reply)
    assert count == 12 and len(phrase.split("-")) == 12
    reply = handle("сгенерируй пароль из 5 слов")
    assert isinstance(reply, str) and _passphrase_from_reply(reply)[0] == 5


def test_passphrase_handle_foreign_and_incomplete() -> None:
    assert handle("парольная фраза") is None
    assert handle("расскажи про парольные фразы") is None
    assert handle("какой пароль у вайфая") is None


# ------------------------------------------------------------------ общее
@pytest.mark.parametrize(
    "phrase",
    [
        "", "   ", "привет", "который час", "сколько будет 2+2",
        "переведи 255 в шестнадцатеричную", "закодируй привет", "открой блокнот",
        "напомни через 5 минут чай", "какая погода", "что такое base64",
        "расскажи про хеши", "что такое uuid", "расскажи про url",
        "переведи 5 кг в фунты", "md5 — это алгоритм", "sha256 — это алгоритм",
    ],
)
def test_coder_foreign_phrases_return_none(phrase) -> None:
    assert handle(phrase) is None


def test_coder_handle_none_non_string_and_never_raises(monkeypatch) -> None:
    assert handle(None) is None  # type: ignore[arg-type]
    assert handle(123) is None  # type: ignore[arg-type]
    assert handle(["ghbdtn"]) is None  # type: ignore[arg-type]
    assert handle("переведи раскладку ghbdtn", now=None, cfg={"x": 1}) == "Вот что получается: привет"

    def boom(text):
        raise RuntimeError("boom")

    monkeypatch.setattr(coder, "b64_encode", boom)
    assert handle("закодируй в base64 привет") is None


def test_coder_error_is_value_error() -> None:
    assert issubclass(CoderError, ValueError)


def test_coder_no_network_imports() -> None:
    source = Path(coder.__file__).read_text(encoding="utf-8")
    for banned in ("requests", "urllib.request", "socket", "httpx", "http.client"):
        assert banned not in source
