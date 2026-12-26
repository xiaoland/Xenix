"""Run the scripts and components of one interactive answer and produce its component tree.

A script is compiled into Python closures over this package's own values. It can compute and keep
state, and nothing else: no file, network, module or Python object is reachable from it. Each render
has a fixed computation allowance, so an answer that never finishes ends as a failure.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from .builtins import (
    ARRAY_METHODS, MAP_METHODS, NUMBER_METHODS, STRING_METHODS, array_length, from_json, iterate, sized, standard_globals,
    to_json,
)
from .syntax import Node, ScriptSyntaxError, parse_expression, parse_program
from .values import (
    MAX_ARRAY, UNDEFINED, Component, Function, LimitReached, MapValue, Namespace, Thrown, add, arithmetic, array_index,
    checked, compare, loose_equal, own_keys, strict_equal, to_int32, to_key, to_number, to_string, truthy, type_error,
    type_of,
)

ALLOWANCE = 1_000_000
MAX_TREE_BYTES = 32_768

COMPONENTS = {
    "Stack": "stack", "Row": "row", "Text": "text", "Button": "button", "Draft": "draft", "Reply": "reply",
    "Replies": "replies", "Slider": "slider", "Select": "select", "Table": "table", "Bar": "bar", "Progress": "bar",
    "Metric": "metric", "Delta": "delta", "Disclosure": "disclosure", "Choice": "choice", "Trend": "trend",
}  # fmt: skip
_PROPERTIES = {
    "draft": ("text", "prompt"),
    "reply": ("text", "label", "attach"),
    "metric": ("label", "value", "unit", "detail", "baseline", "baselineLabel"),
    "delta": ("label", "value", "unit"),
    "bar": ("label", "value", "max", "unit"),
    "trend": ("label", "points", "cursor", "step"),
    "slider": ("label", "value", "min", "max", "step", "unit"),
    "choice": ("label", "value", "options", "hints"),
    "select": ("label", "value", "options"),
}

Evaluate = Callable[["Scope"], Any]
Assign = Callable[["Scope", Any], None]


class ScriptFailure(Exception):
    """The answer cannot be shown: compile, runtime, limit or oversize."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Scope:
    __slots__ = ("constants", "function", "parent", "values")

    def __init__(self, parent: Scope | None, *, function: bool = False) -> None:
        self.values: dict[str, Any] = {}
        self.constants: set[str] = set()
        self.parent = parent
        self.function: Scope = self if function or parent is None else parent.function

    def owner(self, name: str) -> Scope | None:
        scope: Scope | None = self
        while scope is not None:
            if name in scope.values:
                return scope
            scope = scope.parent
        return None


class _Signal:
    __slots__ = ("value",)

    def __init__(self, value: Any = UNDEFINED) -> None:
        self.value = value


_BREAK = _Signal()
_CONTINUE = _Signal()
_SHORT = object()  # an optional chain stopped at an empty value


