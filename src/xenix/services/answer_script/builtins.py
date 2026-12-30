"""The standard objects and methods answer scripts use, on this package's own values."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from functools import cmp_to_key
from typing import Any, Protocol

from .values import (
    MAX_ARRAY, MAX_STRING, UNDEFINED, Function, LimitReached, MapValue, Namespace, checked, fixed, identity, own_keys,
    power, range_error, strict_equal, to_integer, to_key, to_number, to_string, truthy, type_error,
)


class Runtime(Protocol):
    def tick(self, cost: int = 1) -> None: ...

    def call(self, function: Any, arguments: list[Any]) -> Any: ...


Method = Callable[[Runtime, Any, list[Any]], Any]


def argument(arguments: list[Any], index: int) -> Any:
    return arguments[index] if index < len(arguments) else UNDEFINED


def sized(runtime: Runtime, length: int) -> int:
    if length > MAX_ARRAY:
        raise LimitReached
    runtime.tick(length)
    return length


def iterate(runtime: Runtime, value: Any) -> list[Any]:
    if isinstance(value, list):
        items = list(value)
    elif isinstance(value, str):
        items = list(value)
    elif isinstance(value, MapValue):
        items = [key if value.is_set else [key, item] for key, item in value.entries.values()]
    else:
        raise type_error("value is not iterable")
    sized(runtime, len(items))
    return items


# Number formatting


def _option(options: Any, name: str) -> Any:
    return options.get(name, UNDEFINED) if isinstance(options, dict) else UNDEFINED


def locale_number(value: float, options: Any = UNDEFINED) -> str:
    if value != value:
        return "NaN"
    style = _option(options, "style")
    currency = _option(options, "currency")
    default = (2, 2) if style == "currency" else (0, 0) if style == "percent" else (0, 3)
    least = to_integer(_option(options, "minimumFractionDigits"), -1)
    most = to_integer(_option(options, "maximumFractionDigits"), -1)
    if least < 0:
        least = min(default[0], most) if most >= 0 else default[0]
    if most < 0:
        most = max(default[1], least)
    if not 0 <= least <= most <= 20:
        raise range_error("invalid fraction digits")
    if style == "percent":
        value *= 100
    if math.isinf(value):
        text = "∞"
    else:
        whole, _, fraction = fixed(abs(value), most).partition(".")
        while len(fraction) > least and fraction.endswith("0"):
            fraction = fraction[:-1]
        if _option(options, "useGrouping") is not False and whole.isdigit():
            whole = f"{int(whole):,}"
        text = f"{whole}.{fraction}" if fraction else whole
    if style == "percent":
        text += "%"
    elif style == "currency":
        symbols = {"CNY": "¥", "USD": "US$", "EUR": "€", "GBP": "£", "JPY": "JP¥", "HKD": "HK$"}
        text = symbols.get(to_string(currency), to_string(currency) + " ") + text
    return ("-" if value < 0 else "") + text


# Strings


def _slice_bounds(arguments: list[Any], length: int) -> tuple[int, int]:
    start, end = to_integer(argument(arguments, 0)), to_integer(argument(arguments, 1), length)
    return (
        max(0, length + start) if start < 0 else min(start, length),
        max(0, length + end) if end < 0 else min(end, length),
    )


def _substring(runtime: Runtime, text: str, arguments: list[Any]) -> str:
    start = max(0, min(to_integer(argument(arguments, 0)), len(text)))
    end = max(0, min(to_integer(argument(arguments, 1), len(text)), len(text)))
    return text[min(start, end) : max(start, end)]


def _substr(runtime: Runtime, text: str, arguments: list[Any]) -> str:
    start = to_integer(argument(arguments, 0))
    start = max(0, len(text) + start) if start < 0 else start
    return text[start : start + max(0, to_integer(argument(arguments, 1), len(text)))]


def _pad(runtime: Runtime, text: str, arguments: list[Any], *, start: bool) -> str:
    width = to_integer(argument(arguments, 0))
    filler = argument(arguments, 1)
    filler = " " if filler is UNDEFINED else to_string(filler)
    missing = width - len(text)
    if missing <= 0 or not filler:
        return text
    if width > MAX_STRING:
        raise LimitReached
    padding = (filler * (missing // len(filler) + 1))[:missing]
    return padding + text if start else text + padding


def _repeat(runtime: Runtime, text: str, arguments: list[Any]) -> str:
    count = to_integer(argument(arguments, 0))
    if count < 0:
        raise range_error("invalid count")
    if count * len(text) > MAX_STRING:
        raise LimitReached
    return text * count


def _split(runtime: Runtime, text: str, arguments: list[Any]) -> list[Any]:
    separator = argument(arguments, 0)
    if separator is UNDEFINED:
        return [text]
    parts = text.split(to_string(separator)) if separator != "" else list(text)
    sized(runtime, len(parts))
    limit = argument(arguments, 1)
    return parts if limit is UNDEFINED else parts[: max(0, to_integer(limit))]


def _replace(runtime: Runtime, text: str, arguments: list[Any], *, every: bool) -> str:
    old = to_string(argument(arguments, 0))
    new = argument(arguments, 1)
    count = text.count(old) if every else 1
    runtime.tick(count)
    if old not in text:
        return text
    replacement = to_string(runtime.call(new, [old]) if isinstance(new, Function) else new).replace("$&", old)
    if len(text) + count * len(replacement) > MAX_STRING:
        raise LimitReached
    return text.replace(old, replacement, count)


def _code(text: str, arguments: list[Any]) -> float:
    index = to_integer(argument(arguments, 0))
    return float(ord(text[index])) if 0 <= index < len(text) else math.nan


def _char(text: str, arguments: list[Any]) -> str:
    index = to_integer(argument(arguments, 0))
    return text[index] if 0 <= index < len(text) else ""


def _from(position: Any) -> int:
    return max(0, to_integer(position))


def _locale_compare(left: str, right: str) -> float:
    a, b = (left.casefold(), left), (right.casefold(), right)
    return float((a > b) - (a < b))


STRING_METHODS: dict[str, Method] = {
    "at": lambda rt, s, a: _at(s, a),
    "charAt": lambda rt, s, a: _char(s, a),
    "charCodeAt": lambda rt, s, a: _code(s, a),
    "codePointAt": lambda rt, s, a: _code(s, a),
    "concat": lambda rt, s, a: checked(s + "".join(map(to_string, a))),
    "endsWith": lambda rt, s, a: s.endswith(to_string(argument(a, 0))),
    "includes": lambda rt, s, a: s.find(to_string(argument(a, 0)), _from(argument(a, 1))) >= 0,
    "indexOf": lambda rt, s, a: float(s.find(to_string(argument(a, 0)), _from(argument(a, 1)))),
    "lastIndexOf": lambda rt, s, a: float(s.rfind(to_string(argument(a, 0)))),
    "localeCompare": lambda rt, s, a: _locale_compare(s, to_string(argument(a, 0))),
    "padEnd": lambda rt, s, a: _pad(rt, s, a, start=False),
    "padStart": lambda rt, s, a: _pad(rt, s, a, start=True),
    "repeat": _repeat,
    "replace": lambda rt, s, a: _replace(rt, s, a, every=False),
    "replaceAll": lambda rt, s, a: _replace(rt, s, a, every=True),
    "slice": lambda rt, s, a: s[slice(*_slice_bounds(a, len(s)))],
    "split": _split,
    "startsWith": lambda rt, s, a: s.startswith(to_string(argument(a, 0)), _from(argument(a, 1))),
    "substr": _substr,
    "substring": _substring,
    "toLocaleLowerCase": lambda rt, s, a: s.lower(),
    "toLocaleUpperCase": lambda rt, s, a: s.upper(),
    "toLowerCase": lambda rt, s, a: s.lower(),
    "toString": lambda rt, s, a: s,
    "toUpperCase": lambda rt, s, a: s.upper(),
    "trim": lambda rt, s, a: s.strip(),
    "trimEnd": lambda rt, s, a: s.rstrip(),
    "trimStart": lambda rt, s, a: s.lstrip(),
    "valueOf": lambda rt, s, a: s,
}


# Numbers


def _digits(value: Any, least: int, most: int) -> int:
    digits = to_integer(value)
    if not least <= digits <= most:
        raise range_error("digits argument is out of range")
    return digits


def _precision(value: float, arguments: list[Any]) -> str:
    if argument(arguments, 0) is UNDEFINED or not math.isfinite(value):
        return to_string(value)
    digits = _digits(argument(arguments, 0), 1, 100)
    if value == 0:
        return fixed(0.0, min(digits - 1, 20))
    exponent = int(f"{value:.{digits - 1}e}".partition("e")[2])
    if exponent < -6 or exponent >= digits:
        mantissa = f"{value:.{digits - 1}e}".partition("e")[0]
        return f"{mantissa}e{'+' if exponent >= 0 else '-'}{abs(exponent)}"
    return fixed(value, digits - 1 - exponent)


def _radix(value: float, arguments: list[Any]) -> str:
    base = to_integer(argument(arguments, 0), 10)
    if base == 10 or not value.is_integer():
        return to_string(value)
    if not 2 <= base <= 36:
        raise range_error("invalid radix")
    number, text = abs(int(value)), ""
    while number:
        number, digit = divmod(number, base)
        text = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + text
    return ("-" if value < 0 else "") + (text or "0")


NUMBER_METHODS: dict[str, Method] = {
    "toFixed": lambda rt, n, a: fixed(n, _digits(argument(a, 0), 0, 100)),
    "toLocaleString": lambda rt, n, a: locale_number(n, argument(a, 1)),
    "toPrecision": lambda rt, n, a: _precision(n, a),
    "toString": lambda rt, n, a: _radix(n, a),
    "valueOf": lambda rt, n, a: n,
}


# Arrays


def _at(value: Any, arguments: list[Any]) -> Any:
    index = to_integer(argument(arguments, 0))
    return value[index] if -len(value) <= index < len(value) else UNDEFINED


def _walk(runtime: Runtime, items: list[Any], arguments: list[Any]) -> Any:
    """Each item with the callback's result for it, computed as the caller asks for it."""
    callback = argument(arguments, 0)
    for index, item in enumerate(list(items)):
        yield index, item, runtime.call(callback, [item, float(index), items])


