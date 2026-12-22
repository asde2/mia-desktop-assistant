"""Мия 3.0: безопасный калькулятор и русские математические фразы."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.brain.calc import (
    CalcError,
    answer,
    evaluate,
    format_result,
    normalize_expression,
    words_to_number,
)


# ------------------------------------------------------------------ evaluate
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("2 + 2 * 2", 6),
        ("(2 + 2) * 2", 8),
        ("-5 + 2", -3),
        ("--5", 5),
        ("10 - 4 - 3", 3),
        ("10 / 4", 2.5),
        ("10 // 3", 3),
        ("10 % 3", 1),
        ("2 ** 10", 1024),
        ("2 ^ 3", 8),
        ("1_000 + 1", 1001),
        ("2,5 + 1,5", 4),
        ("sqrt(144)", 12),
        ("sqrt(2)", 1.414214),
        ("sin(0)", 0),
        ("cos(0)", 1),
        ("log(100, 10)", 2),
        ("log(8, 2)", 3),
        ("ln(e)", 1),
        ("log10(1000)", 3),
        ("exp(0)", 1),
        ("abs(-3.5)", 3.5),
        ("round(3.14159, 2)", 3.14),
        ("round(3.6)", 4),
        ("floor(2.9)", 2),
        ("ceil(2.1)", 3),
        ("min(3, 1, 2)", 1),
        ("max(1, 5, 2)", 5),
        ("pi", 3.141593),
    ],
)
def test_evaluate_safe_math(expression: str, expected: float) -> None:
    result = evaluate(expression)
    assert result == pytest.approx(expected, abs=1e-6) if isinstance(result, float) or isinstance(expected, float) else result == expected


def test_evaluate_returns_reasonable_types() -> None:
    assert evaluate("2+2") == 4
    assert evaluate("1/2") == 0.5
    assert isinstance(evaluate("2+2"), (int, float))


@pytest.mark.parametrize(
    "expression",
    [
        "", "   ", "(2+3", "2+3)", "2 + * 3", "один плюс два", "foo(1)",
        "__import__('os')", "open('x')", "__builtins__", "(1).__class__",
        "().__class__", "lambda: 1", "[x for x in [1]]", "[1,2,3]", "'abc'",
        "1 if 2 else 3", "2 < 3", "True + 1", "1 << 2", "1 / 0", "1 // 0",
        "1 % 0", "sqrt(-1)", "log(0)", "log(8, 1)", "2 ** 100000", "9 ** 9 ** 9",
        "sqrt(1, 2)", "round(1, 2, 3)", "min()", "round(1, 100)", "nan", "inf",
        "x + 1", "1+" * 150 + "1",
    ],
)
def test_evaluate_rejects_unsafe_or_invalid(expression: str) -> None:
    with pytest.raises(CalcError):
        evaluate(expression)


def test_evaluate_rejects_nonfinite_results() -> None:
    with pytest.raises(CalcError):
        evaluate("1e999")
    with pytest.raises(CalcError):
        evaluate("10 ** 10 ** 10")
    with pytest.raises(CalcError):
        evaluate(123)
    with pytest.raises(CalcError):
        evaluate("1" * 300)


def test_calc_has_no_dynamic_code_execution_calls() -> None:
    import ast
    from app.brain import calc as calc_mod

    source = Path(calc_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert not ({"eval", "exec", "compile", "__import__"} & called)
    assert "ast.parse" in source


# ------------------------------------------------------------ русские числа
@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("ноль", 0), ("нуль", 0), ("один", 1), ("одна", 1), ("две", 2),
        ("десять", 10), ("одиннадцать", 11), ("двадцать", 20),
        ("двадцать три", 23), ("сто", 100), ("сто двадцать пять", 125),
        ("двести сорок", 240), ("одна тысяча", 1000), ("тысяча", 1000),
        ("две тысячи двадцать шесть", 2026),
        ("сто пятьдесят тысяч", 150000),
        ("два миллиона триста тысяч", 2300000),
        ("пять миллиардов", 5000000000),
    ],
)
def test_words_to_number(phrase: str, expected: int) -> None:
    assert words_to_number(phrase) == expected


@pytest.mark.parametrize("phrase", ["", "привет", "двадцать котиков", "123", "очень много"])
def test_words_to_number_rejects_non_numerals(phrase: str) -> None:
    assert words_to_number(phrase) is None


# -------------------------------------------------------------- нормализация
@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("сколько будет двадцать три умножить на семь", "23*7"),
        ("посчитай 2 плюс 2", "2+2"),
        ("вычисли 10 разделить на 4", "10/4"),
        ("чему равно пять в квадрате", "5**2"),
        ("2 плюс 2 умножить на 2", "2+2*2"),
        ("2 x 3", "2*3"),
        ("2 × 3", "2*3"),
        ("10 − 3", "10-3"),
        ("корень из 144", "sqrt(144)"),
    ],
)
def test_normalize_expression(phrase: str, expected: str) -> None:
    assert normalize_expression(phrase) == expected


def test_normalize_decimal_comma_and_empty() -> None:
    assert normalize_expression("2,5 умножить на 4") == "2.5*4"
    assert normalize_expression("две запятая пять плюс один") == "2.5+1"
    assert normalize_expression("Сколько будет?") == ""
    assert normalize_expression("   ") == ""
    with pytest.raises(CalcError):
        normalize_expression(123)  # type: ignore[arg-type]


# -------------------------------------------------------------------- answer
@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("Сколько будет двадцать три умножить на семь?", "161"),
        ("два плюс два", "4"),
        ("два плюс два умножить на два", "6"),
        ("(два плюс два) умножить на два", "8"),
        ("минус пять плюс два", "-3"),
        ("2,5 плюс 1,5", "4"),
        ("две запятая пять умножить на два", "5"),
        ("десять разделить на четыре", "2.5"),
        ("минус один разделить на два", "-0.5"),
        ("пять в кубе", "125"),
        ("два в квадрате", "4"),
        ("корень из 144 плюс 2", "14"),
        ("корень из шестнадцати плюс два в квадрате", "8"),
        ("sqrt(144) + 2", "14"),
        ("20% от 150", "30"),
        ("20 процентов от 150", "30"),
        ("15% от 200", "30"),
        ("сколько процентов от 150 составляет 30", "20"),
        ("сколько процентов составляет 30 от 150", "20"),
        ("200 увеличить на 10%", "220"),
        ("увеличь 200 на 10%", "220"),
        ("уменьши 200 на 10%", "180"),
        ("две тысячи двадцать шесть минус тысяча", "1026"),
        ("log(8, 2)", "3"),
        ("round(3.14159, 2)", "3.14"),
        ("round(3,14159, 2)", "3.14"),
        ("2 ** 10", "1024"),
        ("10 % 3", "1"),
        ("min(3, 1, 2)", "1"),
        ("max(1, 5, 2)", "5"),
        ("sin(0)", "0"),
        ("cos(0)", "1"),
        ("abs(-3)", "3"),
        ("floor(2.9)", "2"),
        ("ceil(2.1)", "3"),
    ],
)
def test_answer_phrases(phrase: str, expected: str) -> None:
    assert answer(phrase) == expected


def test_answer_error_cases() -> None:
    for phrase in ("", "   ", "сколько будет", "1/0", "foo(1)", "__import__('os')", "2 ** 100000"):
        with pytest.raises(CalcError):
            answer(phrase)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (4.0, "4"), (4, "4"), (3.1415926, "3.141593"), (-0.5, "-0.5"),
        (0.0, "0"), (-0.0, "0"), (2.5000, "2.5"), (1 / 3, "0.333333"),
        (0.0000001, "0"),
    ],
)
def test_format_result(value: float, expected: str) -> None:
    assert format_result(value) == expected


def test_format_result_rejects_bad_values() -> None:
    for value in (float("nan"), float("inf"), float("-inf"), True, "4", None, 1 + 2j):
        with pytest.raises(CalcError):
            format_result(value)
