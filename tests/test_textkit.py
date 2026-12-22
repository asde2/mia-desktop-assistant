"""Тесты текстового конструктора Мии 3.1: app/brain/textkit.py."""
from __future__ import annotations

import inspect
import math
from pathlib import Path

import pytest

from app.brain import textkit
from app.brain.textkit import (
    TextKitError,
    format_letter_stats,
    format_stats,
    from_morse,
    from_roman,
    handle,
    letter_stats,
    text_stats,
    to_morse,
    to_roman,
    transliterate,
)

MODULE_PATH = Path(textkit.__file__).resolve()


# ===========================================================================
# 1. Римские цифры
# ===========================================================================

@pytest.mark.parametrize(
    ("number", "roman"),
    [
        (1, "I"), (2, "II"), (3, "III"), (4, "IV"), (5, "V"), (6, "VI"),
        (8, "VIII"), (9, "IX"), (10, "X"), (14, "XIV"), (19, "XIX"),
        (40, "XL"), (44, "XLIV"), (49, "XLIX"), (50, "L"), (90, "XC"),
        (99, "XCIX"), (100, "C"), (400, "CD"), (444, "CDXLIV"),
        (500, "D"), (900, "CM"), (1000, "M"), (1666, "MDCLXVI"),
        (1994, "MCMXCIV"), (2024, "MMXXIV"), (2026, "MMXXVI"),
        (3888, "MMMDCCCLXXXVIII"), (3999, "MMMCMXCIX"),
    ],
)
def test_to_roman_table(number, roman):
    assert to_roman(number) == roman


def test_roman_round_trip_all_values():
    seen = set()
    for number in range(1, 4000):
        roman = to_roman(number)
        assert roman not in seen
        seen.add(roman)
        assert from_roman(roman) == number
    assert len(seen) == 3999


@pytest.mark.parametrize("text", ["MCMXCIV", "mcmxciv", "  McMxCiV  "])
def test_from_roman_case_and_spaces(text):
    assert from_roman(text) == 1994


@pytest.mark.parametrize("bad", [0, -1, 4000, 100000, True, False, 2.5, "2026", None])
def test_to_roman_rejects_invalid(bad):
    with pytest.raises(TextKitError):
        to_roman(bad)  # type: ignore[arg-type]
    assert issubclass(TextKitError, ValueError)


@pytest.mark.parametrize(
    "bad",
    [
        "", "   ", "IIII", "VIIII", "IIX", "IC", "IL", "VX", "XXXX", "MMMM",
        "ABC", "MCM XCIV", "123", "MCMXCIV?", "МСМXCIV", None, 1994,
    ],
)
def test_from_roman_rejects_non_canonical(bad):
    with pytest.raises(TextKitError):
        from_roman(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("переведи 2026 в римские", "2026 римскими цифрами — MMXXVI."),
        ("Переведи 2026 в римские цифры!", "2026 римскими цифрами — MMXXVI."),
        ("напиши римскими 9", "9 римскими цифрами — IX."),
        ("2019 римскими цифрами", "2019 римскими цифрами — MMXIX."),
        ("2019 римскими", "2019 римскими цифрами — MMXIX."),
        ("римскими цифрами 49", "49 римскими цифрами — XLIX."),
        ("как записать 3999 римскими цифрами", "3999 римскими цифрами — MMMCMXCIX."),
        ("переведи 9 в римскую систему", "9 римскими цифрами — IX."),
        ("переведи MCMXCIV в арабские", "MCMXCIV — это 1994."),
        ("переведи mcmxciv в арабские цифры", "MCMXCIV — это 1994."),
        ("расшифруй римское число MCMXCIV", "MCMXCIV — это 1994."),
        ("какое число у римского MMXXVI", "MMXXVI — это 2026."),
        ("Какое число у римского MMXXVI?", "MMXXVI — это 2026."),
        ("MCMXCIV в арабские", "MCMXCIV — это 1994."),
        ("MMXXVI арабскими цифрами", "MMXXVI — это 2026."),
        ("сколько будет XLII в арабских цифрах", "XLII — это 42."),
    ],
)
def test_handle_roman_success(phrase, expected):
    assert handle(phrase) == expected


