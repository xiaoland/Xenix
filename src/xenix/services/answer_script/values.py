"""JavaScript values as Python ones, with the conversions and comparisons the language defines.

Numbers are floats, null is None, arrays are lists and plain objects are dicts. Script code reaches
these values only through this package, so no Python attribute is ever visible to it.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Any, Final


class Undefined:
    __slots__ = ()

    def __repr__(self) -> str:
        return "undefined"

    def __bool__(self) -> bool:
        return False


UNDEFINED: Final = Undefined()
MAX_STRING = 65_536
MAX_ARRAY = 20_000
_EXACT = Context(prec=80)


class Thrown(Exception):
    """A JavaScript exception, which a script's own try statement may catch."""

    def __init__(self, value: Any) -> None:
        super().__init__(value)
        self.value = value


class LimitReached(Exception):
    """The answer used up its computation allowance; no script code can catch this."""


class Function:
    __slots__ = ("call", "name")

    def __init__(self, call: Callable[[Any, list[Any]], Any], name: str = "") -> None:
        self.call = call
        self.name = name


class Namespace(dict[str, Any]):
    """A read-only built-in object such as Math; some, such as Number, can also be called."""

    __slots__ = ("construct", "function")

    def __init__(
        self, members: dict[str, Any], function: Function | None = None, construct: Callable[[list[Any]], Any] | None = None,
    ) -> None:
        super().__init__(members)
        self.function = function
        self.construct = construct


class Component:
    __slots__ = ("kind",)

    def __init__(self, kind: str) -> None:
        self.kind = kind


class MapValue:
    """A Map, or a Set when each key stands for itself."""

    __slots__ = ("entries", "is_set")

    def __init__(self, *, is_set: bool) -> None:
        self.entries: dict[Any, tuple[Any, Any]] = {}
        self.is_set = is_set


def type_error(message: str) -> Thrown:
    return Thrown({"name": "TypeError", "message": message})


def range_error(message: str) -> Thrown:
    return Thrown({"name": "RangeError", "message": message})


def is_object(value: Any) -> bool:
    return isinstance(value, (dict, list, MapValue, Function, Component)) or type(value).__name__ == "DateValue"


def truthy(value: Any) -> bool:
    if isinstance(value, float):
        return value != 0 and value == value
    if isinstance(value, (str, bool)):
        return bool(value)
    return value is not None and value is not UNDEFINED


def type_of(value: Any) -> str:
    if value is UNDEFINED:
        return "undefined"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Function) or (isinstance(value, Namespace) and value.function is not None):
        return "function"
    return "object"


def identity(value: Any) -> Any:
    """A hashable stand-in under which SameValueZero-equal values are equal."""
    if isinstance(value, float):
        return ("number", "NaN" if value != value else value)
    if isinstance(value, str):
        return value
    if value is None or value is UNDEFINED or isinstance(value, bool):
        return (type(value).__name__, value)
    return ("object", id(value))


def number_text(value: float) -> str:
    if value != value:
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == 0:
        return "0"
    if value.is_integer() and abs(value) < 1e21:
        return format(Decimal(repr(value)).to_integral_value(), "f")
    text = repr(value)
    mantissa, _, exponent = text.partition("e")
    if not exponent:
        return text
    power = int(exponent)
    if -7 < power < 21:
        return format(Decimal(text), "f")
    return f"{mantissa.removesuffix('.0')}e{'+' if power > 0 else '-'}{abs(power)}"


def to_string(value: Any, depth: int = 0) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return number_text(value)
    if value is None:
        return "null"
    if value is UNDEFINED:
        return "undefined"
    if isinstance(value, list):
        if depth > 8 or len(value) > MAX_ARRAY:
            raise range_error("array is too deep")
        text = ",".join("" if item is None or item is UNDEFINED else to_string(item, depth + 1) for item in value)
        return checked(text)
    if isinstance(value, Function):
        return "function"
    if isinstance(value, dict) and "message" in value and "name" in value:
        return f"{to_string(value['name'], depth + 1)}: {to_string(value['message'], depth + 1)}"
    if hasattr(value, "text"):
        return str(value.text())
    return "[object Object]"


def checked(text: str) -> str:
    if len(text) > MAX_STRING:
        raise LimitReached
    return text


def text_number(text: str) -> float:
    text = text.strip()
    if not text:
        return 0.0
    if text in {"Infinity", "+Infinity"}:
        return math.inf
    if text == "-Infinity":
        return -math.inf
    # Python also accepts spellings such as "nan", "1_000" and full-width digits.
    if len(text) > 400 or not set(text) <= set("0123456789.eE+-"):
        if text[:2].lower() == "0x" and len(text) < 20:
            try:
                return float(int(text, 16))
            except ValueError:
                return math.nan
        return math.nan
    try:
        return float(text)
    except ValueError:
        return math.nan


