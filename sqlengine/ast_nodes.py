"""AST node types for the supported SQL subset."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple, Union


@dataclass(frozen=True)
class Literal:
    value: object


@dataclass(frozen=True)
class ColumnRef:
    column: str
    qualifier: Optional[str] = None


@dataclass(frozen=True)
class UnaryOp:
    op: str
    operand: "Expr"


@dataclass(frozen=True)
class BinaryOp:
    op: str
    left: "Expr"
    right: "Expr"


@dataclass(frozen=True)
class IsNull:
    operand: "Expr"
    negated: bool = False


Expr = Union[Literal, ColumnRef, UnaryOp, BinaryOp, IsNull]


@dataclass(frozen=True)
class Star:
    qualifier: Optional[str] = None


@dataclass
class SelectItem:
    expr: Optional[Expr]  # None for a star item
    star: Optional[Star] = None
    alias: Optional[str] = None


@dataclass
class TableRef:
    name: str
    alias: Optional[str] = None


@dataclass
class Select:
    items: List[SelectItem]
    source: Optional[TableRef]
    where: Optional[Expr] = None
    order_by: List[Tuple[Expr, bool]] = field(default_factory=list)
    limit: Optional[int] = None
    offset: Optional[int] = None
    for_read: bool = False

    @property
    def has_for_read(self) -> bool:
        return self.for_read


@dataclass
class ColumnDef:
    name: str
    type: str = "ANY"
    primary_key: bool = False


@dataclass
class CreateTable:
    name: str
    columns: List[ColumnDef]
    temporary: bool = False
    if_not_exists: bool = False
    on_commit: Optional[str] = None


@dataclass
class DropTable:
    name: str
    if_exists: bool = False


@dataclass
class Insert:
    table: str
    columns: Optional[List[str]]
    rows: List[List[Expr]]
    default_values: bool = False


@dataclass
class Update:
    table: str
    assignments: List[Tuple[str, Expr]]
    where: Optional[Expr] = None


@dataclass
class Delete:
    table: str
    where: Optional[Expr] = None


@dataclass
class SetPolicy:
    policy: str


Statement = Union[CreateTable, DropTable, Insert, Update, Delete, Select]


# Transaction control is handled directly by the session; these tags are used
# only in tests / diagnostics.
@dataclass
class Begin:
    pass


@dataclass
class Commit:
    pass


@dataclass
class Rollback:
    pass