@pytest.mark.parametrize(
    ("phrase", "fragment"),
    [
        ("переведи 0 в римские", "нельзя записать римскими цифрами"),
        ("переведи 4000 в римские", "от 1 до 3999"),
        ("напиши римскими -5", "нельзя записать римскими цифрами"),
        ("переведи 2,5 в римские", "не целое число"),
        ("переведи ABC в римские", "не целое число"),
        ("переведи IIII в арабские", "не каноническая"),
        ("расшифруй римское число MMMM", "не каноническая"),
        ("переведи привет в арабские", "не римское число"),
        ("какое число у римского IC", "не каноническая"),
    ],
)
def test_handle_roman_errors_are_messages_not_exceptions(phrase, fragment):
    reply = handle(phrase)
    assert isinstance(reply, str)
    assert fragment in reply


# ===========================================================================
# 2. Азбука Морзе
# ===========================================================================

def test_morse_russian_table_spot_checks():
    cases = {
        "а": ".-", "б": "-...", "в": ".--", "г": "--.", "д": "-..", "е": ".",
        "ё": ".", "ж": "...-", "з": "--..", "и": "..", "й": ".---", "к": "-.-",
        "л": ".-..", "м": "--", "н": "-.", "о": "---", "п": ".--.", "р": ".-.",
        "с": "...", "т": "-", "у": "..-", "ф": "..-.", "х": "....", "ц": "-.-.",
        "ч": "---.", "ш": "----", "щ": "--.-", "ъ": "--.--", "ы": "-.--",
        "ь": "-..-", "э": "..-..", "ю": "..--", "я": ".-.-",
    }
    assert len(cases) == 33
    for letter, code in cases.items():
        assert to_morse(letter) == code
        assert to_morse(letter.upper()) == code


def test_morse_latin_and_digits_tables():
    expected = {
        "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.",
        "G": "--.", "H": "....", "I": "..", "J": ".---", "K": "-.-", "L": ".-..",
        "M": "--", "N": "-.", "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.",
        "S": "...", "T": "-", "U": "..-", "V": "...-", "W": ".--", "X": "-..-",
        "Y": "-.--", "Z": "--..",
    }
    for letter, code in expected.items():
        assert to_morse(letter) == code
        assert to_morse(letter.lower()) == code
    digits = {
        "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-",
        "5": ".....", "6": "-....", "7": "--...", "8": "---..", "9": "----.",
    }
    for digit, code in digits.items():
        assert to_morse(digit) == code


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("привет", ".--. .-. .. .-- . -"),
        ("Привет", ".--. .-. .. .-- . -"),
        ("SOS", "... --- ..."),
        ("sos", "... --- ..."),
        ("hello world", ".... . .-.. .-.. --- / .-- --- .-. .-.. -.."),
        ("hello   world", ".... . .-.. .-.. --- / .-- --- .-. .-.. -.."),
        ("  hello\nworld  ", ".... . .-.. .-.. --- / .-- --- .-. .-.. -.."),
        ("Привет, мир!", ".--. .-. .. .-- . - / -- .. .-."),
        ("Привет,мир", ".--. .-. .. .-- . - -- .. .-."),
        ("2026", "..--- ----- ..--- -...."),
        ("А1 Б2", ".- .---- / -... ..---"),
        ("ёж", ". ...-"),
        ("ъыьэюя", "--.-- -.-- -..- ..-.. ..-- .-.-"),
    ],
)
def test_to_morse_texts(text, expected):
    assert to_morse(text) == expected


