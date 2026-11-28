"""A small hand-written tokenizer for the SQL dialect the engine understands."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List

from .errors import SqlSyntaxError

# Token kinds.
IDENT = "IDENT"
STRING = "STRING"
NUMBER = "NUMBER"
SYMBOL = "SYMBOL"
EOF = "EOF"

_SYMBOLS = set("(),.*;=+-/%<>!")


@dataclass(frozen=True)
class Token:
    kind: str
    value: Any
    pos: int
    quoted: bool = False

    def is_ident(self, name: str | None = None) -> bool:
        if self.kind != IDENT:
            return False
        return name is None or self.value.upper() == name

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Token({self.kind}, {self.value!r})"


def tokenize(sql: str) -> List[Token]:
    """Split *sql* into tokens.  Comments (``--`` and ``/* ... */``) are dropped."""
    tokens: List[Token] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and sql.startswith("--", i):
            nl = sql.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if ch == "/" and sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                raise SqlSyntaxError(f"Unterminated block comment at offset {i}")
            i = end + 2
            continue
        if ch == "'":
            value, i = _read_string(sql, i)
            tokens.append(Token(STRING, value, i))
            continue
        if ch in '"`':
            value, i = _read_quoted_ident(sql, i)
            tokens.append(Token(IDENT, value, i, quoted=True))
            continue
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] in "_$"):
                i += 1
            tokens.append(Token(IDENT, sql[start:i], start))
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and sql[i + 1].isdigit()):
            start = i
            seen_dot = False
            while i < n and (sql[i].isdigit() or (sql[i] == "." and not seen_dot)):
                if sql[i] == ".":
                    seen_dot = True
                i += 1
            raw = sql[start:i]
            tokens.append(Token(NUMBER, float(raw) if seen_dot else int(raw), start))
            continue
        if ch in _SYMBOLS:
            start = i
            if ch in "<>!=" and sql.startswith(("!=", "<=", ">=", "<>"), i):
                i += 2
            else:
                i += 1
            tokens.append(Token(SYMBOL, sql[start:i], start))
            continue
        raise SqlSyntaxError(f"Unexpected character {ch!r} at offset {i}")
    tokens.append(Token(EOF, None, len(sql)))
    return tokens


def _read_string(sql: str, start: int) -> tuple[str, int]:
    i = start + 1
    n = len(sql)
    buf: List[str] = []
    while i < n:
        ch = sql[i]
        if ch == "'":
            if i + 1 < n and sql[i + 1] == "'":
                buf.append("'")
                i += 2
                continue
            return "".join(buf), i + 1
        buf.append(ch)
        i += 1
    raise SqlSyntaxError(f"Unterminated string literal starting at offset {start}")


def _read_quoted_ident(sql: str, start: int) -> tuple[str, int]:
    quote = sql[start]
    i = start + 1
    n = len(sql)
    buf: List[str] = []
    while i < n:
        ch = sql[i]
        if ch == quote:
            if i + 1 < n and sql[i + 1] == quote:
                buf.append(quote)
                i += 2
                continue
            return "".join(buf), i + 1
        buf.append(ch)
        i += 1
    raise SqlSyntaxError(f"Unterminated quoted identifier starting at offset {start}")
