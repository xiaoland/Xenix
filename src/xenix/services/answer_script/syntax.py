"""Parse the JavaScript and JSX an interactive answer is written in.

The result is a tree of tuples: node kind first, then its parts. Syntax outside the supported
subset raises ScriptSyntaxError, so the answer can show the rest of its parts.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any

Node = tuple[Any, ...]

MAX_SOURCE = 32_768
MAX_NESTING = 48

_KEYWORDS = frozenset(
    "break case catch class const continue debugger default delete do else export extends finally for function if "
    "import in instanceof let new return super switch this throw try typeof var void while yield".split()
)
_UNSUPPORTED = frozenset("class debugger export extends import super yield".split())
_PUNCTUATORS = sorted(
    (
        "{ } ( ) [ ] ; , < > <= >= == != === !== + - * / % ** ++ -- << >> >>> & | ^ ! ~ && || ?? ? ?. : = += -= *= /= "
        "%= **= <<= >>= >>>= &= |= ^= &&= ||= ??= => . ..."
    ).split(),
    key=len,
    reverse=True,
)
_PUNCTUATOR = re.compile("|".join(map(re.escape, _PUNCTUATORS)))
_SPACE = re.compile(r"(?:[\s\ufeff]+|//[^\n]*|/\*[\s\S]*?\*/)+")
_NAME = re.compile(r"[^\W\d][\w$]*|\$[\w$]*")
_NUMBER = re.compile(r"0[xX][\da-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?")
_REGEX = re.compile(r"/((?:[^\\/\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+)/([a-z]*)")
_JSX_NAME = re.compile(r"[A-Za-z_$][\w$]*(?:[-.][\w$]+)*")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0", "\n": ""}

_BINARY = {
    "??": 1, "||": 2, "&&": 3, "|": 4, "^": 5, "&": 6,
    "==": 7, "!=": 7, "===": 7, "!==": 7,
    "<": 8, ">": 8, "<=": 8, ">=": 8, "in": 8, "instanceof": 8,
    "<<": 9, ">>": 9, ">>>": 9, "+": 10, "-": 10, "*": 11, "/": 11, "%": 11, "**": 12,
}  # fmt: skip
_ASSIGN = frozenset("= += -= *= /= %= **= <<= >>= >>>= &= |= ^= &&= ||= ??=".split())


class ScriptSyntaxError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Token:
    kind: str  # name, keyword, number, string, template, punctuator, end
    value: Any
    start: int
    end: int
    newline: bool  # a line break precedes the token


def parse_program(source: str) -> Node:
    """The statements of a script, with the bindings each block declares."""
    parser = _Parser(source)
    body = parser.statements("end")
    return ("block", body)


def parse_expression(source: str) -> Node:
    """One expression and nothing after it, such as a component of an answer document."""
    parser = _Parser(source)
    node = parser.expression()
    parser.take_if(";")
    if parser.token.kind != "end":
        parser.fail()
    return node


class _Parser:
    def __init__(self, source: str) -> None:
        if len(source) > MAX_SOURCE:
            raise ScriptSyntaxError("script is too long")
        self.source = source
        self.nesting = 0
        self.count = 0
        self.not_arrow: set[int] = set()
        self.token = self.read(0)

    # Tokens. The parser reads one token ahead and re-reads from a position for JSX, templates and regexes.

    def fail(self) -> Any:
        line = self.source.count("\n", 0, self.token.start) + 1
        raise ScriptSyntaxError(f"unexpected {self.token.value!r} on line {line}")

    def read(self, position: int) -> Token:
        source = self.source
        newline = False
        space = _SPACE.match(source, position)
        if space:
            newline = "\n" in space.group()
            position = space.end()
        if position >= len(source):
            return Token("end", "end", position, position, newline)
        char = source[position]
        if match := _NAME.match(source, position):
            word = match.group()
            return Token("keyword" if word in _KEYWORDS else "name", word, position, match.end(), newline)
        if char.isdigit() or (char == "." and source[position + 1 : position + 2].isdigit()):
            match = _NUMBER.match(source, position)
            if match is None or _NAME.match(source, match.end()):
                raise ScriptSyntaxError("invalid number")
            text = match.group().replace("_", "")
            value = float(int(text, 0)) if text[1:2] in {"x", "X", "b", "B", "o", "O"} else float(text)
            return Token("number", value, position, match.end(), newline)
        if char in "\"'":
            value, end = self.quoted(position)
            return Token("string", value, position, end, newline)
        if char == "`":
            return Token("template", None, position, position + 1, newline)
        if match := _PUNCTUATOR.match(source, position):
            text = match.group()
            if text == "?." and source[match.end() : match.end() + 1].isdigit():
                text = "?"
            return Token("punctuator", text, position, position + len(text), newline)
        raise ScriptSyntaxError(f"unexpected character {char!r}")

    def quoted(self, position: int) -> tuple[str, int]:
        quote = self.source[position]
        parts: list[str] = []
        position += 1
        while position < len(self.source):
            char = self.source[position]
            if char == quote:
                return "".join(parts), position + 1
            if char == "\n":
                break
            if char == "\\":
                text, position = self.escape(position)
                parts.append(text)
                continue
            parts.append(char)
            position += 1
        raise ScriptSyntaxError("unfinished string")

    def escape(self, position: int) -> tuple[str, int]:
        char = self.source[position + 1 : position + 2]
        if char in {"u", "x"}:
            match = re.compile(r"\\u\{([\da-fA-F]{1,6})\}|\\u([\da-fA-F]{4})|\\x([\da-fA-F]{2})").match(self.source, position)
            if match is None:
                raise ScriptSyntaxError("invalid escape")
            code = int(next(group for group in match.groups() if group), 16)
            if 0xD800 <= code < 0xDC00:
                low = re.compile(r"\\u([dD][c-fC-F][\da-fA-F]{2})").match(self.source, match.end())
                if low:
                    return chr(0x10000 + ((code - 0xD800) << 10) + int(low.group(1), 16) - 0xDC00), low.end()
            if code > 0x10FFFF or 0xD800 <= code < 0xE000:
                raise ScriptSyntaxError("invalid escape")
            return chr(code), match.end()
        return _ESCAPES.get(char, char), position + 2

    def advance(self) -> Token:
        token = self.token
        self.token = self.read(token.end)
        return token

    def at(self, *values: str) -> bool:
        return self.token.kind in {"punctuator", "keyword"} and self.token.value in values

    def take_if(self, value: str) -> bool:
        if self.at(value):
            self.advance()
            return True
        return False

    def expect(self, value: str) -> None:
        if not self.take_if(value):
            self.fail()

    def name(self) -> str:
        if self.token.kind != "name":
            self.fail()
        return str(self.advance().value)

    def enter(self) -> None:
        self.count += 1
        self.nesting += 1
        if self.nesting > MAX_NESTING:
            raise ScriptSyntaxError("script nests too deeply")

    def leave(self) -> None:
        self.nesting -= 1

    # Statements

    def statements(self, end: str) -> list[Node]:
        body: list[Node] = []
        while not (self.token.kind == "end" if end == "end" else self.at(end)):
            if self.token.kind == "end":
                self.fail()
            body.append(self.statement())
        return body

    def block(self) -> Node:
        self.expect("{")
        body = self.statements("}")
        self.expect("}")
        return ("block", body)

    def end_statement(self) -> None:
        if not (self.take_if(";") or self.at("}") or self.token.kind == "end" or self.token.newline):
            self.fail()

    def statement(self) -> Node:
        self.enter()
        node = self._statement()
        self.leave()
        return node

    def _statement(self) -> Node:
        token = self.token
        if token.kind == "keyword":
            if token.value in _UNSUPPORTED:
                self.fail()
            handler = getattr(self, f"_{token.value}_statement", None)
            if handler is not None:
                return handler()  # type: ignore[no-any-return]
            if token.value in {"const", "let", "var"}:
                node = self.declaration()
                self.end_statement()
                return node
        elif token.kind == "punctuator":
            if token.value == "{":
                return self.block()
            if token.value == ";":
                self.advance()
                return ("block", [])
        expression = self.expression()
        self.end_statement()
        return ("expression", expression)

    def declaration(self) -> Node:
        kind = self.advance().value
        items: list[tuple[Node, Node | None]] = []
        while True:
            target = self.pattern()
            value = self.assignment() if self.take_if("=") else None
            items.append((target, value))
            if not self.take_if(","):
                return ("declare", kind, items)

    def _function_statement(self) -> Node:
        self.advance()
        if self.at("*"):
            self.fail()
        name = self.name()
        return ("function", name, self.function_rest(name))

    def _return_statement(self) -> Node:
        self.advance()
        value = None
        if not (self.at(";", "}") or self.token.kind == "end" or self.token.newline):
            value = self.expression()
        self.end_statement()
        return ("return", value)

    def _if_statement(self) -> Node:
        self.advance()
        test = self.parenthesized()
        then = self.statement()
        other = self.statement() if self.take_if("else") else None
        return ("if", test, then, other)

    def _while_statement(self) -> Node:
        self.advance()
        before = self.count
        test = self.parenthesized()
        body = self.statement()
        return ("for", None, test, None, body, self.count - before)

    def _do_statement(self) -> Node:
        self.advance()
        before = self.count
        body = self.statement()
        self.expect("while")
        test = self.parenthesized()
        self.take_if(";")
        return ("do", body, test, self.count - before)

    def _for_statement(self) -> Node:
        self.advance()
        self.expect("(")
        before = self.count
        start: Node | None = None
        if self.at("const", "let", "var"):
            saved = self.token
            kind = self.advance().value
            target = self.pattern()
            if self.at("in") or (self.token.kind == "name" and self.token.value == "of"):
                each = self.advance().value
                source = self.expression()
                self.expect(")")
                body = self.statement()
                return ("each", each, kind, target, source, body, self.count - before)
            self.token = saved
            start = self.declaration()
        elif not self.at(";"):
            start = ("expression", self.expression())
        self.expect(";")
        test = None if self.at(";") else self.expression()
        self.expect(";")
        step = None if self.at(")") else self.expression()
        self.expect(")")
        body = self.statement()
        return ("for", start, test, step, body, self.count - before)

    def _break_statement(self) -> Node:
        kind = self.advance().value
        self.end_statement()
        return (kind,)

    _continue_statement = _break_statement

    def _throw_statement(self) -> Node:
        self.advance()
        value = self.expression()
        self.end_statement()
        return ("throw", value)

    def _try_statement(self) -> Node:
        self.advance()
        body = self.block()
        target: Node | None = None
        handler = finish = None
        if self.take_if("catch"):
            if self.take_if("("):
                target = self.pattern()
                self.expect(")")
            handler = self.block()
        if self.take_if("finally"):
            finish = self.block()
        if handler is None and finish is None:
            self.fail()
        return ("try", body, target, handler, finish)

    def _switch_statement(self) -> Node:
        self.advance()
        value = self.parenthesized()
        self.expect("{")
        cases: list[tuple[Node | None, list[Node]]] = []
        while not self.take_if("}"):
            if self.take_if("default"):
                test = None
            else:
                self.expect("case")
                test = self.expression()
            self.expect(":")
            body: list[Node] = []
            while not self.at("case", "default", "}"):
                body.append(self.statement())
            cases.append((test, body))
        return ("switch", value, cases)

    def parenthesized(self) -> Node:
        self.expect("(")
        node = self.expression()
        self.expect(")")
        return node

    # Binding patterns

    def pattern(self) -> Node:
        self.enter()
        node = self._pattern()
        self.leave()
        return node

    def _pattern(self) -> Node:
        if self.take_if("["):
            items: list[tuple[Node, Node | None] | None] = []
            rest = None
            while not self.take_if("]"):
                if self.take_if(","):
                    items.append(None)
                    continue
                if self.take_if("..."):
                    rest = self.pattern()
                    self.expect("]")
                    break
                items.append(self.pattern_default())
                if not self.at("]"):
                    self.expect(",")
            return ("array_pattern", items, rest)
        if self.take_if("{"):
            fields: list[tuple[Node, Node, Node | None]] = []
            rest = None
            while not self.take_if("}"):
                if self.take_if("..."):
                    rest = self.pattern()
                    self.expect("}")
                    break
                shorthand = self.token.kind == "name"
                key = self.property_key()
                if self.take_if(":"):
                    target, default = self.pattern_default()
                elif shorthand:
                    target = ("name", key[1])
                    default = self.assignment() if self.take_if("=") else None
                else:
                    self.fail()
                fields.append((key, target, default))
                if not self.at("}"):
                    self.expect(",")
            return ("object_pattern", fields, rest)
        return ("name", self.name())

    def pattern_default(self) -> tuple[Node, Node | None]:
        target = self.pattern()
        return target, self.assignment() if self.take_if("=") else None

    def property_key(self) -> Node:
        token = self.token
        if token.kind in {"name", "keyword", "string"}:
            self.advance()
            return ("string", token.value)
        if token.kind == "number":
            self.advance()
            return ("number", token.value)
        self.expect("[")
        node = self.assignment()
        self.expect("]")
        return node

    # Expressions

    def expression(self) -> Node:
        node = self.assignment()
        if self.at(","):
            items = [node]
            while self.take_if(","):
                items.append(self.assignment())
            return ("sequence", items)
        return node

    def assignment(self) -> Node:
        self.enter()
        node = self._assignment()
        self.leave()
        return node

    def _assignment(self) -> Node:
        arrow = self.arrow_function()
        if arrow is not None:
            return arrow
        node = self.conditional()
        if self.token.kind == "punctuator" and self.token.value in _ASSIGN:
            operator = self.advance().value
            target = self.target(node) if operator == "=" else node
            if target[0] not in {"name", "member"} and not (operator == "=" and target[0].endswith("_pattern")):
                self.fail()
            return ("assign", operator[:-1], target, self.assignment())
        return node

    def target(self, node: Node) -> Node:
        """Read an array or object literal on the left of an assignment as a pattern."""
        if node[0] in {"name", "member"}:
            return node
        if node[0] == "array":
            items: list[tuple[Node, Node | None] | None] = []
            rest = None
            for index, item in enumerate(node[1]):
                if item is None:
                    items.append(None)
                elif item[0] == "spread" and index == len(node[1]) - 1:
                    rest = self.target(item[1])
                else:
                    items.append(self.target_default(item))
            return ("array_pattern", items, rest)
        if node[0] == "object":
            fields: list[tuple[Node, Node, Node | None]] = []
            for item in node[1]:
                if item[0] != "property":
                    self.fail()
                fields.append((item[1], *self.target_default(item[2])))
            return ("object_pattern", fields, None)
        return self.fail()  # type: ignore[no-any-return]

    def target_default(self, node: Node) -> tuple[Node, Node | None]:
        if node[0] == "assign" and node[1] == "":
            return node[2], node[3]
        return self.target(node), None

    def arrow_function(self) -> Node | None:
        token = self.token
        if token.kind == "name":
            if token.value == "async":
                following = self.read(token.end)
                if following.kind in {"name", "keyword"} or following.value == "(":
                    self.fail()
            if self.read(token.end).value != "=>":
                return None
            self.advance()
            return self.arrow_body([(("name", token.value), None)], None)
        if not self.at("(") or token.start in self.not_arrow:
            return None
        state = (self.token, self.nesting, self.count)
        try:
            self.advance()
            parameters, rest = self.parameters()
            arrow = self.at("=>") and not self.token.newline
        except ScriptSyntaxError:
            arrow = False
        if arrow:
            return self.arrow_body(parameters, rest)
        self.token, self.nesting, self.count = state
        self.not_arrow.add(token.start)
        return None

    def parameters(self) -> tuple[list[tuple[Node, Node | None]], Node | None]:
        items: list[tuple[Node, Node | None]] = []
        rest = None
        while not self.take_if(")"):
            if self.take_if("..."):
                rest = self.pattern()
                self.expect(")")
                break
            items.append(self.pattern_default())
            if not self.at(")"):
                self.expect(",")
        return items, rest

    def arrow_body(self, parameters: list[tuple[Node, Node | None]], rest: Node | None) -> Node:
        before = self.count
        self.expect("=>")
        body = self.block() if self.at("{") else ("return", self.assignment())
        return ("lambda", "", parameters, rest, body, self.count - before + 1, True)

    def function_rest(self, name: str) -> Node:
        before = self.count
        self.expect("(")
        parameters, rest = self.parameters()
        body = self.block()
        return ("lambda", name, parameters, rest, body, self.count - before + 1, False)

    def conditional(self) -> Node:
        test = self.binary(1)
        if not self.take_if("?"):
            return test
        then = self.assignment()
        self.expect(":")
        return ("conditional", test, then, self.assignment())

    def binary(self, minimum: int) -> Node:
        left = self.unary()
        while self.token.kind in {"punctuator", "keyword"}:
            operator = self.token.value
            level = _BINARY.get(operator, 0)
            if level < minimum or (operator == "/" and self.source.startswith(">", self.token.end)):
                break  # a slash before ">" closes a component
            self.advance()
            self.enter()
            right = self.binary(level if operator == "**" else level + 1)
            self.leave()
            kind = "logical" if operator in {"&&", "||", "??"} else "binary"
            left = (kind, operator, left, right)
        return left

    def unary(self) -> Node:
        if self.at("!", "-", "+", "~", "typeof", "void", "delete"):
            operator = self.advance().value
            self.enter()
            operand = self.unary()
            self.leave()
            return ("unary", operator, operand)
        if self.at("++", "--"):
            operator = self.advance().value
            return self.update(operator, self.unary(), prefix=True)
        node = self.postfix()
        if self.at("++", "--") and not self.token.newline:
            return self.update(self.advance().value, node, prefix=False)
        return node

    def update(self, operator: str, target: Node, *, prefix: bool) -> Node:
        if target[0] not in {"name", "member"}:
            self.fail()
        return ("update", operator, target, prefix)

    def postfix(self) -> Node:
        node = self.new() if self.at("new") else self.primary()
        optional = False
        while True:
            self.count += 1
            if self.take_if("."):
                node = ("member", node, self.property_name(), False)
            elif self.take_if("?."):
                optional = True
                if self.at("("):
                    node = ("call", node, self.arguments(), True)
                elif self.take_if("["):
                    node = ("member", node, self.expression(), True)
                    self.expect("]")
                else:
                    node = ("member", node, self.property_name(), True)
            elif self.take_if("["):
                node = ("member", node, self.expression(), False)
                self.expect("]")
            elif self.at("("):
                node = ("call", node, self.arguments(), False)
            else:
                return ("chain", node) if optional else node

    def property_name(self) -> Node:
        if self.token.kind not in {"name", "keyword"}:
            self.fail()
        return ("string", self.advance().value)

    def new(self) -> Node:
        self.advance()
        node: Node = ("name", self.name())
        while self.take_if("."):
            node = ("member", node, self.property_name(), False)
        return ("new", node, self.arguments() if self.at("(") else [])

    def arguments(self) -> list[Node]:
        self.expect("(")
        items: list[Node] = []
        while not self.take_if(")"):
            items.append(self.spreadable())
            if not self.at(")"):
                self.expect(",")
        return items

    def spreadable(self) -> Node:
        return ("spread", self.assignment()) if self.take_if("...") else self.assignment()

    def primary(self) -> Node:
        token = self.token
        self.count += 1
        if token.kind in {"number", "string"}:
            self.advance()
            return (token.kind, token.value)
        if token.kind == "name":
            self.advance()
            if token.value in {"true", "false", "null"}:
                return ("constant", {"true": True, "false": False, "null": None}[token.value])
            return ("name", token.value)
        if token.kind == "template":
            return self.template()
        if self.take_if("this"):
            return ("name", "this")
        if self.take_if("("):
            node = self.expression()
            self.expect(")")
            return ("chain", node[1]) if node[0] == "chain" else node
        if self.take_if("["):
            items: list[Node | None] = []
            while not self.take_if("]"):
                if self.take_if(","):
                    items.append(None)
                    continue
                items.append(self.spreadable())
                if not self.at("]"):
                    self.expect(",")
            return ("array", items)
        if self.take_if("{"):
            return self.object()
        if self.take_if("function"):
            name = self.name() if self.token.kind == "name" else ""
            return self.function_rest(name)
        if self.at("<"):
            node, end = self.jsx(token.start)
            self.token = self.read(end)
            return node
        if self.at("/", "/="):
            match = _REGEX.match(self.source, token.start)
            if match:
                self.token = self.read(match.end())
                return ("regex", match.group(1), match.group(2))
        return self.fail()  # type: ignore[no-any-return]

    def object(self) -> Node:
        items: list[Node] = []
        while not self.take_if("}"):
            if self.take_if("..."):
                items.append(("spread", self.assignment()))
            else:
                shorthand = self.token.kind == "name"
                key = self.property_key()
                if self.take_if(":"):
                    items.append(("property", key, self.assignment()))
                elif self.at("("):
                    items.append(("property", key, self.function_rest(str(key[1]))))
                elif shorthand and self.at(",", "}"):
                    items.append(("property", key, ("name", key[1])))
                else:
                    self.fail()
            if not self.at("}"):
                self.expect(",")
        return ("object", items)

    def template(self) -> Node:
        """Read from the opening backtick up to the closing one, parsing each substitution in place."""
        position = self.token.end
        parts: list[Node] = []
        text: list[str] = []
        while position < len(self.source):
            char = self.source[position]
            if char == "`":
                parts.append(("string", "".join(text)))
                self.token = self.read(position + 1)
                return ("template", parts)
            if char == "\\":
                piece, position = self.escape(position)
                text.append(piece)
            elif self.source.startswith("${", position):
                parts.append(("string", "".join(text)))
                text = []
                node, position = self.embedded(position + 2)
                parts.append(node)
            else:
                text.append(char)
                position += 1
        raise ScriptSyntaxError("unfinished template")

    def embedded(self, position: int) -> tuple[Node, int]:
        """An expression up to its closing brace, and the position after that brace."""
        self.token = self.read(position)
        node = self.expression()
        if not self.at("}"):
            self.fail()
        return node, self.token.end

    # JSX is read by position, because its text is not made of tokens.

    def jsx(self, position: int) -> tuple[Node, int]:
        self.enter()
        result = self._jsx(position)
        self.leave()
        return result

    def skip(self, position: int) -> int:
        space = _SPACE.match(self.source, position)
        return space.end() if space else position

    def jsx_name(self, position: int) -> tuple[str, int]:
        match = _JSX_NAME.match(self.source, position)
        if match is None:
            raise ScriptSyntaxError("invalid component name")
        return match.group(), match.end()

    def _jsx(self, position: int) -> tuple[Node, int]:
        source = self.source
        position = self.skip(position + 1)
        name = ""
        attributes: list[Node] = []
        if not source.startswith(">", position):
            name, position = self.jsx_name(position)
        while True:
            position = self.skip(position)
            if source.startswith("/", position):
                position = self.skip(position + 1)
                if not name or not source.startswith(">", position):
                    raise ScriptSyntaxError("unfinished component")
                return ("element", name, attributes, []), position + 1
            if source.startswith(">", position):
                position += 1
                break
            if source.startswith("{", position):
                position = self.skip(position + 1)
                if not source.startswith("...", position):
                    raise ScriptSyntaxError("invalid component property")
                node, position = self.embedded(position + 3)
                attributes.append(("spread", node))
                continue
            key, position = self.jsx_name(position)
            position = self.skip(position)
            value: Node = ("constant", True)
            if source.startswith("=", position):
                position = self.skip(position + 1)
                char = source[position : position + 1]
                if char == "{":
                    value, position = self.embedded(position + 1)
                elif char in {'"', "'"}:
                    end = source.find(char, position + 1)
                    if end < 0:
                        raise ScriptSyntaxError("unfinished property")
                    if source.startswith("+", self.skip(end + 1)):
                        # Models sometimes leave out the braces around a joined string.
                        self.token = self.read(position)
                        value = self.binary(1)
                        position = self.token.start
                    else:
                        value, position = ("string", html.unescape(source[position + 1 : end])), end + 1
                else:
                    raise ScriptSyntaxError("invalid component property")
            attributes.append(("property", ("string", key), value))
        children, position = self.jsx_children(position)
        closing, position = ("", self.skip(position))
        if not source.startswith(">", position):
            closing, position = self.jsx_name(position)
            position = self.skip(position)
        if closing != name or not source.startswith(">", position):
            raise ScriptSyntaxError(f"<{name}> is not closed")
        return ("element", name, attributes, children), position + 1

    def jsx_children(self, position: int) -> tuple[list[Node], int]:
        """Children up to the closing tag, and the position after its slash."""
        source = self.source
        children: list[Node] = []
        while True:
            match = re.compile(r"[^<{]*").match(source, position)
            text = _jsx_text(match.group()) if match else ""
            if text:
                children.append(("string", text))
            position = match.end() if match else position
            if position >= len(source):
                raise ScriptSyntaxError("unfinished component")
            if source[position] == "{":
                inner = self.skip(position + 1)
                if source.startswith("}", inner):
                    position = inner + 1
                    continue
                node, position = self.embedded(position + 1)
                children.append(node)
                continue
            after = self.skip(position + 1)
            if source.startswith("/", after):
                return children, after + 1
            node, position = self.jsx(position)
            children.append(node)


def _jsx_text(text: str) -> str:
    """JSX text drops the line breaks and indentation that only lay out the source."""
    lines = text.split("\n")
    kept = []
    for index, line in enumerate(lines):
        if index:
            line = line.lstrip(" \t\r")
        if index < len(lines) - 1:
            line = line.rstrip(" \t\r")
        if line:
            kept.append(line)
    return html.unescape(" ".join(kept))