@pytest.mark.parametrize("bad", ["", "   ", "!!!", "🙂", "@@@@", "中文", 42, None])
def test_to_morse_errors(bad):
    with pytest.raises(TextKitError):
        to_morse(bad)  # type: ignore[arg-type]


def test_to_morse_skips_unsupported_but_keeps_supported():
    assert to_morse("Привет, мир! 2026 г.") == to_morse("Привет мир 2026 г")
    assert to_morse("«Ёлка»") == to_morse("елка")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("привет", "привет"),
        ("Привет", "привет"),
        ("привет мир", "привет мир"),
        ("Привет, мир!", "привет мир"),
        ("hello world", "hello world"),
        ("Hello, World!", "hello world"),
        ("SOS", "sos"),
        ("12345", "12345"),
        ("2026", "2026"),
        ("hello 2026", "hello 2026"),
        ("привет 2026", "привет 2026"),
        ("щука", "щука"),
        ("молоко", "молоко"),
        ("доброе утро", "доброе утро"),
        ("москва", "москва"),
        ("спасибо", "спасибо"),
        ("как дела", "как дела"),
        ("солнце", "солнце"),
    ],
)
def test_morse_encode_decode_round_trip(text, expected):
    assert from_morse(to_morse(text)) == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (".... . .-.. .-.. --- / .-- --- .-. .-.. -..", "hello world"),
        ("... --- ...", "sos"),
        ("..--- ----- ..--- -....", "2026"),
        (".... . .-.. .-.. --- | .-- --- .-. .-.. -..", "hello world"),
        (".--. .-. .. .-- . - / -- .. .-.", "привет мир"),
        ("....  .   .-.. .-.. ---", "hello"),
        ("/.--. .-. .. .-- . -/", "привет"),
        (".... . .-.. .-.. ---", "hello"),
        ("--.-- -.--", "ъы"),
        ("---. ----", "чш"),
    ],
)
def test_from_morse_decoding(code, expected):
    assert from_morse(code) == expected


def test_from_morse_language_override_and_separators():
    assert from_morse(".... . .-.. .-.. ---", lang="en") == "hello"
    assert from_morse(".... . .-.. .-.. ---", lang="ru") == "хелло"
    assert from_morse(to_morse("привет"), lang="ru") == "привет"
    assert from_morse(".--. .-. .. .-- . -", lang="en") == "priwet"
    assert from_morse(".-|-...", lang="ru") == "а б"
    assert from_morse(".-|-...", lang="en") == "a b"
    # Юникодные тире и переводы строк.
    assert from_morse(".... .\n.—.. .-.. ---") == "hello"
    assert from_morse(".——. .-. .. .—— . -", lang="ru") == "привет"


@pytest.mark.parametrize(
    "bad",
    ["", "   ", " / | / ", "abc", "привет", "....-.-", ".- .....-", ". - ?", None],
)
def test_from_morse_errors(bad):
    with pytest.raises(TextKitError):
        from_morse(bad)  # type: ignore[arg-type]