def to_number(value: Any) -> float:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, float):
        return value
    if value is None:
        return 0.0
    if isinstance(value, str):
        return text_number(value)
    if isinstance(value, list):
        return text_number(to_string(value))
    if hasattr(value, "timestamp"):
        return float(value.timestamp)
    return math.nan


def to_integer(value: Any, default: int = 0) -> int:
    """An index or count argument; infinities clamp to a size nothing reaches."""
    if value is UNDEFINED:
        return default
    number = to_number(value)
    if number != number:
        return 0
    return int(max(-(2.0**53), min(2.0**53, number)))


def to_int32(value: Any) -> int:
    number = to_number(value)
    if not math.isfinite(number):
        return 0
    return (int(number) + 2**31) % 2**32 - 2**31


def to_key(value: Any) -> str:
    return value if isinstance(value, str) else to_string(value)


def strict_equal(left: Any, right: Any) -> bool:
    if isinstance(left, (float, str, bool)):
        return type(left) is type(right) and left == right
    return left is right


def loose_equal(left: Any, right: Any) -> bool:
    if left is None or left is UNDEFINED:
        return right is None or right is UNDEFINED
    if right is None or right is UNDEFINED:
        return False
    if type(left) is type(right) or (is_object(left) and is_object(right)):
        return strict_equal(left, right)
    if is_object(left):
        return loose_equal(to_string(left), right)
    if is_object(right):
        return loose_equal(left, to_string(right))
    return to_number(left) == to_number(right)


def compare(operator: str, left: Any, right: Any) -> bool:
    if isinstance(left, float) and isinstance(right, float):
        pass
    elif isinstance(left, str) and isinstance(right, str):
        if operator == "<":
            return left < right
        if operator == ">":
            return left > right
        return left <= right if operator == "<=" else left >= right
    else:
        left, right = to_number(left), to_number(right)
    if operator == "<":
        return bool(left < right)
    if operator == ">":
        return bool(left > right)
    return bool(left <= right if operator == "<=" else left >= right)


def add(left: Any, right: Any) -> Any:
    if isinstance(left, float) and isinstance(right, float):
        return left + right
    if isinstance(left, str) or isinstance(right, str) or is_object(left) or is_object(right):
        return checked(to_string(left) + to_string(right))
    return to_number(left) + to_number(right)


def arithmetic(operator: str, left: Any, right: Any) -> float:
    a, b = to_number(left), to_number(right)
    if operator == "-":
        return a - b
    if operator == "*":
        return a * b
    if operator == "/":
        if b == 0:
            if a == 0 or a != a:
                return math.nan
            return math.copysign(math.inf, a) * math.copysign(1.0, b)
        return a / b
    if operator == "%":
        if b == 0 or math.isinf(a) or a != a or b != b:
            return math.nan
        return math.fmod(a, b)
    if operator == "**":
        return power(a, b)
    left_bits, right_bits = to_int32(a), to_int32(b)
    shift = right_bits & 31
    if operator == "&":
        return float(left_bits & right_bits)
    if operator == "|":
        return float(left_bits | right_bits)
    if operator == "^":
        return float(left_bits ^ right_bits)
    if operator == "<<":
        return float(to_int32(float(left_bits << shift)))
    if operator == ">>":
        return float(left_bits >> shift)
    return float((left_bits % 2**32) >> shift)


def power(base: float, exponent: float) -> float:
    if exponent != exponent or (abs(base) == 1 and math.isinf(exponent)):
        return math.nan
    try:
        return math.pow(base, exponent)
    except OverflowError:
        return -math.inf if base < 0 and exponent % 2 == 1 else math.inf
    except ValueError:
        return math.inf if base == 0 else math.nan


def fixed(value: float, digits: int) -> str:
    """The value rounded half away from zero on its exact binary amount, as toFixed does."""
    if not math.isfinite(value) or abs(value) >= 1e21:
        return number_text(value)
    text = format(Decimal(value).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP, context=_EXACT), "f")
    if text.startswith("-") and value == 0:
        text = text[1:]
    return text


def array_index(key: Any) -> int | None:
    if isinstance(key, float):
        return int(key) if key >= 0 and key.is_integer() else None
    if isinstance(key, str) and key.isascii() and key.isdigit() and (key == "0" or key[0] != "0") and len(key) < 10:
        return int(key)
    return None


def own_keys(value: dict[str, Any]) -> list[str]:
    """Property names in JavaScript order: whole numbers ascending, then the others as written."""
    whole = [key for key in value if array_index(key) is not None]
    if not whole:
        return list(value)
    return sorted(whole, key=int) + [key for key in value if array_index(key) is None]
