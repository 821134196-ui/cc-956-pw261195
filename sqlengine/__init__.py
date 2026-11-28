"""Minimal in-memory SQL session engine with session-scoped temporary tables."""

from .engine import Engine
from .session import ConnectionPool, Session
from .errors import (
    ColumnNotFoundError,
    CursorClosedError,
    CursorInvalidatedError,
    DuplicateColumnError,
    DuplicateTableError,
    InFailedSqlTransactionError,
    PoolExhaustedError,
    SessionClosedError,
    SqlError,
    SqlSyntaxError,
    TableNotFoundError,
    TempPolicyError,
    TempTableClearedError,
    TransactionStateError,
    TypeMismatchError,
)

__all__ = [
    "Engine",
    "ConnectionPool",
    "Session",
    "SqlError",
    "SqlSyntaxError",
    "TableNotFoundError",
    "DuplicateTableError",
    "ColumnNotFoundError",
    "DuplicateColumnError",
    "TypeMismatchError",
    "TempPolicyError",
    "TransactionStateError",
    "InFailedSqlTransactionError",
    "PoolExhaustedError",
    "SessionClosedError",
    "CursorClosedError",
    "CursorInvalidatedError",
    "TempTableClearedError",
]