def test_from_morse_unknown_language_and_missing_symbols():
    with pytest.raises(TextKitError):
        from_morse("... --- ...", lang="klingon")
    with pytest.raises(TextKitError):
        from_morse("... --- ...", lang=5)  # type: ignore[arg-type]
    with pytest.raises(TextKitError):
        from_morse("---. ----", lang="en")


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("переведи привет в азбуку морзе", "«привет» по-морзянке: .--. .-. .. .-- . -"),
        ("Переведи привет в азбуку морзе!", "«привет» по-морзянке: .--. .-. .. .-- . -"),
        ("закодируй морзянкой SOS", "«SOS» по-морзянке: ... --- ..."),
        ("зашифруй морзе hello world", "«hello world» по-морзянке: .... . .-.. .-.. --- / .-- --- .-. .-.. -.."),
        ("морзе привет", "«привет» по-морзянке: .--. .-. .. .-- . -"),
        ("морзе SOS", "«SOS» по-морзянке: ... --- ..."),
        ("переведи в морзе 2026", "«2026» по-морзянке: ..--- ----- ..--- -...."),
        (
            "расшифруй морзе .... . .-.. .-.. --- / .-- --- .-. .-.. -..",
            "«.... . .-.. .-.. --- / .-- --- .-. .-.. -..» по-морзянке — это hello world.",
        ),
        (
            "Расшифруй морзе .... . .-.. .-.. --- / .-- --- .-. .-.. -..?",
            "«.... . .-.. .-.. --- / .-- --- .-. .-.. -..» по-морзянке — это hello world.",
        ),
        (
            "декодируй морзянку ... --- ...",
            "«... --- ...» по-морзянке — это sos.",
        ),
        (
            "морзе .--. .-. .. .-- . - / -- .. .-.",
            "«.--. .-. .. .-- . - / -- .. .-.» по-морзянке — это привет мир.",
        ),
        (
            "переведи .... . .-.. .-.. --- в текст",
            "«.... . .-.. .-.. ---» по-морзянке — это hello.",
        ),
        (
            "переведи с морзе .--. .-. .. .-- . -",
            "«.--. .-. .. .-- . -» по-морзянке — это привет.",
        ),
        (
            "что означает .... . .-.. .-.. ---",
            "«.... . .-.. .-.. ---» по-морзянке — это hello.",
        ),
    ],
)
def test_handle_morse_success_and_preserves_morse_symbols(phrase, expected):
    assert handle(phrase) == expected


@pytest.mark.parametrize(
    "phrase",
    [
        "переведи в морзе !!!",
        "расшифруй морзе ....-.-",
        "расшифруй морзе abc",
        "закодируй морзянкой ???",
    ],
)
def test_handle_morse_errors_are_messages(phrase):
    reply = handle(phrase)
    assert isinstance(reply, str)
    assert "Морзе" in reply or "морзе" in reply


# ===========================================================================
# 3. Транслитерация
# ===========================================================================

def test_transliterate_contract_examples():
    assert transliterate("Мия") == "Miya"
    assert transliterate("Привет") == "Privet"
    assert transliterate("ёж") == "ezh"
    assert transliterate("Привет, Мия!") == "Privet, Miya!"
    assert transliterate("Привет, Мия") == "Privet, Miya"


def test_transliterate_full_alphabet_table():
    lower = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
    expected_lower = "abvgdeezhziyklmnoprstufkhtschshshchyeyuya"
    assert transliterate(lower) == expected_lower
    assert transliterate(lower.upper()) == expected_lower.upper()


@pytest.mark.parametrize(
    ("ru", "latin"),
    [
        ("а", "a"), ("б", "b"), ("в", "v"), ("г", "g"), ("д", "d"), ("е", "e"),
        ("ё", "e"), ("ж", "zh"), ("з", "z"), ("и", "i"), ("й", "y"), ("к", "k"),
        ("л", "l"), ("м", "m"), ("н", "n"), ("о", "o"), ("п", "p"), ("р", "r"),
        ("с", "s"), ("т", "t"), ("у", "u"), ("ф", "f"), ("х", "kh"), ("ц", "ts"),
        ("ч", "ch"), ("ш", "sh"), ("щ", "shch"), ("ъ", ""), ("ы", "y"), ("ь", ""),
        ("э", "e"), ("ю", "yu"), ("я", "ya"),
    ],
)
def test_transliterate_letters(ru, latin):
    assert transliterate(ru) == latin
    # Одиночная заглавная буква — как начало слова: «Ж» -> «Zh».
    assert transliterate(ru.upper()) == latin.capitalize()


