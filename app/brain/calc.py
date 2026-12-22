"""Мия 3.0: безопасный калькулятор и русские математические фразы.

Никаких ``eval``/``exec``/``compile``: выражение разбирается через ``ast.parse``
и вычисляется рекурсивным обходом белого списка узлов.  Понимает как обычную
запись (``23 * 7 + 15``), так и голосовые фразы вроде «двадцать три умножить
на семь», «20% от 150», «корень из 144 плюс 2».
"""
from __future__ import annotations

import ast
import math
import operator
import re
from typing import Any


class CalcError(ValueError):
    """Понятная пользователю ошибка вычисления (не раскрывает внутренности)."""


MAX_EXPRESSION_LENGTH = 256
MAX_NODES = 128
MAX_EXPONENT = 100

_BINARY_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_CONSTANTS: dict[str, float] = {"pi": math.pi, "e": math.e, "tau": math.tau}

_FUNCTIONS: dict[str, Any] = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "log": math.log,
    "ln": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "min": min,
    "max": max,
}

_UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_FUNC_ARITY: dict[str, tuple[int, int | None]] = {
    "sqrt": (1, 1), "sin": (1, 1), "cos": (1, 1), "tan": (1, 1),
    "asin": (1, 1), "acos": (1, 1), "atan": (1, 1), "log": (1, 2),
    "ln": (1, 1), "log10": (1, 1), "exp": (1, 1), "abs": (1, 1),
    "round": (1, 2), "floor": (1, 1), "ceil": (1, 1),
    "min": (1, None), "max": (1, None),
}


# ------------------------------------------------------------ русские числа
_UNITS = {
    "ноль": 0, "нуль": 0, "один": 1, "одна": 1, "одно": 1, "два": 2, "две": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12,
    "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
}
_TENS = {
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90,
}
_HUNDREDS = {
    "сто": 100, "двести": 200, "триста": 300, "четыреста": 400,
    "пятьсот": 500, "шестьсот": 600, "семьсот": 700, "восемьсот": 800,
    "девятьсот": 900,
}
# Падежные формы, чтобы понимать «корень из шестнадцати», «около пяти» и т.п.
_UNITS.update({
    "одного": 1, "одной": 1, "двух": 2, "трех": 3, "четырех": 4, "пяти": 5,
    "шести": 6, "семи": 7, "восьми": 8, "девяти": 9, "десяти": 10,
    "одиннадцати": 11, "двенадцати": 12, "тринадцати": 13, "четырнадцати": 14,
    "пятнадцати": 15, "шестнадцати": 16, "семнадцати": 17, "восемнадцати": 18,
    "девятнадцати": 19, "тыще": 1000, "тыщи": 1000, "тыщ": 1000,
})
_TENS.update({
    "двадцати": 20, "тридцати": 30, "пятидесяти": 50, "шестидесяти": 60,
    "семидесяти": 70, "восьмидесяти": 80, "девяноста": 90,
})
_HUNDREDS.update({
    "ста": 100, "двухсот": 200, "трехсот": 300, "четырехсот": 400,
    "пятисот": 500, "шестисот": 600, "семисот": 700, "восьмисот": 800,
    "девятисот": 900,
})
_SCALES = {
    "тысяча": 1_000, "тысячи": 1_000, "тысяч": 1_000,
    "миллион": 1_000_000, "миллиона": 1_000_000, "миллионов": 1_000_000,
    "миллиард": 1_000_000_000, "миллиарда": 1_000_000_000,
    "миллиардов": 1_000_000_000,
}
_NUMBER_WORDS = frozenset(set(_UNITS) | set(_TENS) | set(_HUNDREDS) | set(_SCALES))
_SKIP_NUMBER_WORDS = frozenset({"и"})
_NUM_TOKEN_RE = re.compile(r"[а-яёa-z]+|\d+(?:[.,]\d+)?|[()+\-*/^%×÷−]|\S", re.IGNORECASE)


def words_to_number(phrase: str) -> int | None:
    """Перевести русское числительное в целое (от «ноль» до миллиардов)."""
    if not isinstance(phrase, str):
        return None
    words = [w for w in re.findall(r"[а-яё]+", phrase.lower().replace("ё", "е")) if w]
    if not words:
        return None
    total = 0
    current = 0
    seen = False
    for word in words:
        if word in _SKIP_NUMBER_WORDS:
            continue
        if word in _UNITS:
            current += _UNITS[word]
            seen = True
        elif word in _TENS:
            current += _TENS[word]
            seen = True
        elif word in _HUNDREDS:
            current += _HUNDREDS[word]
            seen = True
        elif word in _SCALES:
            scale = _SCALES[word]
            if current == 0:
                current = 1
            total += current * scale
            current = 0
            seen = True
        else:
            return None
    if not seen:
        return None
    return int(total + current)