def _find(runtime: Runtime, items: list[Any], arguments: list[Any], *, last: bool = False) -> tuple[int, Any]:
    callback = argument(arguments, 0)
    order = range(len(items) - 1, -1, -1) if last else range(len(items))
    for index in order:
        if index < len(items) and truthy(runtime.call(callback, [items[index], float(index), items])):
            return index, items[index]
    return -1, UNDEFINED


def _reduce(runtime: Runtime, items: list[Any], arguments: list[Any], *, right: bool) -> Any:
    callback = argument(arguments, 0)
    pairs = list(enumerate(items))
    if right:
        pairs.reverse()
    if len(arguments) > 1:
        total = arguments[1]
    elif pairs:
        total = pairs.pop(0)[1]
    else:
        raise type_error("reduce of an empty array with no initial value")
    for index, item in pairs:
        total = runtime.call(callback, [total, item, float(index), items])
    return total


def _sorted(runtime: Runtime, items: list[Any], arguments: list[Any]) -> list[Any]:
    sized(runtime, len(items))
    callback = argument(arguments, 0)
    known = [item for item in items if item is not UNDEFINED]
    if callback is UNDEFINED:
        known.sort(key=to_string)
    else:
        def order(left: Any, right: Any) -> int:
            result = to_number(runtime.call(callback, [left, right]))
            return (result > 0) - (result < 0)

        known.sort(key=cmp_to_key(order))
    return known + [UNDEFINED] * (len(items) - len(known))


