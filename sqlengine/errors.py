"""Exception hierarchy for the mini SQL session engine."""


class SqlError(Exception):
    """Base class for every error raised by the engine."""


class SqlSyntaxError(SqlError):
    """The statement could not be parsed."""


class TableNotFoundError(SqlError):
    """A referenced relation does not exist in this session."""


class DuplicateTableError(SqlError):
    """A relation with this name already exists in the target namespace."""


class ColumnNotFoundError(SqlError):
    """A referenced column does not exist (or the qualifier is unknown)."""


class DuplicateColumnError(SqlError):
    """A relation would end up with two columns of the same name."""


class TypeMismatchError(SqlError):
    """A value cannot be stored in / compared with the target column type."""


class TempPolicyError(SqlError):
    """The requested temporary-table commit policy is not recognised."""


class TransactionStateError(SqlError):
    """A transaction control command conflicts with the current state."""


class InFailedSqlTransactionError(SqlError):
    """The current transaction is aborted; only COMMIT/ROLLBACK are accepted."""


class SessionClosedError(SqlError):
    """The session has been disconnected from its connection."""


class PoolExhaustedError(SqlError):
    """Every connection in the pool is currently checked out."""


class CursorClosedError(SqlError):
    """The cursor was closed locally and can no longer be advanced."""


class CursorInvalidatedError(SqlError):
    """The object a running statement reads was removed while it iterated."""


class TempTableClearedError(CursorInvalidatedError):
    """A temporary table was cleared by COMMIT while a statement was reading it."""
