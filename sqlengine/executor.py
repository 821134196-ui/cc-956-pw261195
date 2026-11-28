"""Statement execution, name resolution, cursors and transaction policy."""

from __future__ import annotations

from typing import Any, List, Optional, Sequence, Tuple

from . import ast_nodes as ast
from .errors import (
    ColumnNotFoundError,
    CursorClosedError,
    DuplicateColumnError,
    DuplicateTableError,
    InFailedSqlTransactionError,
    SessionClosedError,
    SqlError,
    SqlSyntaxError,
    TableNotFoundError,
    TempTableClearedError,
    TransactionStateError,
    TypeMismatchError,
)
from .eval import coerce, eval_expr, sort_key, truthy
from .parser import parse_statement
from .session import Session
from .storage import Table, make_table
from .temp import DELETE_ON_COMMIT, normalise_policy


# -------------------------------------------------------------------------
# Dispatch
# -------------------------------------------------------------------------

def execute_sql(session: Session, sql: str):
    if session.closed:
        raise SessionClosedError("Session has been disconnected")

    # Parse first: a COMMIT/ROLLBACK must be recognised even while the
    # transaction is in the aborted state.
    statement = parse_statement(sql)

    if isinstance(statement, ast.Begin):
        return begin(session)
    if isinstance(statement, ast.Commit):
        return commit(session)
    if isinstance(statement, ast.Rollback):
        return rollback(session)
    if isinstance(statement, ast.SetPolicy):
        return set_policy(session, statement)

    if session.in_transaction and session.tx_failed:
        raise InFailedSqlTransactionError(
            "Current transaction is aborted; only COMMIT or ROLLBACK is allowed"
        )

    try:
        result = _execute_statement(session, statement)
    except Exception:
        if session.in_transaction:
            session.tx_failed = True
        raise
    return result


def _execute_statement(session: Session, statement) -> Any:
    if isinstance(statement, ast.CreateTable):
        return _create_table(session, statement)
    if isinstance(statement, ast.DropTable):
        return _drop_table(session, statement)
    if isinstance(statement, ast.Insert):
        return _insert(session, statement)
    if isinstance(statement, ast.Update):
        return _update(session, statement)
    if isinstance(statement, ast.Delete):
        return _delete(session, statement)
    if isinstance(statement, ast.Select):
        return _select(session, statement)
    raise SqlSyntaxError(f"Unsupported statement {type(statement).__name__}")


# -----------------------------------------------------------------
# Resolution
# -----------------------------------------------------------------

def resolve(session: Session, name: str) -> Optional[Table]:
    """Resolve a relation name at statement time.

    The session's temporary namespace is searched first; a temporary table
    shadows a persistent table of the same name.  Resolution is deliberately
    *not* cached: after a DROP (or a rollback that removed a temporary
    definition) the persistent table is visible again immediately.
    """
    temp = session.temp.get(name)
    if temp is not None:
        return temp
    return session.storage.get(name)


def _require_relation(session: Session, name: str) -> Table:
    table = resolve(session, name)
    if table is None:
        raise TableNotFoundError(f"No relation named {name!r}")
    return table


# -----------------------------------------------------------------
# Transaction control
# -----------------------------------------------------------------

def begin(session: Session):
    if session.in_transaction:
        raise TransactionStateError("A transaction is already in progress")
    session.in_transaction = True
    session.tx_failed = False
    session.snapshot = session.temp.snapshot()
    return {"command": "BEGIN"}


def commit(session: Session):
    if not session.in_transaction:
        raise TransactionStateError("No transaction is in progress")
    if session.tx_failed:
        # Like PostgreSQL: COMMIT of an aborted transaction rolls back.
        result = rollback(session)
        result["command"] = "COMMIT"
        result["rolled_back"] = True
        return result

    cleared = session.temp.apply_commit(session.policy == DELETE_ON_COMMIT)
    invalidated = _invalidate_live_cursors(session)
    session.snapshot = None
    session.in_transaction = False
    return {
        "command": "COMMIT",
        "policy": session.policy,
        "cleared_tables": [t.name for t in cleared],
        "invalidated_cursors": invalidated,
    }