def _in_place(items: list[Any], result: list[Any]) -> list[Any]:
    items[:] = result
    return items


def _flat(runtime: Runtime, items: list[Any], depth: float) -> list[Any]:
    result: list[Any] = []

    def visit(values: list[Any], left: float, nesting: int) -> None:
        if nesting > 100:
            raise LimitReached
        for item in values:
            if isinstance(item, list) and left >= 1:
                runtime.tick()
                visit(item, left - 1, nesting + 1)
            else:
                result.append(item)
                sized(runtime, 1 if len(result) <= MAX_ARRAY else len(result))

    visit(items, depth, 0)
    return result


def _push(runtime: Runtime, items: list[Any], arguments: list[Any], *, front: bool = False) -> float:
    if len(items) + len(arguments) > MAX_ARRAY:
        raise LimitReached
    if front:
        runtime.tick(len(items))
        items[:0] = arguments
    else:
        items.extend(arguments)
    return float(len(items))


def _splice(runtime: Runtime, items: list[Any], arguments: list[Any]) -> list[Any]:
    sized(runtime, len(items) + len(arguments))
    start = to_integer(argument(arguments, 0))
    start = max(0, len(items) + start) if start < 0 else min(start, len(items))
    count = len(items) - start if len(arguments) == 1 else max(0, to_integer(argument(arguments, 1)))
    if not arguments:
        count = 0
    removed = items[start : start + count]
    items[start : start + count] = arguments[2:]
    return removed


