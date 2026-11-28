"""Recursive-descent parser for the engine's SQL subset."""

from __future__ import annotations

from typing import List, Optional

from . import ast_nodes as ast
from .errors import SqlSyntaxError
from .lexer import EOF, IDENT, NUMBER, STRING, SYMBOL, Token, tokenize

_RESERVED = {
    "SELECT", "FROM", "WHERE", "ORDER", "BY", "LIMIT", "OFFSET", "ASC", "DESC",
    "AND", "OR", "NOT", "NULL", "AS", "CREATE", "TABLE", "TEMPORARY", "TEMP",
    "DROP", "INSERT", "INTO", "VALUES", "DEFAULT", "UPDATE", "SET", "DELETE",
    "BEGIN", "COMMIT", "ROLLBACK", "IF", "EXISTS", "PRIMARY", "KEY", "FOR",
    "READ", "TEMP_TABLE_POLICY", "TRANSACTION", "WORK", "IS", "TRUE", "FALSE",
    "ON", "ROWS",
}

_COMPARISONS = {"=", "!=", "<>", "<", "<=", ">", ">="}


class Parser:
    def __init__(self, sql: str):
        self.tokens = tokenize(sql)
        self.pos = 0

    # -- token helpers -------------------------------------------------
    def peek(self, offset: int = 0) -> Token:
        idx = self.pos + offset
        return self.tokens[idx] if idx < len(self.tokens) else self.tokens[-1]

    def advance(self) -> Token:
        tok = self.peek()
        if tok.kind == EOF:
            raise SqlSyntaxError("Unexpected end of statement")
        self.pos += 1
        return tok

    def at_end(self) -> bool:
        return self.peek().kind == EOF

    def accept_symbol(self, sym: str) -> bool:
        tok = self.peek()
        if tok.kind == SYMBOL and tok.value == sym:
            self.pos += 1
            return True
        return False

    def expect_symbol(self, sym: str) -> Token:
        if not self.accept_symbol(sym):
            raise SqlSyntaxError(f"Expected {sym!r}, found {self.peek().value!r}")
        return self.tokens[self.pos - 1]

    def accept_keyword(self, *names: str) -> Optional[str]:
        tok = self.peek()
        if tok.kind == IDENT and not tok.quoted and tok.value.upper() in names:
            self.pos += 1
            return tok.value.upper()
        return None

    def expect_keyword(self, *names: str) -> str:
        got = self.accept_keyword(*names)
        if got is None:
            raise SqlSyntaxError(
                f"Expected {'/'.join(names)}, found {self.peek().value!r}"
            )
        return got

    def accept_identifier(self) -> Optional[str]:
        tok = self.peek()
        if tok.kind == IDENT:
            self.pos += 1
            return tok.value
        return None

    def expect_identifier(self, what: str = "identifier") -> str:
        tok = self.peek()
        if tok.kind != IDENT:
            raise SqlSyntaxError(f"Expected {what}, found {tok.value!r}")
        self.pos += 1
        return tok.value

    # -- entry points --------------------------------------------------
    def parse_statement(self) -> object:
        stmt = self._parse_statement_inner()
        if not self.at_end():
            raise SqlSyntaxError(f"Unexpected trailing token {self.peek().value!r}")
        return stmt

    def _parse_statement_inner(self) -> object:
        kw = self.expect_keyword(
            "SELECT", "CREATE", "DROP", "INSERT", "UPDATE", "DELETE",
            "BEGIN", "COMMIT", "ROLLBACK", "SET",
        )
        if kw == "SELECT":
            return self._parse_select_body()
        if kw == "CREATE":
            return self._parse_create()
        if kw == "DROP":
            return self._parse_drop()
        if kw == "INSERT":
            return self._parse_insert()
        if kw == "UPDATE":
            return self._parse_update()
        if kw == "DELETE":
            return self._parse_delete()
        if kw == "BEGIN":
            # BEGIN [TRANSACTION|WORK] is accepted for convenience.
            self.accept_keyword("TRANSACTION", "WORK")
            return ast.Begin()
        if kw == "COMMIT":
            self.accept_keyword("TRANSACTION", "WORK")
            return ast.Commit()
        if kw == "ROLLBACK":
            self.accept_keyword("TRANSACTION", "WORK")
            return ast.Rollback()
        return self._parse_set()

    # -- DDL -----------------------------------------------------------
    def _parse_create(self) -> ast.CreateTable:
        temporary = bool(self.accept_keyword("TEMPORARY", "TEMP"))
        self.expect_keyword("TABLE")
        if_not_exists = False
        if self.accept_keyword("IF"):
            self.expect_keyword("NOT")
            self.expect_keyword("EXISTS")
            if_not_exists = True
        name = self.expect_identifier("table name")
        self.expect_symbol("(")
        columns: List[ast.ColumnDef] = []
        while True:
            col_name = self.expect_identifier("column name")
            col_type = "ANY"
            if self.peek().kind == IDENT and not self.peek().quoted:
                type_tok = self.advance()
                col_type = type_tok.value.upper()
                if col_type not in {"ANY", "INT", "INTEGER", "REAL", "TEXT", "STRING", "BOOL", "BOOLEAN"}:
                    raise SqlSyntaxError(f"Unsupported column type {type_tok.value!r}")
            primary_key = False
            if self.accept_keyword("PRIMARY"):
                self.expect_keyword("KEY")
                primary_key = True
            columns.append(ast.ColumnDef(col_name, col_type, primary_key))
            if not self.accept_symbol(","):
                break
        self.expect_symbol(")")
        on_commit = None
        if self.accept_keyword("ON"):
            self.expect_keyword("COMMIT")
            mode = self.expect_keyword("PRESERVE", "DELETE")
            self.expect_keyword("ROWS")
            on_commit = (
                "PRESERVE_ON_COMMIT" if mode == "PRESERVE" else "DELETE_ON_COMMIT"
            )
        return ast.CreateTable(name, columns, temporary, if_not_exists, on_commit)

    def _parse_drop(self) -> ast.DropTable:
        if_exists = False
        if self.accept_keyword("IF"):
            self.expect_keyword("EXISTS")
            if_exists = True
        self.expect_keyword("TABLE")
        name = self.expect_identifier("table name")
        self.accept_symbol(";")
        return ast.DropTable(name, if_exists)

    # -- DML -----------------------------------------------------------
    def _parse_insert(self) -> ast.Insert:
        self.expect_keyword("INTO")
        table = self.expect_identifier("table name")
        columns: Optional[List[str]] = None
        if self.accept_symbol("("):
            columns = []
            while True:
                columns.append(self.expect_identifier("column name"))
                if not self.accept_symbol(","):
                    break
            self.expect_symbol(")")
        if self.accept_keyword("DEFAULT"):
            self.expect_keyword("VALUES")
            return ast.Insert(table, columns, [], default_values=True)
        self.expect_keyword("VALUES")
        rows: List[List[ast.Expr]] = []
        while True:
            self.expect_symbol("(")
            row: List[ast.Expr] = []
            while True:
                row.append(self.parse_expr())
                if not self.accept_symbol(","):
                    break
            self.expect_symbol(")")
            rows.append(row)
            if not self.accept_symbol(","):
                break
        return ast.Insert(table, columns, rows)

    def _parse_update(self) -> ast.Update:
        table = self.expect_identifier("table name")
        self.expect_keyword("SET")
        assignments = []
        while True:
            col = self.expect_identifier("column name")
            self.expect_symbol("=")
            assignments.append((col, self.parse_expr()))
            if not self.accept_symbol(","):
                break
        where = None
        if self.accept_keyword("WHERE"):
            where = self.parse_expr()
        return ast.Update(table, assignments, where)

    def _parse_delete(self) -> ast.Delete:
        self.expect_keyword("FROM")
        table = self.expect_identifier("table name")
        where = None
        if self.accept_keyword("WHERE"):
            where = self.parse_expr()
        return ast.Delete(table, where)

    # -- SELECT --------------------------------------------------------
    def _parse_select_body(self) -> ast.Select:
        items: List[ast.SelectItem] = []
        while True:
            items.append(self._parse_select_item())
            if not self.accept_symbol(","):
                break
        source = None
        if self.accept_keyword("FROM"):
            tname = self.expect_identifier("table name")
            alias = None
            if self.accept_keyword("AS"):
                alias = self.expect_identifier("table alias")
            elif self._is_bare_alias():
                alias = self.expect_identifier("table alias")
            source = ast.TableRef(tname, alias)
        where = None
        if self.accept_keyword("WHERE"):
            where = self.parse_expr()
        order_by = []
        if self.accept_keyword("ORDER"):
            self.expect_keyword("BY")
            while True:
                expr = self.parse_expr()
                descending = False
                if self.accept_keyword("ASC"):
                    pass
                elif self.accept_keyword("DESC"):
                    descending = True
                order_by.append((expr, descending))
                if not self.accept_symbol(","):
                    break
        limit = None
        if self.accept_keyword("LIMIT"):
            limit = self._parse_nonneg_int("LIMIT")
        offset = None
        if self.accept_keyword("OFFSET"):
            offset = self._parse_nonneg_int("OFFSET")
        for_read = False
        if self.accept_keyword("FOR"):
            mode = self.expect_keyword("READ")
            if mode != "READ":
                raise SqlSyntaxError(f"Unsupported locking clause FOR {mode}")
            for_read = True
        self.accept_symbol(";")
        return ast.Select(items, source, where, order_by, limit, offset, for_read)

    def _parse_select_item(self) -> ast.SelectItem:
        if self.accept_symbol("*"):
            return ast.SelectItem(None, ast.Star(None), None)
        tok = self.peek()
        if tok.kind == IDENT and self.peek(1).kind == SYMBOL and self.peek(1).value == "." \
                and self.peek(2).kind == SYMBOL and self.peek(2).value == "*":
            qualifier = self.expect_identifier()
            self.expect_symbol(".")
            self.expect_symbol("*")
            return ast.SelectItem(None, ast.Star(qualifier), None)
        expr = self.parse_expr()
        alias = None
        if self.accept_keyword("AS"):
            alias = self.expect_identifier("column alias")
        elif self._is_bare_alias():
            alias = self.expect_identifier("column alias")
        return ast.SelectItem(expr, None, alias)

    def _is_bare_alias(self) -> bool:
        tok = self.peek()
        return (
            tok.kind == IDENT
            and (tok.quoted or tok.value.upper() not in _RESERVED)
        )

    def _parse_nonneg_int(self, clause: str) -> int:
        tok = self.peek()
        if tok.kind != NUMBER or not isinstance(tok.value, int):
            raise SqlSyntaxError(f"{clause} expects an integer, found {tok.value!r}")
        self.pos += 1
        if tok.value < 0:
            raise SqlSyntaxError(f"{clause} must not be negative")
        return tok.value

    # -- SET -----------------------------------------------------------
    def _parse_set(self) -> ast.SetPolicy:
        self.expect_keyword("TEMP_TABLE_POLICY")
        # The policy token may be written as a bare word or quoted.
        tok = self.peek()
        if tok.kind != IDENT:
            raise SqlSyntaxError(f"Expected a temp-table policy, found {tok.value!r}")
        self.pos += 1
        policy = str(tok.value).lower()
        self.accept_symbol(";")
        return ast.SetPolicy(policy)

    # -- expressions ---------------------------------------------------
    def parse_expr(self) -> ast.Expr:
        return self._parse_or()

    def _parse_or(self) -> ast.Expr:
        left = self._parse_and()
        while self.accept_keyword("OR"):
            left = ast.BinaryOp("OR", left, self._parse_and())
        return left

    def _parse_and(self) -> ast.Expr:
        left = self._parse_not()
        while self.accept_keyword("AND"):
            left = ast.BinaryOp("AND", left, self._parse_not())
        return left

    def _parse_not(self) -> ast.Expr:
        if self.accept_keyword("NOT"):
            return ast.UnaryOp("NOT", self._parse_not())
        return self._parse_comparison()

    def _parse_comparison(self) -> ast.Expr:
        left = self._parse_additive()
        while True:
            tok = self.peek()
            if tok.kind == SYMBOL and tok.value in _COMPARISONS:
                op = "<>" if tok.value == "<>" else tok.value
                self.pos += 1
                left = ast.BinaryOp(op, left, self._parse_additive())
                continue
            break
        return left

    def _parse_additive(self) -> ast.Expr:
        left = self._parse_multiplicative()
        while True:
            tok = self.peek()
            if tok.kind == SYMBOL and tok.value in {"+", "-"}:
                self.pos += 1
                left = ast.BinaryOp(tok.value, left, self._parse_multiplicative())
                continue
            break
        return left

    def _parse_multiplicative(self) -> ast.Expr:
        left = self._parse_unary()
        while True:
            tok = self.peek()
            if tok.kind == SYMBOL and tok.value in {"*", "/"}:
                self.pos += 1
                left = ast.BinaryOp(tok.value, left, self._parse_unary())
                continue
            break
        return left

    def _parse_unary(self) -> ast.Expr:
        tok = self.peek()
        if tok.kind == SYMBOL and tok.value in {"+", "-"}:
            self.pos += 1
            return ast.UnaryOp(tok.value, self._parse_unary())
        return self._parse_postfix()

    def _parse_postfix(self) -> ast.Expr:
        expr = self._parse_primary()
        while self.accept_keyword("IS"):
            negated = bool(self.accept_keyword("NOT"))
            self.expect_keyword("NULL")
            expr = ast.IsNull(expr, negated)
        return expr

    def _parse_primary(self) -> ast.Expr:
        tok = self.peek()
        if tok.kind == NUMBER or tok.kind == STRING:
            self.pos += 1
            return ast.Literal(tok.value)
        if tok.kind == IDENT and not tok.quoted:
            upper = tok.value.upper()
            if upper == "NULL":
                self.pos += 1
                return ast.Literal(None)
            if upper in {"TRUE", "FALSE"}:
                self.pos += 1
                return ast.Literal(upper == "TRUE")
        if tok.kind == IDENT:
            self.pos += 1
            if self.accept_symbol("."):
                col = self.expect_identifier("column name")
                return ast.ColumnRef(col, tok.value)
            return ast.ColumnRef(tok.value)
        if self.accept_symbol("("):
            expr = self.parse_expr()
            self.expect_symbol(")")
            return expr
        raise SqlSyntaxError(f"Unexpected token {tok.value!r} in expression")


def parse_statement(sql: str) -> object:
    return Parser(sql).parse_statement()


def parse_script(sql: str) -> List[object]:
    """Parse one or more ``;``-separated statements from *sql*."""
    tokens = tokenize(sql)
    statements: List[object] = []
    start = 0
    i = 0
    while i <= len(tokens):
        tok = tokens[i] if i < len(tokens) else None
        if tok is None or (tok.kind == SYMBOL and tok.value == ";"):
            chunk = tokens[start:i]
            if chunk:
                parser = Parser("".join(_render_token(t) for t in chunk))
                statements.append(parser.parse_statement())
            start = i + 1
        i += 1
    return statements


def _render_token(tok: Token) -> str:  # pragma: no cover - convenience helper
    if tok.kind == EOF:
        return ""
    if tok.kind == STRING:
        return "'" + str(tok.value).replace("'", "''") + "'"
    if tok.kind == IDENT and tok.quoted:
        return '"' + str(tok.value).replace('"', '""') + '"'
    return str(tok.value) + " "