class AnswerProgram:
    """One answer: its source, the state its controls keep, and the actions of the latest render."""

    def __init__(self, *, source: str = "", parts: tuple[tuple[str, str], ...] = (), rows: str | None = None) -> None:
        self._left = 0
        self._states: list[Any] = []
        self._cursor = 0
        self._actions: list[Any] = []
        self._rows = rows
        self._document = bool(parts)
        self._scripts: list[Evaluate] = []
        self._parts: list[tuple[str, str | Evaluate | None]] = []
        try:
            if parts:
                for kind, body in parts:
                    if kind == "script":
                        try:
                            self._scripts.append(self._block(parse_program(body)[1]))
                        except (ScriptSyntaxError, RecursionError):
                            continue
                    elif kind == "jsx":
                        self._parts.append((kind, self._component(body)))
                    else:
                        self._parts.append((kind, body if kind == "markdown" else None))
            else:
                self._scripts.append(self._block(parse_program(source)[1]))
        except (ScriptSyntaxError, RecursionError):
            raise ScriptFailure("compile") from None

    def render(self) -> str:
        """The component tree as JSON."""
        self._left = ALLOWANCE
        return self._guarded(self._render)

    def activate(self, action: int, value: int | str | None) -> str:
        """Run a control's callback, then render."""
        self._left = ALLOWANCE
        argument = UNDEFINED if value is None else float(value) if isinstance(value, int) else value

        def run() -> str:
            if not 0 <= action < len(self._actions):
                raise ScriptFailure("invalid")
            self.call(self._actions[action], [argument])
            return self._render()

        return self._guarded(run)

    def checkpoint(self) -> tuple[list[Any], list[Any]]:
        return list(self._states), self._actions

    def restore(self, checkpoint: tuple[list[Any], list[Any]]) -> None:
        """Go back to the state and actions of the tree that is still on screen."""
        self._states, self._actions = checkpoint

    def _guarded(self, run: Callable[[], str]) -> str:
        try:
            tree = run()
        except (Thrown, RecursionError):
            raise ScriptFailure("runtime") from None
        except LimitReached:
            raise ScriptFailure("limit") from None
        if len(tree.encode()) > MAX_TREE_BYTES:
            raise ScriptFailure("oversize")
        return tree

    def _render(self) -> str:
        self._cursor = 0
        self._actions = []
        base = Scope(None)
        base.values = standard_globals(self)
        base.values.update({name: Component(kind) for name, kind in COMPONENTS.items()})
        base.values["useState"] = Function(lambda _this, arguments: self._use_state(arguments), "useState")
        base.values["rows"] = from_json(json.loads(self._rows)) if self._rows else []
        scope = Scope(base)
        if not self._document:
            for script in self._scripts:
                script(scope)
            return to_json(self, self.call(_lookup(scope, "Answer"), []))
        for script in self._scripts:
            try:
                script(scope)
            except (Thrown, RecursionError):
                continue  # what it declared so far stays; a component that needs the rest breaks on its own
        children = [self._part(kind, body, scope) for kind, body in self._parts]
        return '{"kind":"document","children":[' + ",".join(children) + "]}"

    def _component(self, body: str) -> Evaluate | None:
        try:
            return self._compile(parse_expression(f"<>{body}</>" if body.startswith("{") else body))
        except (ScriptSyntaxError, RecursionError):
            return None

    def _part(self, kind: str, body: str | Evaluate | None, scope: Scope) -> str:
        """One part of a document. A component that cannot be built only breaks itself."""
        if isinstance(body, str):
            return to_json(self, {"kind": kind, "text": body})
        if body is not None:
            states, actions = self._cursor, len(self._actions)
            try:
                node = body(scope)
                if isinstance(node, list):
                    shown: list[Any] = []
                    self._flatten(node, shown, 0)
                    node = {"kind": "stack", "children": [_as_node(item, "text") for item in shown]}
                return to_json(self, node)
            except (Thrown, RecursionError):
                self._cursor = states
                del self._actions[actions:]
        return '{"kind":"broken"}'

    # The runtime the built-ins see

    def tick(self, cost: int = 1) -> None:
        self._left -= cost
        if self._left < 0:
            raise LimitReached

    def call(self, function: Any, arguments: list[Any], this: Any = UNDEFINED) -> Any:
        if isinstance(function, Namespace):
            function = function.function
        if not isinstance(function, Function):
            raise type_error("value is not a function")
        return function.call(this, arguments)

    # Components

    def _use_state(self, arguments: list[Any]) -> list[Any]:
        key = self._cursor
        self._cursor += 1
        if key == len(self._states):
            initial = arguments[0] if arguments else UNDEFINED
            self._states.append(self.call(initial, []) if isinstance(initial, Function) else initial)
            if key >= 256:
                raise LimitReached

        def update(_this: Any, values: list[Any]) -> Any:
            value = values[0] if values else UNDEFINED
            self._states[key] = self.call(value, [self._states[key]]) if isinstance(value, Function) else value
            return UNDEFINED

        return [self._states[key], Function(update, "setState")]

    def element(self, component: Any, props: dict[str, Any], children: list[Any]) -> Any:
        parts: list[Any] = []
        self._flatten(children, parts, 0)
        if isinstance(component, Function):
            return self.call(component, [{**props, "children": parts}])
        if not isinstance(component, Component):
            raise type_error("unknown component")
        kind = component.kind
        if kind in {"stack", "row", "disclosure"}:
            group = {"kind": kind, "children": [_as_node(part, "text") for part in parts]}
            if kind == "disclosure":
                group.update(label=props.get("label", UNDEFINED), open=props.get("open", UNDEFINED))
            return group
        if kind == "replies":
            return {"kind": kind, "children": [_as_node(part, "reply") for part in parts]}
        if kind == "text":
            text = _label(parts) if parts else props.get("text", "")
            return {"kind": kind, "text": text, "heading": props.get("heading", UNDEFINED)}
        if kind == "table":
            return self._table(props)
        if kind == "button":
            return {
                "kind": kind, "label": _label(parts), "action": self._action(props.get("onClick")),
                "selected": props.get("selected", UNDEFINED),
            }  # fmt: skip
        node = {"kind": kind, **{name: props.get(name, UNDEFINED) for name in _PROPERTIES[kind]}}
        if kind in {"slider", "choice", "select"}:
            node["action"] = self._action(props.get("onChange"))
        return node

    def _flatten(self, values: list[Any], parts: list[Any], depth: int) -> None:
        if depth > 32:
            raise LimitReached
        self.tick(len(values))
        for value in values:
            if isinstance(value, list):
                self._flatten(value, parts, depth + 1)
            elif value is not None and value is not UNDEFINED and not isinstance(value, bool):
                parts.append(value)

    def _action(self, callback: Any) -> float:
        if not isinstance(callback, Function):
            raise type_error("the control has no callback")
        self._actions.append(callback)
        return float(len(self._actions) - 1)

    def _table(self, props: dict[str, Any]) -> dict[str, Any]:
        """Rows are objects keyed by column name, or arrays in column order; columns fix the order."""
        columns, rows = props.get("columns"), props.get("rows")
        if not isinstance(columns, list) or not isinstance(rows, list):
            raise type_error("a table needs columns and rows")
        self.tick(len(rows) * (len(columns) + 1))

        def cells(row: Any) -> list[Any]:
            values = row if isinstance(row, list) else [self.member(row, name) for name in columns]
            return [
                value if isinstance(value, float) else "" if value is None or value is UNDEFINED else to_string(value)
                for value in values
            ]

        def column(value: Any) -> Any:
            if isinstance(value, str):
                return float(columns.index(value)) if value in columns else -1.0
            return value

        totals, bar, select = props.get("totals"), props.get("barColumn", UNDEFINED), props.get("onSelect")
        return {
            "kind": "table", "columns": columns, "rows": [cells(row) for row in rows],
            "totals": [column(value) for value in totals] if isinstance(totals, list) else UNDEFINED,
            "barColumn": column(bar), "highlight": props.get("highlight", UNDEFINED),
            "action": UNDEFINED if select is None or select is UNDEFINED else self._action(select),
        }  # fmt: skip

    # Properties

    def member(self, value: Any, key: Any) -> Any:
        if isinstance(value, dict):
            name = key if isinstance(key, str) else to_key(key)
            if name in value:
                return value[name]
            if name == "hasOwnProperty":
                return Function(lambda _this, arguments: to_key(arguments[0]) in value if arguments else False)
            if name == "toString":
                return Function(lambda _this, _arguments: to_string(value))
            return UNDEFINED
        if isinstance(value, (list, str)):
            index = array_index(key)
            if index is not None:
                return value[index] if index < len(value) else UNDEFINED
            if key == "length":
                return float(len(value))
        elif value is None or value is UNDEFINED:
            raise type_error(f"cannot read {to_string(key)!r} of {to_string(value)}")
        elif isinstance(value, MapValue) and key == "size":
            return float(len(value.entries))
        method = _methods(value).get(key) if isinstance(key, str) else None
        if method is None:
            return UNDEFINED

        def bound(_this: Any, arguments: list[Any]) -> Any:
            self.tick(1 + len(arguments))
            return method(self, value, arguments)

        return Function(bound, str(key))

    def set_member(self, target: Any, key: Any, value: Any) -> None:
        self.tick()
        if isinstance(target, dict) and not isinstance(target, Namespace):
            if len(target) > MAX_ARRAY:
                raise LimitReached
            target[to_key(key)] = value
            return
        if isinstance(target, list):
            index = array_index(key)
            if index is not None:
                if index >= len(target):
                    target.extend([UNDEFINED] * sized(self, index + 1 - len(target)))
                    if len(target) > MAX_ARRAY:
                        raise LimitReached
                target[index] = value
                return
            if key == "length":
                length = array_length(value)
                if length < len(target):
                    del target[length:]
                else:
                    target.extend([UNDEFINED] * sized(self, length - len(target)))
                return
        raise type_error(f"cannot set {to_string(key)!r}")

    # Compilation: every node becomes a closure that takes the scope it runs in.

    def _compile(self, node: Node) -> Evaluate:
        compiler: Callable[..., Evaluate] = getattr(self, f"_compile_{node[0]}")
        return compiler(*node[1:])

    def _optional(self, node: Node | None) -> Evaluate | None:
        return None if node is None else self._compile(node)

    def _compile_number(self, value: float) -> Evaluate:
        return lambda scope: value

    def _compile_string(self, value: str) -> Evaluate:
        return lambda scope: value

    def _compile_constant(self, value: Any) -> Evaluate:
        return lambda scope: value

    def _compile_name(self, name: str) -> Evaluate:
        def run(scope: Scope) -> Any:
            current: Scope | None = scope
            while current is not None:
                values = current.values
                if name in values:
                    return values[name]
                current = current.parent
            return _lookup(scope, name)

        return run

    def _compile_regex(self, _pattern: str, _flags: str) -> Evaluate:
        raise ScriptSyntaxError("regular expressions are not supported")

    def _compile_template(self, parts: list[Node]) -> Evaluate:
        pieces = [self._compile(part) for part in parts]
        return lambda scope: checked("".join([to_string(piece(scope)) for piece in pieces]))

    def _compile_sequence(self, items: list[Node]) -> Evaluate:
        steps = [self._compile(item) for item in items]
        return lambda scope: [step(scope) for step in steps][-1]

    def _items(self, nodes: list[Node | None]) -> Callable[[Scope], list[Any]]:
        """The values of an argument list or array literal, with spreads expanded."""
        items = [
            (False, self._compile_constant(UNDEFINED)) if node is None
            else (True, self._compile(node[1])) if node[0] == "spread"
            else (False, self._compile(node))
            for node in nodes
        ]  # fmt: skip
        if not any(spread for spread, _ in items):
            plain = [value for _, value in items]
            return lambda scope: [value(scope) for value in plain]

        def run(scope: Scope) -> list[Any]:
            result: list[Any] = []
            for spread, value in items:
                if spread:
                    result.extend(iterate(self, value(scope)))
                    if len(result) > MAX_ARRAY:
                        raise LimitReached
                else:
                    result.append(value(scope))
            return result

        return run

    def _compile_array(self, nodes: list[Node | None]) -> Evaluate:
        return self._items(nodes)

    def _compile_object(self, nodes: list[Node]) -> Evaluate:
        items = [
            (None, self._compile(node[1])) if node[0] == "spread" else (self._compile(node[1]), self._compile(node[2]))
            for node in nodes
        ]

        def run(scope: Scope) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in items:
                if key is not None:
                    result[to_key(key(scope))] = value(scope)
                    continue
                source = value(scope)
                if isinstance(source, (list, str)):
                    source = {str(index): item for index, item in enumerate(iterate(self, source))}
                if isinstance(source, dict):
                    self.tick(len(source))
                    result.update(source)
            return result

        return run

    def _compile_element(self, name: str, attributes: list[Node], children: list[Node]) -> Evaluate:
        props = self._compile_object(attributes)
        content = self._items(list(children))
        if not name:
            return content
        first, *rest = name.split(".")
        component = self._compile_name(first)

        def run(scope: Scope) -> Any:
            self.tick()
            target = component(scope)
            for key in rest:
                target = self.member(target, key)
            return self.element(target, props(scope), content(scope))

        return run

    def _compile_member(self, target: Node, key: Node, optional: bool) -> Evaluate:
        value, name = self._compile(target), self._compile(key)

        def run(scope: Scope) -> Any:
            source = value(scope)
            if source is _SHORT or (optional and (source is None or source is UNDEFINED)):
                return _SHORT
            return self.member(source, name(scope))

        return run

    def _compile_chain(self, node: Node) -> Evaluate:
        value = self._compile(node)

        def run(scope: Scope) -> Any:
            result = value(scope)
            return UNDEFINED if result is _SHORT else result

        return run

    def _compile_call(self, target: Node, arguments: list[Node], optional: bool) -> Evaluate:
        items = self._items(list(arguments))
        if target[0] == "member":
            value, key, guarded = self._compile(target[1]), self._compile(target[2]), target[3]

            def run_method(scope: Scope) -> Any:
                source = value(scope)
                if source is _SHORT or (guarded and (source is None or source is UNDEFINED)):
                    return _SHORT
                name = key(scope)
                function = self.member(source, name)
                if optional and (function is None or function is UNDEFINED):
                    return _SHORT
                if function is UNDEFINED:
                    raise type_error(f"{to_string(name)} is not a function")
                return self.call(function, items(scope), source)

            return run_method
        callee = self._compile(target)

        def run(scope: Scope) -> Any:
            function = callee(scope)
            if function is _SHORT or (optional and (function is None or function is UNDEFINED)):
                return _SHORT
            return self.call(function, items(scope))

        return run

    def _compile_new(self, target: Node, arguments: list[Node]) -> Evaluate:
        constructor, items = self._compile(target), self._items(list(arguments))

        def run(scope: Scope) -> Any:
            value = constructor(scope)
            if not isinstance(value, Namespace) or value.construct is None:
                raise type_error("value is not a constructor")
            self.tick()
            return value.construct(items(scope))

        return run

    def _compile_unary(self, operator: str, operand: Node) -> Evaluate:
        if operator == "typeof" and operand[0] == "name":
            name = operand[1]

            def run_typeof(scope: Scope) -> str:
                owner = scope.owner(name)
                return "undefined" if owner is None else type_of(owner.values[name])

            return run_typeof
        if operator == "delete":
            if operand[0] != "member":
                raise ScriptSyntaxError("delete needs a property")
            source, key = self._compile(operand[1]), self._compile(operand[2])

            def run_delete(scope: Scope) -> bool:
                target = source(scope)
                if not isinstance(target, dict) or isinstance(target, Namespace):
                    raise type_error("cannot delete this property")
                target.pop(to_key(key(scope)), None)
                return True

            return run_delete
        value = self._compile(operand)
        if operator == "!":
            return lambda scope: not truthy(value(scope))
        if operator == "-":
            return lambda scope: -to_number(value(scope))
        if operator == "+":
            return lambda scope: to_number(value(scope))
        if operator == "~":
            return lambda scope: float(~to_int32(value(scope)))
        if operator == "typeof":
            return lambda scope: type_of(value(scope))
        return lambda scope: (value(scope), UNDEFINED)[1]

    def _compile_binary(self, operator: str, left: Node, right: Node) -> Evaluate:
        a, b = self._compile(left), self._compile(right)
        if operator == "+":
            return lambda scope: add(a(scope), b(scope))
        if operator == "===":
            return lambda scope: strict_equal(a(scope), b(scope))
        if operator == "!==":
            return lambda scope: not strict_equal(a(scope), b(scope))
        if operator == "==":
            return lambda scope: loose_equal(a(scope), b(scope))
        if operator == "!=":
            return lambda scope: not loose_equal(a(scope), b(scope))
        if operator in {"<", ">", "<=", ">="}:
            return lambda scope: compare(operator, a(scope), b(scope))
        if operator == "in":
            return lambda scope: _contains(a(scope), b(scope))
        if operator == "instanceof":
            raise ScriptSyntaxError("instanceof is not supported")
        return lambda scope: arithmetic(operator, a(scope), b(scope))

    def _compile_logical(self, operator: str, left: Node, right: Node) -> Evaluate:
        a, b = self._compile(left), self._compile(right)

        def run(scope: Scope) -> Any:
            value = a(scope)
            return b(scope) if _continues(operator, value) else value

        return run

    def _compile_conditional(self, test: Node, then: Node, other: Node) -> Evaluate:
        condition, a, b = self._compile(test), self._compile(then), self._compile(other)
        return lambda scope: a(scope) if truthy(condition(scope)) else b(scope)

    def _compile_lambda(
        self, name: str, parameters: list[tuple[Node, Node | None]], rest: Node | None, body: Node, cost: int, arrow: bool,
    ) -> Evaluate:
        targets = [(self._binding(target, "let"), self._optional(default)) for target, default in parameters]
        remaining = None if rest is None else self._binding(rest, "let")
        expression = self._compile(body[1]) if body[0] == "return" else None
        block = None if expression else self._block(body[1])

        def create(scope: Scope) -> Function:
            def invoke(this: Any, arguments: list[Any]) -> Any:
                self.tick(cost)
                local = Scope(scope, function=True)
                if not arrow:
                    local.values["this"] = this
                for index, (bind, default) in enumerate(targets):
                    value = arguments[index] if index < len(arguments) else UNDEFINED
                    if value is UNDEFINED and default is not None:
                        value = default(local)
                    bind(local, value)
                if remaining is not None:
                    remaining(local, arguments[len(targets) :])
                if expression is not None:
                    return expression(local)
                assert block is not None
                signal = block(local)
                return signal.value if signal is not None else UNDEFINED

            return Function(invoke, name)

        return create

    # Assignment

    def _binding(self, target: Node, kind: str) -> Assign:
        """Bind a declared name or pattern in the scope of its declaration."""
        def bind(name: str) -> Assign:
            def run(scope: Scope, value: Any) -> None:
                owner = scope.function if kind == "var" else scope
                owner.values[name] = value
                if kind == "const":
                    owner.constants.add(name)

            return run

        return self._pattern(target, lambda node: bind(node[1]))

    def _target(self, node: Node) -> Assign:
        """Assign to an existing name, a property, or a pattern of them."""
        if node[0] == "member":
            source, key = self._compile(node[1]), self._compile(node[2])
            return lambda scope, value: self.set_member(source(scope), key(scope), value)
        name = node[1]

        def run(scope: Scope, value: Any) -> None:
            owner = scope.owner(name)
            if owner is None:
                _lookup(scope, name)
            elif name in owner.constants or owner.parent is None:
                raise type_error(f"assignment to constant {name!r}")
            else:
                owner.values[name] = value

        return run

    def _pattern(self, node: Node, leaf: Callable[[Node], Assign]) -> Assign:
        if node[0] == "array_pattern":
            items = [
                None if item is None else (self._pattern(item[0], leaf), self._optional(item[1])) for item in node[1]
            ]
            rest = None if node[2] is None else self._pattern(node[2], leaf)

            def run_array(scope: Scope, value: Any) -> None:
                values = iterate(self, value)
                for index, item in enumerate(items):
                    if item is not None:
                        assign, default = item
                        part = values[index] if index < len(values) else UNDEFINED
                        assign(scope, default(scope) if part is UNDEFINED and default else part)
                if rest is not None:
                    rest(scope, values[len(items) :])

            return run_array
        if node[0] == "object_pattern":
            fields = [
                (self._compile(key), self._pattern(target, leaf), self._optional(default))
                for key, target, default in node[1]
            ]
            others = None if node[2] is None else self._pattern(node[2], leaf)

            def run_object(scope: Scope, value: Any) -> None:
                if value is None or value is UNDEFINED:
                    raise type_error(f"cannot destructure {to_string(value)}")
                seen = set()
                for key, assign, default in fields:
                    name = to_key(key(scope))
                    seen.add(name)
                    part = self.member(value, name)
                    assign(scope, default(scope) if part is UNDEFINED and default else part)
                if others is not None:
                    names = own_keys(value) if isinstance(value, dict) else []
                    self.tick(len(names))
                    others(scope, {name: value[name] for name in names if name not in seen})

            return run_object
        return leaf(node)

    def _compile_assign(self, operator: str, target: Node, value: Node) -> Evaluate:
        new = self._compile(value)
        if not operator:
            assign = self._pattern(target, self._target)

            def run(scope: Scope) -> Any:
                result = new(scope)
                assign(scope, result)
                return result

            return run

        def combine(old: Any, scope: Scope) -> tuple[bool, Any]:
            if operator in {"&&", "||", "??"}:
                return (True, new(scope)) if _continues(operator, old) else (False, old)
            return True, add(old, new(scope)) if operator == "+" else arithmetic(operator, old, new(scope))

        return self._modify(target, combine)

    def _modify(self, target: Node, combine: Callable[[Any, Scope], tuple[bool, Any]], *, old: bool = False) -> Evaluate:
        """Read a name or property, store what combine makes of it, and give back the new or the old value."""
        if target[0] == "member":
            source, key = self._compile(target[1]), self._compile(target[2])

            def run_member(scope: Scope) -> Any:
                container, name = source(scope), key(scope)
                before = self.member(container, name)
                changed, after = combine(before, scope)
                if changed:
                    self.set_member(container, name, after)
                return before if old else after

            return run_member
        read, write = self._compile(target), self._target(target)

        def run(scope: Scope) -> Any:
            before = read(scope)
            changed, after = combine(before, scope)
            if changed:
                write(scope, after)
            return before if old else after

        return run

    def _compile_update(self, operator: str, target: Node, prefix: bool) -> Evaluate:
        step = 1.0 if operator == "++" else -1.0
        return self._modify(target, lambda value, scope: (True, to_number(value) + step), old=not prefix)

    # Statements return a signal when they leave the code around them.

    def _block(self, nodes: list[Node]) -> Callable[[Scope], _Signal | None]:
        """Statements that run directly in the given scope, with its functions declared first."""
        functions = [(node[1], self._compile(node[2])) for node in nodes if node[0] == "function"]
        steps: list[Callable[[Scope], _Signal | None]] = [
            self._compile(node) for node in nodes if node[0] != "function"
        ]

        def run(scope: Scope) -> _Signal | None:
            for name, create in functions:
                scope.values[name] = create(scope)
            for step in steps:
                signal = step(scope)
                if signal is not None:
                    return signal
            return None

        return run

    def _compile_block(self, nodes: list[Node]) -> Evaluate:
        body = self._block(nodes)
        return lambda scope: body(Scope(scope))

    def _compile_expression(self, node: Node) -> Evaluate:
        value = self._compile(node)

        def run(scope: Scope) -> None:
            value(scope)

        return run

    def _compile_declare(self, kind: str, items: list[tuple[Node, Node | None]]) -> Evaluate:
        targets = [(self._binding(target, kind), self._optional(value)) for target, value in items]

        def run(scope: Scope) -> None:
            for bind, value in targets:
                bind(scope, UNDEFINED if value is None else value(scope))

        return run

    def _compile_return(self, node: Node | None) -> Evaluate:
        value = self._optional(node)
        return lambda scope: _Signal() if value is None else _Signal(value(scope))

    def _compile_break(self) -> Evaluate:
        return lambda scope: _BREAK

    def _compile_continue(self) -> Evaluate:
        return lambda scope: _CONTINUE

    def _compile_if(self, test: Node, then: Node, other: Node | None) -> Evaluate:
        condition, a, b = self._compile(test), self._compile(then), self._optional(other)

        def run(scope: Scope) -> Any:
            if truthy(condition(scope)):
                return a(scope)
            return None if b is None else b(scope)

        return run

    def _compile_for(
        self, start: Node | None, test: Node | None, step: Node | None, body: Node, cost: int,
    ) -> Evaluate:
        begin, condition, advance, run_body = self._optional(start), self._optional(test), self._optional(step), self._compile(body)

        def run(scope: Scope) -> Any:
            local = Scope(scope)
            if begin is not None:
                begin(local)
            while condition is None or truthy(condition(local)):
                self.tick(cost + 1)
                signal = run_body(local)
                if signal is _BREAK:
                    return None
                if signal is not None and signal is not _CONTINUE:
                    return signal
                # Functions made in one pass keep that pass's variables.
                following = Scope(scope)
                following.values, following.constants = dict(local.values), local.constants
                local = following
                if advance is not None:
                    advance(local)
            return None

        return run

    def _compile_do(self, body: Node, test: Node, cost: int) -> Evaluate:
        run_body, condition = self._compile(body), self._compile(test)

        def run(scope: Scope) -> Any:
            while True:
                self.tick(cost + 1)
                signal = run_body(scope)
                if signal is _BREAK:
                    return None
                if signal is not None and signal is not _CONTINUE:
                    return signal
                if not truthy(condition(scope)):
                    return None

        return run

    def _compile_each(self, each: str, kind: str, target: Node, source: Node, body: Node, cost: int) -> Evaluate:
        bind, value, run_body = self._binding(target, kind), self._compile(source), self._compile(body)

        def run(scope: Scope) -> Any:
            items = value(scope)
            if each == "in":
                names = own_keys(items) if isinstance(items, dict) else [str(i) for i in range(len(items))] if isinstance(items, (list, str)) else []
                items = list(names)
            for item in iterate(self, items):
                self.tick(cost + 1)
                local = Scope(scope)
                bind(local, item)
                signal = run_body(local)
                if signal is _BREAK:
                    return None
                if signal is not None and signal is not _CONTINUE:
                    return signal
            return None

        return run

    def _compile_switch(self, value: Node, cases: list[tuple[Node | None, list[Node]]]) -> Evaluate:
        subject = self._compile(value)
        tests = [self._optional(test) for test, _ in cases]
        bodies = [self._block(body) for _, body in cases]

        def run(scope: Scope) -> Any:
            wanted = subject(scope)
            local = Scope(scope)
            start = next(
                (i for i, test in enumerate(tests) if test is not None and strict_equal(wanted, test(local))),
                next((i for i, test in enumerate(tests) if test is None), len(tests)),
            )
            for body in bodies[start:]:
                signal = body(local)
                if signal is _BREAK:
                    return None
                if signal is not None:
                    return signal
            return None

        return run

    def _compile_throw(self, node: Node) -> Evaluate:
        value = self._compile(node)

        def run(scope: Scope) -> None:
            raise Thrown(value(scope))

        return run

    def _compile_try(self, body: Node, target: Node | None, handler: Node | None, finish: Node | None) -> Evaluate:
        attempt, recover, last = self._compile(body), self._optional(handler), self._optional(finish)
        bind = None if target is None else self._binding(target, "let")

        def run(scope: Scope) -> Any:
            try:
                signal = attempt(scope)
            except Thrown as error:
                if recover is None:
                    if last is not None and (final := last(scope)) is not None:
                        return final
                    raise
                local = Scope(scope)
                if bind is not None:
                    bind(local, error.value)
                try:
                    signal = recover(local)
                except Thrown:
                    if last is not None and (final := last(scope)) is not None:
                        return final
                    raise
            if last is not None and (final := last(scope)) is not None:
                return final
            return signal

        return run