def _concat(runtime: Runtime, items: list[Any], arguments: list[Any]) -> list[Any]:
    result = list(items)
    for value in arguments:
        if isinstance(value, list):
            result.extend(value)
        else:
            result.append(value)
        sized(runtime, len(result))
    return result


def _join(runtime: Runtime, items: list[Any], arguments: list[Any]) -> str:
    sized(runtime, len(items))
    separator = argument(arguments, 0)
    separator = "," if separator is UNDEFINED else to_string(separator)
    parts = ["" if item is None or item is UNDEFINED else to_string(item) for item in items]
    if sum(map(len, parts)) + len(separator) * len(parts) > MAX_STRING:
        raise LimitReached
    return separator.join(parts)


def _index_of(runtime: Runtime, items: list[Any], arguments: list[Any], *, last: bool = False) -> float:
    runtime.tick(len(items))
    wanted = argument(arguments, 0)
    order = range(len(items) - 1, -1, -1) if last else range(len(items))
    return float(next((index for index in order if strict_equal(items[index], wanted)), -1))


def _includes(runtime: Runtime, items: list[Any], arguments: list[Any]) -> bool:
    runtime.tick(len(items))
    wanted = identity(argument(arguments, 0))
    return any(identity(item) == wanted for item in items)


def _fill(runtime: Runtime, items: list[Any], arguments: list[Any]) -> list[Any]:
    sized(runtime, len(items))
    start, end = _slice_bounds(arguments[1:], len(items))
    for index in range(start, end):
        items[index] = argument(arguments, 0)
    return items


def _for_each(runtime: Runtime, items: list[Any], arguments: list[Any]) -> Any:
    for _ in _walk(runtime, items, arguments):
        pass
    return UNDEFINED


def _map(runtime: Runtime, items: list[Any], arguments: list[Any]) -> list[Any]:
    return [result for _, _, result in _walk(runtime, items, arguments)]


def _with(runtime: Runtime, items: list[Any], arguments: list[Any]) -> list[Any]:
    sized(runtime, len(items))
    index = to_integer(argument(arguments, 0))
    if not -len(items) <= index < len(items):
        raise range_error("invalid index")
    result = list(items)
    result[index] = argument(arguments, 1)
    return result