# ------------------------------------------------------------ нормализация
_PREFIXES = (
    "сколько будет", "сколько равно", "чему равно", "чему равен", "чему равна",
    "посчитай пожалуйста", "посчитай", "вычисли", "реши пример", "реши выражение",
    "калькулятор", "найди значение выражения", "найди значение",
)
_FUNCTION_WORDS = {
    "синус": "sin", "косинус": "cos", "тангенс": "tan", "арксинус": "asin",
    "арккосинус": "acos", "арктангенс": "atan", "квадратный корень": "sqrt",
    "логарифм": "log", "натуральный логарифм": "ln", "модуль": "abs",
    "округли": "round", "минимум": "min", "максимум": "max",
}


def _strip_prefix(text: str) -> str:
    value = text.strip().lower().replace("ё", "е")
    value = value.strip(" \t\r\n?!.:;,")
    changed = True
    while changed:
        changed = False
        for prefix in _PREFIXES:
            if value == prefix:
                return ""
            if value.startswith(prefix + " ") or value.startswith(prefix + ":"):
                value = value[len(prefix):].strip(" \t\r\n?!.:;,")
                changed = True
                break
    return value


def _convert_numeral_runs(text: str) -> str:
    tokens = _NUM_TOKEN_RE.findall(text)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        low = token.lower().replace("ё", "е")
        if low in _NUMBER_WORDS:
            j = i
            parts: list[str] = []
            while j < len(tokens):
                cand = tokens[j].lower().replace("ё", "е")
                if cand in _NUMBER_WORDS or (cand in _SKIP_NUMBER_WORDS and j + 1 < len(tokens)
                                             and tokens[j + 1].lower().replace("ё", "е") in _NUMBER_WORDS):
                    parts.append(cand)
                    j += 1
                else:
                    break
            number = words_to_number(" ".join(parts))
            if number is not None:
                out.append(str(number))
                i = j
                continue
        # десятичная запятая и десятичный разделитель
        if re.fullmatch(r"\d+,\d+", token):
            out.append(token.replace(",", "."))
        elif token == "запятая":
            out.append(".")
        else:
            out.append(token.lower())
        i += 1
    return "".join(out) if _needs_tight_join(tokens) else " ".join(out)


# Токенайзер сохраняет разделители только для слов; для математики удобнее
# склеивать без пробелов, но между словами оставлять пробел для regex-замен.
def _needs_tight_join(_tokens: list[str]) -> bool:
    return False


def _replace_word_ops(text: str) -> str:
    s = text
    s = s.replace("умножить на", "*").replace("помножить на", "*")
    s = s.replace("разделить на", "/").replace("поделить на", "/").replace("делить на", "/")
    s = s.replace("в квадрате", "**2").replace("в кубе", "**3")
    s = s.replace("скобка открывается", "(").replace("открыть скобку", "(")
    s = s.replace("скобка закрывается", ")").replace("закрыть скобку", ")")
    s = re.sub(r"(?<![а-яёa-z])плюс(?![а-яёa-z])", "+", s)
    s = re.sub(r"(?<![а-яёa-z])минус(?![а-яёa-z])", "-", s)
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    for word, func in sorted(_FUNCTION_WORDS.items(), key=lambda kv: -len(kv[0])):
        s = re.sub(rf"(?<![а-яёa-z]){re.escape(word)}(?![а-яёa-z])", func, s)
    # «корень из 144» и «корень из (144)» → sqrt(...)
    s = re.sub(r"корень\s+из\s*\(([^()]+)\)", r"sqrt(\1)", s)
    s = re.sub(r"корень\s+из\s+(\d+(?:\.\d+)?)", r"sqrt(\1)", s)
    s = re.sub(r"квадратный\s+корень\s*\(([^()]+)\)", r"sqrt(\1)", s)
    s = re.sub(r"квадратный\s+корень\s+(\d+(?:\.\d+)?)", r"sqrt(\1)", s)
    # функция без скобок: «синус 30», «sqrt 144», «abs -3»
    s = re.sub(
        r"(?<![а-яёa-z0-9_])(sqrt|sin|cos|tan|asin|acos|atan|log|ln|log10|exp|abs|round|floor|ceil|min|max)\s+(-?\d+(?:\.\d+)?)(?!\s*\()",
        r"\1(\2)",
        s,
    )
    return s


