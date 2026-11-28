"""In-memory physical storage shared by all sessions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import ast_nodes as ast
from .errors import DuplicateColumnError, SqlSyntaxError


@dataclass
class Table:
    """Ordered rows with named, typed columns.

    A table never silently modifies itself: callers copy and replace the
    ``rows`` list so a running statement keeps iterating the snapshot it was
    created with.
    """

    name: str
    columns: List[str]
    types: List[str]
    rows: List[List[Any]] = field(default_factory=list)
    temporary: bool = False
    session_id: Optional[str] = None
    # Per-table override of the session's commit policy (None = use default).
    on_commit: Optional[str] = None
    # Incremented whenever a temporary table is cleared by COMMIT.  Live
    # statements capture the value and fail once it changes.
    clear_epoch: int = 0

    def column_index(self, name: str, quoted_match: bool = False) -> int:
        target = name if quoted_match else name.lower()
        for i, col in enumerate(self.columns):
            if (col if quoted_match else col.lower()) == target:
                return i
        raise KeyError(name)

    def column_type(self, name: str) -> str:
        idx = self.column_index(name)
        return self.types[idx]

    def copy(self) -> "Table":
        return Table(
            self.name,
            list(self.columns),
            list(self.types),
            [list(r) for r in self.rows],
            self.temporary,
            self.session_id,
            self.on_commit,
            self.clear_epoch,
        )

    def row_count(self) -> int:
        return len(self.rows)


class Storage:
    """The persistent catalogue.  Temporary tables live in sessions, never here."""

    def __init__(self) -> None:
        self.tables: Dict[str, Table] = {}

    def get(self, name: str) -> Optional[Table]:
        return self.tables.get(name.lower())

    def put(self, table: Table, replace: bool = False) -> None:
        key = table.name.lower()
        if not replace and key in self.tables:
            from .errors import DuplicateTableError

            raise DuplicateTableError(f"Table {table.name!r} already exists")
        self.tables[key] = table

    def drop(self, name: str) -> Optional[Table]:
        return self.tables.pop(name.lower(), None)

    def all_tables(self) -> List[Table]:
        return list(self.tables.values())


def make_table(
    name: str,
    columns: List[ast.ColumnDef],
    temporary: bool,
    session_id: Optional[str] = None,
    on_commit: Optional[str] = None,
) -> Table:
    if not columns:
        raise SqlSyntaxError(f"Table {name!r} must define at least one column")
    lowered = [c.name.lower() for c in columns]
    for col in lowered:
        if lowered.count(col) > 1:
            raise DuplicateColumnError(f"Duplicate column {col!r} in table {name!r}")

    def _normalise(t: str) -> str:
        t = t.upper()
        return {"INTEGER": "INT", "STRING": "TEXT", "FLOAT": "REAL", "BOOLEAN": "BOOL"}.get(t, t)

    types = [_normalise(c.type) for c in columns]
    return Table(
        name=name,
        columns=[c.name for c in columns],
        types=types,
        rows=[],
        temporary=temporary,
        session_id=session_id,
        on_commit=on_commit,
    )