ARRAY_METHODS: dict[str, Method] = {
    "at": lambda rt, v, a: _at(v, a),
    "concat": _concat,
    "entries": lambda rt, v, a: [[float(i), item] for i, item in enumerate(v[: sized(rt, len(v))])],
    "every": lambda rt, v, a: all(truthy(result) for _, _, result in _walk(rt, v, a)),
    "fill": _fill,
    "filter": lambda rt, v, a: [item for _, item, result in _walk(rt, v, a) if truthy(result)],
    "find": lambda rt, v, a: _find(rt, v, a)[1],
    "findIndex": lambda rt, v, a: float(_find(rt, v, a)[0]),
    "findLast": lambda rt, v, a: _find(rt, v, a, last=True)[1],
    "findLastIndex": lambda rt, v, a: float(_find(rt, v, a, last=True)[0]),
    "flat": lambda rt, v, a: _flat(rt, v, 1 if argument(a, 0) is UNDEFINED else to_number(a[0])),
    "flatMap": lambda rt, v, a: _flat(rt, _map(rt, v, a), 1),
    "forEach": _for_each,
    "includes": _includes,
    "indexOf": _index_of,
    "join": _join,
    "keys": lambda rt, v, a: [float(i) for i in range(sized(rt, len(v)))],
    "lastIndexOf": lambda rt, v, a: _index_of(rt, v, a, last=True),
    "map": _map,
    "pop": lambda rt, v, a: v.pop() if v else UNDEFINED,
    "push": _push,
    "reduce": lambda rt, v, a: _reduce(rt, v, a, right=False),
    "reduceRight": lambda rt, v, a: _reduce(rt, v, a, right=True),
    "reverse": lambda rt, v, a: _in_place(v, v[: sized(rt, len(v))][::-1]),
    "shift": lambda rt, v, a: v.pop(0) if v else UNDEFINED,
    "slice": lambda rt, v, a: v[slice(*_slice_bounds(a, sized(rt, len(v))))],
    "some": lambda rt, v, a: any(truthy(result) for _, _, result in _walk(rt, v, a)),
    "sort": lambda rt, v, a: _in_place(v, _sorted(rt, v, a)),
    "splice": _splice,
    "toReversed": lambda rt, v, a: v[: sized(rt, len(v))][::-1],
    "toSorted": _sorted,
    "toString": lambda rt, v, a: to_string(v),
    "unshift": lambda rt, v, a: _push(rt, v, a, front=True),
    "values": lambda rt, v, a: v[: sized(rt, len(v))],
    "with": _with,
}


# Map and Set


def new_map(runtime: Runtime, arguments: list[Any], *, is_set: bool) -> MapValue:
    result = MapValue(is_set=is_set)
    source = argument(arguments, 0)
    if source is None or source is UNDEFINED:
        return result
    for item in iterate(runtime, source):
        if is_set:
            result.entries[identity(item)] = (item, item)
        elif isinstance(item, list):
            key = argument(item, 0)
            result.entries[identity(key)] = (key, argument(item, 1))
        else:
            raise type_error("map entry is not a pair")
    return result


def _put(target: MapValue, key: Any, value: Any) -> MapValue:
    if len(target.entries) >= MAX_ARRAY:
        raise LimitReached
    entry = target.entries.get(identity(key))
    target.entries[identity(key)] = (entry[0] if entry else key, value)
    return target


def _clear(target: MapValue) -> Any:
    target.entries.clear()
    return UNDEFINED


def _each_entry(runtime: Runtime, target: MapValue, arguments: list[Any]) -> Any:
    for key, value in list(target.entries.values()):
        runtime.call(argument(arguments, 0), [value, key, target])
    return UNDEFINED


def _entries(runtime: Runtime, target: MapValue, pick: Callable[[Any, Any], Any]) -> list[Any]:
    sized(runtime, len(target.entries))
    return [pick(key, value) for key, value in target.entries.values()]


MAP_METHODS: dict[str, Method] = {
    "add": lambda rt, m, a: _put(m, argument(a, 0), argument(a, 0)),
    "clear": lambda rt, m, a: _clear(m),
    "delete": lambda rt, m, a: m.entries.pop(identity(argument(a, 0)), None) is not None,
    "entries": lambda rt, m, a: _entries(rt, m, lambda key, value: [key, value]),
    "forEach": _each_entry,
    "get": lambda rt, m, a: m.entries.get(identity(argument(a, 0)), (None, UNDEFINED))[1],
    "has": lambda rt, m, a: identity(argument(a, 0)) in m.entries,
    "keys": lambda rt, m, a: _entries(rt, m, lambda key, value: key),
    "set": lambda rt, m, a: _put(m, argument(a, 0), argument(a, 1)),
    "values": lambda rt, m, a: _entries(rt, m, lambda key, value: value),
}