def _lookup(scope: Scope, name: str) -> Any:
    owner = scope.owner(name)
    if owner is None:
        raise Thrown({"name": "ReferenceError", "message": f"{name} is not defined"})
    return owner.values[name]


def _continues(operator: str, value: Any) -> bool:
    """Whether a logical operator goes on to its right side."""
    if operator == "??":
        return value is None or value is UNDEFINED
    return truthy(value) if operator == "&&" else not truthy(value)


def _contains(key: Any, value: Any) -> bool:
    if isinstance(value, dict):
        return to_key(key) in value
    if isinstance(value, list):
        index = array_index(key)
        return index is not None and index < len(value)
    raise type_error("cannot search this value")


def _methods(value: Any) -> dict[str, Any]:
    if isinstance(value, list):
        return ARRAY_METHODS
    if isinstance(value, str):
        return STRING_METHODS
    if isinstance(value, float):
        return NUMBER_METHODS
    if isinstance(value, MapValue):
        return MAP_METHODS
    if isinstance(value, bool):
        return {"toString": lambda runtime, item, arguments: to_string(item)}
    return {}


def _as_node(value: Any, kind: str) -> Any:
    return value if isinstance(value, dict) else {"kind": kind, "text": to_string(value)}


def _label(parts: list[Any]) -> str:
    """Children joined as text; a nested Text contributes its own words."""
    return checked("".join(
        to_string(part["text"]) if isinstance(part, dict) and "text" in part else to_string(part) for part in parts
    ))  # fmt: skip