def rollback(session: Session):
    if not session.in_transaction:
        raise TransactionStateError("No transaction is in progress")
    if session.snapshot is not None:
        session.temp.restore(session.snapshot)
    session.snapshot = None
    session.in_transaction = False
    session.tx_failed = False
    return {"command": "ROLLBACK"}


def set_policy(session: Session, statement: ast.SetPolicy):
    session.policy = normalise_policy(statement.policy)
    return {"command": "SET_TEMP_TABLE_POLICY", "policy": session.policy}


def _invalidate_live_cursors(session: Session) -> List[dict]:
    """Report cursors that can no longer be advanced after this COMMIT."""
    out = []
    for cursor in session.cursors:
        reason = cursor._live_invalid_reason()
        if reason is not None:
            out.append(
                {
                    "cursor_id": cursor.cursor_id,
                    "table": cursor.source_table_name,
                    "reason": reason,
                }
            )
    return out


# -----------------------------------------------------------------
# DDL
# -----------------------------------------------------------------

def _create_table(session: Session, statement: ast.CreateTable):
    if statement.on_commit is not None and not statement.temporary:
        raise SqlSyntaxError("ON COMMIT only applies to temporary tables")
    if statement.temporary:
        existing = session.temp.get(statement.name)
        if existing is not None:
            if statement.if_not_exists:
                return {"command": "CREATE_TABLE", "table": existing.name,
                        "temporary": True, "created": False}
            raise DuplicateTableError(
                f"Temporary table {statement.name!r} already exists in this session"
            )
        table = make_table(
            statement.name,
            statement.columns,
            True,
            session.session_id,
            statement.on_commit,
        )
        session.temp.create(table)
        return {"command": "CREATE_TABLE", "table": table.name,
                "temporary": True, "created": True}

    # Persistent namespace is independent: a temp table of the same name does
    # not block creating (or later resolving) the persistent one.
    if session.storage.get(statement.name) is not None:
        if statement.if_not_exists:
            return {"command": "CREATE_TABLE", "table": statement.name,
                    "temporary": False, "created": False}
        raise DuplicateTableError(f"Table {statement.name!r} already exists")
    table = make_table(statement.name, statement.columns, False, None, None)
    session.storage.put(table)
    return {"command": "CREATE_TABLE", "table": table.name,
            "temporary": False, "created": True}


def _drop_table(session: Session, statement: ast.DropTable):
    temp = session.temp.get(statement.name)
    if temp is not None:
        session.temp.drop(statement.name)
        return {"command": "DROP_TABLE", "table": temp.name,
                "temporary": True, "dropped": True}
    persistent = session.storage.drop(statement.name)
    if persistent is not None:
        return {"command": "DROP_TABLE", "table": persistent.name,
                "temporary": False, "dropped": True}
    if statement.if_exists:
        return {"command": "DROP_TABLE", "table": statement.name, "dropped": False}
    raise TableNotFoundError(f"No relation named {statement.name!r}")


# -----------------------------------------------------------------
# DML
# -----------------------------------------------------------------

def _insert(session: Session, statement: ast.Insert):
    table = _require_relation(session, statement.table)
    if statement.default_values:
        if statement.columns:
            raise SqlSyntaxError("DEFAULT VALUES cannot take a column list")
        rows: List[List[Any]] = [[None] * len(table.columns)]
    else:
        rows = _insert_values(table, statement.columns, statement.rows)
    table.rows.extend(rows)
    return {"command": "INSERT", "table": table.name, "rows": len(rows)}