def test_transliterate_preserves_case_and_non_russian():
    assert transliterate("Москва — столица") == "Moskva — stolitsa"
    assert transliterate("Щука") == "Shchuka"
    assert transliterate("ЩУКА") == "SHCHUKA"
    assert transliterate("Доброе утро") == "Dobroe utro"
    assert transliterate("Hello, мир 2026!") == "Hello, mir 2026!"
    assert transliterate("МоСкВа") == "MoSkVa"
    assert transliterate("МИЯ") == "MIYA"
    assert transliterate("ЁЖ") == "EZH"
    assert transliterate("Любовь") == "Lyubov"
    assert transliterate("объём") == "obem"
    assert transliterate("съесть") == "sest"
    assert transliterate("hello") == "hello"
    assert transliterate("") == ""


def test_transliterate_rejects_non_string():
    with pytest.raises(TextKitError):
        transliterate(None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("транслит Привет, Мия", "Привет, Мия → Privet, Miya"),
        ("Транслит Привет, Мия!", "Привет, Мия → Privet, Miya"),
        ("транслитерируй Москва — столица", "Москва — столица → Moskva — stolitsa"),
        ("напиши латиницей Доброе утро", "Доброе утро → Dobroe utro"),
        ("как будет по-латински Щука", "Щука → Shchuka"),
        ("как по-латински будет Щука?", "Щука → Shchuka"),
        ("переведи Привет в латиницу", "Привет → Privet"),
        ("натранслируй", None),  # не наша команда
        ("транслит «Привет»", "Привет → Privet"),
        ("транслитерируй ёж", "ёж → ezh"),
    ],
)
def test_handle_transliteration(phrase, expected):
    if expected is None:
        assert handle(phrase) is None
    else:
        assert handle(phrase) == expected


def test_handle_transliteration_without_russian_returns_explanation():
    reply = handle("транслит hello world")
    assert reply is not None
    assert "hello world → hello world" in reply
    assert "русских букв нет" in reply
    assert "Напишите" in handle("транслит")


# ===========================================================================
# 4. Статистика текста
# ===========================================================================

def test_text_stats_basic_counts():
    stats = text_stats("Привет, мир! Как дела?")
    assert stats["words"] == 4
    assert stats["chars_with_spaces"] == 22
    assert stats["chars_no_spaces"] == 19
    assert stats["letters"] == 16
    assert stats["sentences"] == 2
    # Поля доступны и как атрибуты (датакласс-подобный dict).
    assert stats.words == stats["words"] == 4
    assert stats.chars_with_spaces == 22
    assert isinstance(stats, dict)
    assert stats.get("sentences") == 2


def test_text_stats_sentence_and_word_logic():
    many = text_stats("Раз. Два! Три? Четыре… Пять")
    assert many["sentences"] == 5
    assert many["words"] == 5
    number = text_stats("Цена 2.5 рубля. Дёшево!")
    assert number["sentences"] == 2
    assert number["words"] == 4
    hyphen = text_stats("Санкт-Петербург — большой город")
    assert hyphen["words"] == 3
    assert hyphen["sentences"] == 1
    no_punct = text_stats("просто текст")
    assert no_punct["sentences"] == 1
    assert no_punct["words"] == 2
    ellipsis = text_stats("Привет... Как дела?!")
    assert ellipsis["sentences"] == 2
    assert ellipsis["words"] == 3


def test_text_stats_reading_and_speaking_time():
    stats = text_stats("один два три четыре")
    assert stats["words"] == 4
    assert stats["reading_seconds"] == pytest.approx(4 * 60 / 180, abs=0.1)
    assert stats["speaking_seconds"] == pytest.approx(2.0)
    assert stats["reading_seconds"] < stats["speaking_seconds"]
    single = text_stats("слово")
    assert single["reading_seconds"] > 0
    assert single["speaking_seconds"] > 0


@pytest.mark.parametrize("bad", ["", "   ", "\n\t ", None, 42])
def test_text_stats_empty_or_non_string_raises(bad):
    with pytest.raises(TextKitError):
        text_stats(bad)  # type: ignore[arg-type]