# Global objects


def _object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, (list, str)):
        return {str(index): item for index, item in enumerate(value)}
    if value is None or value is UNDEFINED:
        raise type_error("cannot read the properties of an empty value")
    return {}


def _keys(runtime: Runtime, value: Any) -> tuple[dict[str, Any], list[str]]:
    source = _object(value)
    sized(runtime, len(source))
    return source, own_keys(source)


def _assign(runtime: Runtime, arguments: list[Any]) -> Any:
    target = argument(arguments, 0)
    if not isinstance(target, dict) or isinstance(target, Namespace):
        raise type_error("cannot assign to this value")
    for source in arguments[1:]:
        if source is not None and source is not UNDEFINED:
            values, names = _keys(runtime, source)
            for name in names:
                target[name] = values[name]
    return target


def _from_entries(runtime: Runtime, value: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for item in iterate(runtime, value):
        if not isinstance(item, list):
            raise type_error("entry is not a pair")
        result[to_key(argument(item, 0))] = argument(item, 1)
    return result


def _group_by(runtime: Runtime, arguments: list[Any]) -> dict[str, Any]:
    groups: dict[str, Any] = {}
    for index, item in enumerate(iterate(runtime, argument(arguments, 0))):
        groups.setdefault(to_key(runtime.call(argument(arguments, 1), [item, float(index)])), []).append(item)
    return groups


def _array_from(runtime: Runtime, arguments: list[Any]) -> list[Any]:
    source = argument(arguments, 0)
    if isinstance(source, dict):
        length = sized(runtime, max(0, to_integer(source.get("length", 0.0))))
        items = [source.get(str(index), UNDEFINED) for index in range(length)] if len(source) > 1 else [UNDEFINED] * length
    else:
        items = iterate(runtime, source)
    callback = argument(arguments, 1)
    if callback is UNDEFINED:
        return items
    return [runtime.call(callback, [item, float(index)]) for index, item in enumerate(items)]


def new_array(runtime: Runtime, arguments: list[Any]) -> list[Any]:
    if len(arguments) == 1 and isinstance(arguments[0], float):
        length = array_length(arguments[0])
        return [UNDEFINED] * sized(runtime, length)
    return list(arguments)


def array_length(value: Any) -> int:
    number = to_number(value)
    if number < 0 or not number.is_integer():
        raise range_error("invalid array length")
    return int(number) if number <= MAX_ARRAY else MAX_ARRAY + 1


def _numeric(function: Callable[[float], float]) -> Callable[[Runtime, list[Any]], float]:
    def apply(runtime: Runtime, arguments: list[Any]) -> float:
        value = to_number(argument(arguments, 0))
        try:
            return float(function(value))
        except (ValueError, ZeroDivisionError):
            return math.nan
        except OverflowError:
            return math.inf

    return apply


def _whole(function: Callable[[float], float]) -> Callable[[Runtime, list[Any]], float]:
    return _numeric(lambda value: function(value) if math.isfinite(value) else value)


def _logarithm(function: Callable[[float], float]) -> Callable[[Runtime, list[Any]], float]:
    return _numeric(lambda value: -math.inf if value == 0 else function(value))


def _extreme(arguments: list[Any], choose: Callable[[list[float]], float], empty: float) -> float:
    numbers = [to_number(value) for value in arguments]
    if any(number != number for number in numbers):
        return math.nan
    return choose(numbers) if numbers else empty


def _parse_float(value: Any) -> float:
    text = to_string(value).strip()[:400]
    length = 0
    seen_digit = seen_point = seen_exponent = False
    for index, char in enumerate(text):
        if char in "0123456789":
            seen_digit = True
            length = index + 1
        elif char in "+-" and (index == 0 or text[index - 1] in "eE"):
            continue
        elif char == "." and not seen_point and not seen_exponent:
            seen_point = True
        elif char in "eE" and seen_digit and not seen_exponent:
            seen_exponent = True
        else:
            break
    return to_number(text[:length]) if seen_digit else math.nan


def _parse_int(arguments: list[Any]) -> float:
    text = to_string(argument(arguments, 0)).strip()[:400].lower()
    base = to_integer(argument(arguments, 1)) or 10
    sign = -1.0 if text.startswith("-") else 1.0
    text = text.lstrip("+-") if text[:1] in {"+", "-"} else text
    digits = ""
    for char in text:
        if not (char.isascii() and char.isalnum() and int(char, 36) < base):
            break
        digits += char
    return sign * float(int(digits, base)) if digits and 2 <= base <= 36 else math.nan


def _json_value(runtime: Runtime, value: Any, depth: int = 0) -> Any:
    runtime.tick()
    if depth > 32:
        raise type_error("value is nested too deeply")
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() and abs(value) < 1e21 else value
    if isinstance(value, list):
        items = (_json_value(runtime, item, depth + 1) for item in value)
        return [None if item is UNDEFINED else item for item in items]
    if isinstance(value, dict):
        fields = {name: _json_value(runtime, value[name], depth + 1) for name in own_keys(value)}
        return {name: item for name, item in fields.items() if item is not UNDEFINED}
    if value is None or isinstance(value, (str, bool)):
        return value
    return UNDEFINED if isinstance(value, Function) or value is UNDEFINED else {}


def to_json(runtime: Runtime, value: Any, indent: int | None = None) -> str:
    text = json.dumps(
        _json_value(runtime, value), ensure_ascii=False, indent=indent, separators=None if indent else (",", ":"),
    )
    return checked(text)


def from_json(value: Any) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, list):
        return [from_json(item) for item in value]
    return {name: from_json(item) for name, item in value.items()}