def _insert_values(table: Table, columns: Optional[List[str]], values: List[List[ast.Expr]]) -> List[List[Any]]:
    if not values:
        raise SqlSyntaxError("INSERT requires at least one VALUES row")
    if columns is None:
        targets = list(range(len(table.columns)))
    else:
        targets = [_column_index(table, name) for name in columns]
        if len(set(targets)) != len(targets):
            raise DuplicateColumnError("INSERT column list repeats a column")
    rows = []
    for exprs in values:
        literals = [_literal(expr) for expr in exprs]
        if len(literals) != len(targets):
            raise SqlError(
                f"INSERT has {len(literals)} value(s) for {len(targets)} column(s)"
            )
        row: List[Any] = [None] * len(table.columns)
        for idx, value in zip(targets, literals):
            row[idx] = coerce(value, table.types[idx], table.columns[idx])
        rows.append(row)
    return rows


def _literal(expr: ast.Expr) -> Any:
    if isinstance(expr, ast.Literal):
        return expr.value
    if (
        isinstance(expr, ast.UnaryOp)
        and expr.op in {"+", "-"}
        and isinstance(expr.operand, ast.Literal)
        and isinstance(expr.operand.value, (int, float))
        and not isinstance(expr.operand.value, bool)
    ):
        return -expr.operand.value if expr.op == "-" else expr.operand.value
    raise TypeMismatchError("INSERT values must be literals")


def _update(session: Session, statement: ast.Update):
    table = _require_relation(session, statement.table)
    targets = [_column_index(table, name) for name, _ in statement.assignments]
    if len(set(targets)) != len(targets):
        raise DuplicateColumnError("UPDATE assigns the same column twice")

    old_rows = table.rows
    new_rows = [list(row) for row in old_rows]
    matched = 0
    for i, row in enumerate(old_rows):
        ctx = {col.lower(): row[j] for j, col in enumerate(table.columns)}
        if statement.where is not None and not truthy(eval_expr(statement.where, ctx)):
            continue
        matched += 1
        for (col_name, expr), idx in zip(statement.assignments, targets):
            value = _literal(expr) if isinstance(expr, ast.Literal) else eval_expr(expr, ctx)
            new_rows[i][idx] = coerce(value, table.types[idx], table.columns[idx])
    table.rows = new_rows
    return {"command": "UPDATE", "table": table.name, "rows": matched}


def _delete(session: Session, statement: ast.Delete):
    table = _require_relation(session, statement.table)
    kept: List[List[Any]] = []
    removed = 0
    for row in table.rows:
        ctx = {col.lower(): row[j] for j, col in enumerate(table.columns)}
        if statement.where is not None and not truthy(eval_expr(statement.where, ctx)):
            kept.append(row)
            continue
        removed += 1
    table.rows = kept
    return {"command": "DELETE", "table": table.name, "rows": removed}


def _column_index(table: Table, name: str) -> int:
    try:
        return table.column_index(name)
    except KeyError:
        raise ColumnNotFoundError(
            f"No column named {name!r} in table {table.name!r}"
        ) from None


# -----------------------------------------------------------------
# SELECT
# -----------------------------------------------------------------

def _select(session: Session, statement: ast.Select) -> "Cursor":
    if statement.source is None:
        return _select_without_from(session, statement)
    table = _require_relation(session, statement.source.name)
    qualifier = statement.source.alias or statement.source.name

    index = {col.lower(): j for j, col in enumerate(table.columns)}
    columns = _output_columns(table, statement.items, qualifier)

    # Statement snapshot: statements iterate a private copy, so later writes
    # (including a COMMIT-time clear) do not rewrite the rows being read.
    snapshot = [list(row) for row in table.rows]
    out: List[Row] = []
    for raw in snapshot:
        ctx = {name: raw[j] for name, j in index.items()}
        if statement.where is not None and not truthy(
            eval_expr(statement.where, ctx, qualifier)
        ):
            continue
        out.append(_project(statement.items, table, raw, ctx, qualifier))

    if statement.order_by:
        for expr, descending in reversed(statement.order_by):
            out.sort(key=lambda row, e=expr: _order_key(e, row), reverse=descending)

    total = len(out)
    if statement.offset:
        out = out[statement.offset:]
    if statement.limit is not None:
        out = out[: statement.limit]

    cursor = Cursor(
        session,
        out,
        columns,
        table=table,
        live=statement.for_read,
    )
    cursor.total_rows = total
    return cursor