def test_letter_stats_vowels_and_consonants():
    assert letter_stats("молоко") == {"letters": 6, "vowels": 3, "consonants": 3}
    assert letter_stats("Молоко") == {"letters": 6, "vowels": 3, "consonants": 3}
    assert letter_stats("ёлка") == {"letters": 4, "vowels": 2, "consonants": 2}
    assert letter_stats("съесть") == {"letters": 6, "vowels": 1, "consonants": 3}
    assert letter_stats("Привет, мир!") == {"letters": 9, "vowels": 3, "consonants": 6}
    assert letter_stats("мяч") == {"letters": 3, "vowels": 1, "consonants": 2}
    assert letter_stats("123!") == {"letters": 0, "vowels": 0, "consonants": 0}
    with pytest.raises(TextKitError):
        letter_stats("")
    with pytest.raises(TextKitError):
        letter_stats(None)  # type: ignore[arg-type]


def test_format_helpers_and_plurals():
    line = format_stats(text_stats("Привет, мир! Как дела?"))
    assert line == (
        "Слов: 4, символов: 22 (без пробелов: 19), предложений: 2. "
        "Примерно 2 секунды вслух."
    )
    one = format_stats(text_stats("слово"))
    assert "Примерно 1 секунду вслух." in one
    five = format_stats(text_stats("один два три четыре пять"))
    assert "Примерно 3 секунды вслух." in five or "Примерно 2 секунды вслух." in five
    assert format_letter_stats("молоко") == (
        "В слове «молоко» 6 букв, 3 гласные и 3 согласные."
    )
    assert format_letter_stats("мяч") == (
        "В слове «мяч» 3 буквы, 1 гласная и 2 согласные."
    )
    assert format_letter_stats("ёж") == (
        "В слове «ёж» 2 буквы, 1 гласная и 1 согласная."
    )
    assert "В тексте «Привет, мир!»" in format_letter_stats(
        "Привет, мир!", word=False
    )


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        (
            "сколько слов в тексте Привет, мир! Как дела?",
            "Слов: 4, символов: 22 (без пробелов: 19), предложений: 2. Примерно 2 секунды вслух.",
        ),
        (
            "Сколько слов в тексте Привет, мир! Как дела?",
            "Слов: 4, символов: 22 (без пробелов: 19), предложений: 2. Примерно 2 секунды вслух.",
        ),
        (
            "статистика текста Привет, мир! Как дела?",
            "Слов: 4, символов: 22 (без пробелов: 19), предложений: 2. Примерно 2 секунды вслух.",
        ),
        (
            "статистика текста: Привет, мир! Как дела?",
            "Слов: 4, символов: 22 (без пробелов: 19), предложений: 2. Примерно 2 секунды вслух.",
        ),
        (
            "посчитай слова в предложении Привет, мир! Как дела?",
            "Слов: 4, символов: 22 (без пробелов: 19), предложений: 2. Примерно 2 секунды вслух.",
        ),
        (
            "сколько символов в тексте Привет, мир! Как дела?",
            "Слов: 4, символов: 22 (без пробелов: 19), предложений: 2. Примерно 2 секунды вслух.",
        ),
        (
            "сколько букв в слове молоко",
            "В слове «молоко» 6 букв, 3 гласные и 3 согласные.",
        ),
        (
            "Сколько букв в слове «молоко»?",
            "В слове «молоко» 6 букв, 3 гласные и 3 согласные.",
        ),
        (
            "сколько гласных в слове молоко",
            "В слове «молоко» 6 букв, 3 гласные и 3 согласные.",
        ),
        (
            "сколько согласных в слове мяч",
            "В слове «мяч» 3 буквы, 1 гласная и 2 согласные.",
        ),
    ],
)
def test_handle_stats_success(phrase, expected):
    assert handle(phrase) == expected