def _json_parse(value: Any) -> Any:
    try:
        return from_json(json.loads(to_string(value)))
    except (ValueError, RecursionError):
        raise type_error("invalid JSON") from None


def _stringify(runtime: Runtime, arguments: list[Any]) -> Any:
    if argument(arguments, 0) is UNDEFINED or isinstance(argument(arguments, 0), Function):
        return UNDEFINED
    spaces = argument(arguments, 2)
    return to_json(runtime, arguments[0], min(10, max(0, to_integer(spaces))) or None)


def number_format(runtime: Runtime, arguments: list[Any]) -> dict[str, Any]:
    options = argument(arguments, 1)
    return {"format": Function(lambda _this, values: locale_number(to_number(argument(values, 0)), options), "format")}


def standard_globals(runtime: Runtime) -> dict[str, Any]:
    """Fresh built-ins for one answer; every callback into script code goes through its runtime."""

    def native(name: str, call: Callable[[Runtime, list[Any]], Any]) -> Function:
        def run(_this: Any, arguments: list[Any]) -> Any:
            runtime.tick(1 + len(arguments))
            return call(runtime, arguments)

        return Function(run, name)

    def members(**calls: Callable[[Runtime, list[Any]], Any]) -> dict[str, Any]:
        return {name: native(name, call) for name, call in calls.items()}

    def is_finite(value: Any) -> bool:
        return isinstance(value, float) and math.isfinite(value)

    math_object = Namespace({
        "PI": math.pi, "E": math.e, "LN2": math.log(2), "LN10": math.log(10), "SQRT2": math.sqrt(2),
        **members(
            abs=_numeric(abs), ceil=_whole(math.ceil), floor=_whole(math.floor), trunc=_whole(math.trunc),
            round=_whole(lambda value: math.floor(value) + (value - math.floor(value) >= 0.5)),
            sqrt=_numeric(math.sqrt), cbrt=_numeric(math.cbrt), exp=_numeric(math.exp),
            log=_logarithm(math.log), log10=_logarithm(math.log10), log2=_logarithm(math.log2),
            log1p=_numeric(math.log1p), sin=_numeric(math.sin), cos=_numeric(math.cos), tan=_numeric(math.tan),
            atan=_numeric(math.atan),
            sign=_numeric(lambda value: math.copysign(1.0, value) if value else value),
            pow=lambda rt, a: power(to_number(argument(a, 0)), to_number(argument(a, 1))),
            hypot=lambda rt, a: math.hypot(*map(to_number, a)),
            atan2=lambda rt, a: math.atan2(to_number(argument(a, 0)), to_number(argument(a, 1))),
            max=lambda rt, a: _extreme(a, max, -math.inf), min=lambda rt, a: _extreme(a, min, math.inf),
        ),
    })  # fmt: skip
    number_object = Namespace(
        {
            "EPSILON": 2.0**-52, "MAX_SAFE_INTEGER": 2.0**53 - 1, "MIN_SAFE_INTEGER": 1 - 2.0**53,
            "NaN": math.nan, "POSITIVE_INFINITY": math.inf, "NEGATIVE_INFINITY": -math.inf,
            **members(
                isFinite=lambda rt, a: is_finite(argument(a, 0)),
                isInteger=lambda rt, a: is_finite(argument(a, 0)) and a[0].is_integer(),
                isNaN=lambda rt, a: isinstance(argument(a, 0), float) and a[0] != a[0],
                parseFloat=lambda rt, a: _parse_float(argument(a, 0)), parseInt=lambda rt, a: _parse_int(a),
            ),
        },
        native("Number", lambda rt, a: to_number(a[0]) if a else 0.0),
    )  # fmt: skip
    object_object = Namespace(members(
        assign=_assign,
        entries=lambda rt, a: (lambda pair: [[name, pair[0][name]] for name in pair[1]])(_keys(rt, argument(a, 0))),
        freeze=lambda rt, a: argument(a, 0),
        fromEntries=lambda rt, a: _from_entries(rt, argument(a, 0)),
        groupBy=_group_by,
        keys=lambda rt, a: list(_keys(rt, argument(a, 0))[1]),
        values=lambda rt, a: (lambda pair: [pair[0][name] for name in pair[1]])(_keys(rt, argument(a, 0))),
    ))  # fmt: skip
    array_object = Namespace(
        members(isArray=lambda rt, a: isinstance(argument(a, 0), list), of=lambda rt, a: list(a), **{"from": _array_from}),
        native("Array", new_array),
        lambda a: new_array(runtime, a),
    )

    def error(name: str) -> Namespace:
        def build(arguments: list[Any]) -> dict[str, Any]:
            message = argument(arguments, 0)
            return {"name": name, "message": "" if message is UNDEFINED else to_string(message)}

        return Namespace({}, native(name, lambda rt, a: build(a)), build)

    return {
        "undefined": UNDEFINED, "NaN": math.nan, "Infinity": math.inf,
        "Math": math_object, "Number": number_object, "Object": object_object, "Array": array_object,
        "String": Namespace(
            members(fromCharCode=lambda rt, a: "".join(chr(to_integer(code) % 0xD800) for code in a)),
            native("String", lambda rt, a: to_string(a[0]) if a else ""),
        ),
        "Boolean": native("Boolean", lambda rt, a: truthy(argument(a, 0))),
        "JSON": Namespace(members(parse=lambda rt, a: _json_parse(argument(a, 0)), stringify=_stringify)),
        "Intl": Namespace({
            "NumberFormat": Namespace(
                {}, native("NumberFormat", number_format), lambda a: number_format(runtime, a),
            ),
        }),
        "Map": Namespace({}, None, lambda a: new_map(runtime, a, is_set=False)),
        "Set": Namespace({}, None, lambda a: new_map(runtime, a, is_set=True)),
        "Error": error("Error"), "TypeError": error("TypeError"), "RangeError": error("RangeError"),
        "parseFloat": number_object["parseFloat"], "parseInt": number_object["parseInt"],
        "isNaN": native("isNaN", lambda rt, a: math.isnan(to_number(argument(a, 0)))),
        "isFinite": native("isFinite", lambda rt, a: math.isfinite(to_number(argument(a, 0)))),
        "console": Namespace(members(**dict.fromkeys(("log", "warn", "error", "info"), lambda rt, a: UNDEFINED))),
    }  # fmt: skip