def _select_without_from(session: Session, statement: ast.Select) -> "Cursor":
    values: List[Any] = []
    columns: List[Tuple[str, str]] = []
    seen: List[str] = []
    for item in statement.items:
        if item.star is not None:
            raise SqlSyntaxError("SELECT * requires a FROM clause")
        name = item.alias or _expr_name(item.expr)
        key = name.lower()
        if key in seen:
            raise DuplicateColumnError(f"Duplicate output column {name!r}")
        seen.append(key)
        values.append(eval_expr(item.expr, {}))
        columns.append((name, _expr_type(item.expr, None)))
    row = Row(values, [c for c, _ in columns])
    return Cursor(session, [row], columns, table=None, live=False)


def _output_columns(
    table: Table, items: List[ast.SelectItem], qualifier: str
) -> List[Tuple[str, str]]:
    columns: List[Tuple[str, str]] = []
    seen: List[str] = []
    for item in items:
        if item.star is not None:
            if item.star.qualifier is not None and (
                item.star.qualifier.upper() != qualifier.upper()
            ):
                raise ColumnNotFoundError(
                    f"Unknown table qualifier {item.star.qualifier!r}"
                )
            for name, typ in zip(table.columns, table.types):
                if name.lower() in seen:
                    raise DuplicateColumnError(f"Duplicate output column {name!r}")
                seen.append(name.lower())
                columns.append((name, typ))
            continue
        name = item.alias or _expr_name(item.expr)
        if name.lower() in seen:
            raise DuplicateColumnError(f"Duplicate output column {name!r}")
        seen.append(name.lower())
        columns.append((name, _expr_type(item.expr, table)))
    return columns


def _expr_name(expr: ast.Expr) -> str:
    if isinstance(expr, ast.ColumnRef):
        return expr.column
    return "expr"


def _expr_type(expr: ast.Expr, table: Optional[Table]) -> str:
    if isinstance(expr, ast.Literal):
        value = expr.value
        if isinstance(value, bool):
            return "BOOL"
        if isinstance(value, int):
            return "INT"
        if isinstance(value, float):
            return "REAL"
        if isinstance(value, str):
            return "TEXT"
        return "ANY"
    if isinstance(expr, ast.ColumnRef):
        if table is None:
            return "ANY"
        idx = _column_index(table, expr.column)
        return table.types[idx]
    if isinstance(expr, ast.IsNull):
        return "BOOL"
    if isinstance(expr, ast.UnaryOp) and expr.op == "NOT":
        return "BOOL"
    if isinstance(expr, ast.BinaryOp):
        if expr.op.upper() in {"AND", "OR"} or expr.op in {"=", "!=", "<", "<=", ">", ">="}:
            return "BOOL"
        left = _expr_type(expr.left, table)
        right = _expr_type(expr.right, table)
        if "REAL" in {left, right}:
            return "REAL"
        if left in {"INT", "REAL"} and right in {"INT", "REAL"}:
            return "INT"
        return "ANY"
    return "ANY"


def _project(
    items: List[ast.SelectItem],
    table: Table,
    raw: Sequence[Any],
    ctx: dict,
    qualifier: str,
) -> "Row":
    values: List[Any] = []
    names: List[str] = []
    for item in items:
        if item.star is not None:
            values.extend(raw)
            names.extend(table.columns)
            continue
        values.append(eval_expr(item.expr, ctx, qualifier))
        names.append(item.alias or _expr_name(item.expr))
    return Row(values, names)