@pytest.mark.parametrize(
    "phrase",
    [
        "статистика текста",
        "статистика текста:   ",
        "сколько слов в тексте",
        "сколько слов в тексте   ",
        "посчитай слова в предложении",
        "сколько букв в слове",
        "сколько символов в тексте",
    ],
)
def test_handle_stats_empty_text_gives_message(phrase):
    reply = handle(phrase)
    assert isinstance(reply, str)
    assert reply.strip() != ""
    assert "Пуст" in reply or "Напишите" in reply


def test_handle_stats_letters_in_text():
    reply = handle("сколько букв в тексте Привет, мир!")
    assert reply is not None
    assert "9 букв" in reply
    assert "3 гласные" in reply
    assert "6 согласных" in reply


# ===========================================================================
# handle: общий контракт, чужие фразы, устойчивость
# ===========================================================================

def test_handle_signature_and_ignores_now_cfg():
    sig = inspect.signature(handle)
    assert list(sig.parameters) == ["text", "now", "cfg"]
    assert sig.parameters["now"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["cfg"].kind is inspect.Parameter.KEYWORD_ONLY
    assert handle("переведи 2026 в римские", now=None, cfg=None) == (
        "2026 римскими цифрами — MMXXVI."
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "",
        "   ",
        "привет",
        "привет, как дела?",
        "какая сегодня погода?",
        "переведи это на английский",
        "переведи слово cat на русский",
        "сколько будет два плюс два?",
        "сколько времени?",
        "статистика матча",
        "римские каникулы",
        "морзе",
        "посчитай до десяти",
        "расскажи анекдот",
        "SOS",
        "2026",
        "MCMXCIV",
        None,
        42,
    ],
)
def test_handle_returns_none_for_foreign_or_empty(phrase):
    assert handle(phrase) is None  # type: ignore[arg-type]


def test_handle_never_raises_on_weird_input():
    weird = [
        "переведи " + "9" * 500 + " в римские",
        "переведи " + "M" * 1000 + " в арабские",
        "транслит " + "я" * 2000,
        "расшифруй морзе " + "." * 1000,
        "статистика текста " + "слово " * 500 + "!",
        "сколько букв в слове " + "а" * 1500,
        "переведи в морзе " + "🔥" * 100,
        "расшифруй морзе " + "?" * 50,
        "переведи .-.-.-.-.-.- в арабские",
        "переведи ١٢٣ в римские",
        "морзе \x00\x01",
        "транслит \n\t Привет \n",
        "статистика текста 12345",
        "сколько слов в тексте ...",
    ]
    for phrase in weird:
        try:
            reply = handle(phrase)
        except Exception as exc:  # pragma: no cover
            pytest.fail(f"handle бросил {type(exc).__name__}: {exc}")
        assert reply is None or isinstance(reply, str)


def test_module_is_local_and_has_no_network_imports():
    source = MODULE_PATH.read_text(encoding="utf-8")
    for banned in ("import requests", "import socket", "urllib", "httpx", "http.client", "os.system", "subprocess"):
        assert banned not in source
    assert "print(" not in source
    assert "logging" not in source
    # handle не должен содержать реальных eval/exec.
    for token in ("eval(", "exec("):
        assert token not in source
    # re.compile — обычная работа с регулярками; опасен только compile() кода.
    assert "compile(" not in source.replace("re.compile(", "")


def test_pure_functions_do_not_mutate_input_and_handle_has_no_side_effects(tmp_path):
    marker = tmp_path / "marker.txt"
    payload = "Привет, мир! 2026?"
    for func in (to_morse, transliterate, text_stats, letter_stats):
        func(payload)
    assert payload == "Привет, мир! 2026?"
    reply = handle(f"транслит __import__('pathlib').Path(r'{marker}').write_text('x')")
    assert reply is not None
    assert not marker.exists()
    assert handle(f"статистика текста {marker}") is not None
    assert not marker.exists()