def _replace_percent_phrases(text: str) -> str:
    s = text
    # «увеличь 200 на 10%» → 220, «200 увеличить на 10%» → 220; аналогично уменьшить.
    s = re.sub(
        r"(\d+(?:\.\d+)?)\s+увелич(?:ить|ь|и)?\s+на\s+(\d+(?:\.\d+)?)\s*(?:%|процент(?:а|ов)?)",
        r"((\1)*(1+(\2)/100))",
        s,
    )
    s = re.sub(
        r"увелич(?:ить|ь|и)?\s+(\d+(?:\.\d+)?)\s+на\s+(\d+(?:\.\d+)?)\s*(?:%|процент(?:а|ов)?)",
        r"((\1)*(1+(\2)/100))",
        s,
    )
    s = re.sub(
        r"(\d+(?:\.\d+)?)\s+уменьш(?:ить|ь|и)?\s+на\s+(\d+(?:\.\d+)?)\s*(?:%|процент(?:а|ов)?)",
        r"((\1)*(1-(\2)/100))",
        s,
    )
    s = re.sub(
        r"уменьш(?:ить|ь|и)?\s+(\d+(?:\.\d+)?)\s+на\s+(\d+(?:\.\d+)?)\s*(?:%|процент(?:а|ов)?)",
        r"((\1)*(1-(\2)/100))",
        s,
    )
    # «сколько процентов от 150 составляет 30» / «30 от 150 это сколько процентов»
    s = re.sub(
        r"сколько\s+процент(?:ов|а)?\s+от\s+(\d+(?:\.\d+)?)\s+составля(?:ет|ют)\s+(\d+(?:\.\d+)?)",
        r"((\2)/\1*100)",
        s,
    )
    s = re.sub(
        r"сколько\s+процент(?:ов|а)?\s+составля(?:ет|ют)\s+(\d+(?:\.\d+)?)\s+от\s+(\d+(?:\.\d+)?)",
        r"((\1)/\2*100)",
        s,
    )
    # «20% от 150» / «20 процентов от 150» → ((20)/100*150)
    s = re.sub(
        r"(\d+(?:\.\d+)?)\s*(?:%|процент(?:а|ов)?)\s+от\s+(\d+(?:\.\d+)?)",
        r"((\1)/100*\2)",
        s,
    )
    # одиночный процент: «20%» / «20 процентов» → ((20)/100)
    s = re.sub(
        r"(\d+(?:\.\d+)?)\s*(?:%|процент(?:а|ов)?)(?![а-яёa-z0-9])(?!\s*[\d(])",
        r"((\1)/100)",
        s,
    )
    return s


def normalize_expression(text: str) -> str:
    """Превратить голосовую/письменную фразу в математическое выражение."""
    if not isinstance(text, str):
        raise CalcError("выражение должно быть строкой")
    s = _strip_prefix(text)
    if not s:
        return ""
    s = s.replace("ё", "е")
    # знак ×/x между числами
    s = re.sub(r"(?<=\d)\s*[xх]\s*(?=\d)", "*", s)
    # Десятичная запятая без пробела: 2,5 → 2.5; запятая-разделитель аргументов
    # функции остаётся запятой (log(8, 2), round(3.14159, 2)).
    s = re.sub(r"(?<=\d),(?=\d)", ".", s)
    s = _convert_numeral_runs(s)
    s = _replace_percent_phrases(s)
    s = _replace_word_ops(s)
    s = s.replace("запятая", ".")
    s = re.sub(r"\s+", " ", s).strip()
    # лишняя пунктуация по краям и внутри пробелов вокруг операторов
    s = s.strip(" ?!.;:")
    s = re.sub(r"\s*([+\-*/()^])\s*", r"\1", s)
    s = re.sub(r"\s*\.\s*", ".", s)
    s = re.sub(r"\s*,\s*", ",", s)
    return s.strip()