class Row:
    """An immutable result row with named columns."""

    __slots__ = ("values", "columns")

    def __init__(self, values: Sequence[Any], columns: Sequence[str]):
        self.values = tuple(values)
        self.columns = tuple(columns)

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self.values[key]
        for name, value in zip(self.columns, self.values):
            if name.upper() == str(key).upper():
                return value
        raise ColumnNotFoundError(f"No column named {key!r} in result row")

    def __iter__(self):
        return iter(self.values)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Row({dict(zip(self.columns, self.values))!r})"


def _order_key(expr: ast.Expr, row: Row) -> tuple:
    if isinstance(expr, ast.ColumnRef) and expr.qualifier is None:
        for name, value in zip(row.columns, row.values):
            if name.upper() == expr.column.upper():
                return sort_key(value)
    ctx = {name.lower(): value for name, value in zip(row.columns, row.values)}
    return sort_key(eval_expr(expr, ctx))


# -----------------------------------------------------------------
# Cursor
# -----------------------------------------------------------------

class Cursor:
    """A statement result being iterated row by row.

    Rows come from a private snapshot taken when the statement starts, so a
    row that has already been produced is never rewritten by later writes.

    A cursor created with ``FOR READ`` is additionally *live*: it is tied to
    the temporary table's generation, and if that table is cleared by a
    ``COMMIT`` (or dropped / redefined) before the cursor is exhausted, the
    next advance raises :class:`TempTableClearedError`.  This is how a
    statement that is still iterating observes the commit-time policy.
    """

    _counter = 0

    def __init__(
        self,
        session: Session,
        rows: Sequence[Row],
        columns: List[Tuple[str, str]],
        table: Optional[Table],
        live: bool,
    ):
        Cursor._counter += 1
        self.cursor_id = Cursor._counter
        self._session = session
        self._rows = list(rows)
        self._columns = list(columns)
        self._pos = 0
        self._closed = False
        self._table = table
        self._live = live and table is not None and table.temporary
        self._epoch = table.clear_epoch if table is not None else 0
        self.total_rows: Optional[int] = None
        session.cursors.append(self)

    @property
    def column_names(self) -> List[str]:
        return [name for name, _ in self._columns]

    @property
    def column_types(self) -> List[str]:
        return [typ for _, typ in self._columns]

    @property
    def source_table_name(self) -> Optional[str]:
        return self._table.name if self._table is not None else None

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def rows_read(self) -> int:
        return self._pos

    @property
    def exhausted(self) -> bool:
        return self._pos >= len(self._rows)

    def __iter__(self) -> "Cursor":
        return self

    def __next__(self) -> Row:
        return self.next_row()

    def fetchone(self) -> Optional[Row]:
        return self.next_row()

    def next_row(self) -> Row:
        if self._closed:
            raise CursorClosedError(f"Cursor {self.cursor_id} is closed")
        reason = self._live_invalid_reason()
        if reason is not None:
            raise TempTableClearedError(
                f"Cursor {self.cursor_id} on {self._table.name!r}: {reason}"
            )
        if self._pos >= len(self._rows):
            raise StopIteration
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetch(self, count: Optional[int] = None) -> List[Row]:
        if count is None:
            count = len(self._rows) - self._pos
        out: List[Row] = []
        for _ in range(count):
            try:
                out.append(self.next_row())
            except StopIteration:
                break
        return out

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._session.cursors.remove(self)
        except ValueError:
            pass

    def _live_invalid_reason(self) -> Optional[str]:
        if not self._live or self._pos >= len(self._rows):
            return None
        if self._table.clear_epoch != self._epoch:
            return "temporary table was cleared by COMMIT"
        if self._session.temp.get(self._table.name) is not self._table:
            return "temporary table was dropped or redefined"
        return None

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Cursor #{self.cursor_id} {self._pos}/{len(self._rows)}>"


def close_open_cursors(session: Session) -> None:
    for cursor in list(session.cursors):
        cursor.close()