# --------------------------------------------------------------- вычисление
def _ensure_number(value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CalcError("получилось не число")
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise CalcError("результат слишком большой или не является числом")
    return value


_CALL_START_RE = re.compile(
    r"(?:sqrt|sin|cos|tan|asin|acos|atan|log|ln|log10|exp|abs|round|floor|ceil|min|max)\s*\("
)


def _normalize_decimal_commas(expr: str) -> str:
    """Заменить десятичные запятые, не трогая запятые-разделители аргументов функций."""
    spans: list[tuple[int, int]] = []
    for match in _CALL_START_RE.finditer(expr):
        depth = 0
        start = match.end() - 1
        end = -1
        for index in range(start, len(expr)):
            if expr[index] == "(":
                depth += 1
            elif expr[index] == ")":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        if end > start:
            spans.append((start, end))
    if not spans:
        return re.sub(r"(?<=\d),(?=\d)", ".", expr)
    out: list[str] = []
    for index, ch in enumerate(expr):
        inside_call = any(start <= index <= end for start, end in spans)
        if (
            ch == "," and not inside_call and index > 0 and index + 1 < len(expr)
            and expr[index - 1].isdigit() and expr[index + 1].isdigit()
        ):
            out.append(".")
        else:
            out.append(ch)
    return "".join(out)


def _eval_node(node: ast.AST) -> int | float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalcError("в выражении допустимы только числа")
        return _ensure_number(node.value)
    if isinstance(node, ast.Name):
        if node.id in _CONSTANTS:
            return _CONSTANTS[node.id]
        raise CalcError(f"неизвестное имя «{node.id}»")
    if isinstance(node, ast.UnaryOp):
        op = _UNARY_OPS.get(type(node.op))
        if op is None:
            raise CalcError("недопустимая унарная операция")
        return _ensure_number(op(_eval_node(node.operand)))
    if isinstance(node, ast.BinOp):
        op_type = type(node.op)
        op = _BINARY_OPS.get(op_type)
        if op is None:
            raise CalcError("недопустимая операция")
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if op_type is ast.Pow:
            if abs(right) > MAX_EXPONENT:
                raise CalcError(f"слишком большая степень (максимум {MAX_EXPONENT})")
            if abs(left) > 1e12 and right > 20:
                raise CalcError("слишком большое число для возведения в степень")
        if op_type in (ast.Div, ast.FloorDiv, ast.Mod) and right == 0:
            raise CalcError("деление на ноль невозможно")
        try:
            result = op(left, right)
        except ZeroDivisionError as exc:
            raise CalcError("деление на ноль невозможно") from exc
        except (OverflowError, ValueError) as exc:
            raise CalcError("результат выходит за допустимые пределы") from exc
        if isinstance(result, complex):
            raise CalcError("результат не является действительным числом")
        return _ensure_number(result)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise CalcError("можно вызывать только известные математические функции")
        name = node.func.id
        func = _FUNCTIONS.get(name)
        if func is None:
            raise CalcError(f"неизвестная функция «{name}»")
        if node.keywords:
            raise CalcError("именованные аргументы не поддерживаются")
        if any(isinstance(arg, ast.Starred) for arg in node.args):
            raise CalcError("распаковка аргументов не поддерживается")
        args = [_eval_node(arg) for arg in node.args]
        low, high = _FUNC_ARITY.get(name, (0, None))
        if len(args) < low or (high is not None and len(args) > high):
            raise CalcError(f"неверное число аргументов у функции {name}")
        if name in ("round",) and len(args) == 2:
            try:
                args[1] = int(args[1])
            except (TypeError, ValueError, OverflowError):
                raise CalcError("второй аргумент round должен быть целым")
            if not (-15 <= args[1] <= 15):
                raise CalcError("слишком много знаков для округления")
        try:
            result = func(*args)
        except ZeroDivisionError as exc:
            raise CalcError("деление на ноль невозможно") from exc
        except (ValueError, TypeError, OverflowError) as exc:
            raise CalcError("математическая ошибка в выражении") from exc
        if isinstance(result, complex):
            raise CalcError("результат не является действительным числом")
        return _ensure_number(result)
    raise CalcError("недопустимая конструкция в выражении")


def evaluate(expression: str) -> int | float:
    """Безопасно вычислить математическое выражение."""
    if not isinstance(expression, str):
        raise CalcError("выражение должно быть строкой")
    expr = expression.strip().replace("ё", "е")
    if not expr:
        raise CalcError("пустое выражение")
    if len(expr) > MAX_EXPRESSION_LENGTH:
        raise CalcError("слишком длинное выражение")
    expr = expr.replace("^", "**").replace("×", "*").replace("÷", "/").replace("−", "-")
    expr = _normalize_decimal_commas(expr)
    try:
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError) as exc:
        raise CalcError("не поняла выражение — проверь скобки и знаки") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_NODES:
        raise CalcError("слишком сложное выражение")
    try:
        result = _eval_node(tree)
    except RecursionError as exc:
        raise CalcError("слишком сложное выражение") from exc
    return _ensure_number(result)


def format_result(value: Any) -> str:
    """Короткая запись результата: без .0, до 6 знаков после точки."""
    number = _ensure_number(value)
    if isinstance(number, float):
        if abs(number) < 5e-7:
            return "0"
        if number.is_integer() and abs(number) < 1e16:
            return str(int(number))
        text = f"{number:.6f}".rstrip("0").rstrip(".")
        return text if text not in ("", "-0") else "0"
    return str(number)


def answer(text: str) -> str:
    """Нормализовать фразу, вычислить и вернуть короткий результат."""
    expression = normalize_expression(text)
    if not expression:
        raise CalcError("пустое выражение")
    return format_result(evaluate(expression))


__all__ = [
    "CalcError", "MAX_EXPRESSION_LENGTH", "answer", "evaluate", "format_result",
    "normalize_expression", "words_to_number",
]
