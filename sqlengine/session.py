"""Connection pool and logical sessions.

A connection carries no reusable SQL state of its own after release: each
checkout builds a genuinely fresh :class:`Session`, and the previous session's
temporary namespace, policy and cursors are discarded on disconnect.  That is
what stops the next session from inheriting the previous one's temporary
tables.
"""

from __future__ import annotations

import itertools
import threading
from typing import TYPE_CHECKING, Dict, List, Optional

from .errors import PoolExhaustedError
from .temp import PRESERVE_ON_COMMIT, TempNamespace

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .engine import Engine
    from .executor import Cursor


class Connection:
    """A physical, pooled connection slot."""

    def __init__(self, pool: "ConnectionPool", connection_id: int):
        self._pool = pool
        self.connection_id = connection_id
        self._session: Optional["Session"] = None

    @property
    def in_use(self) -> bool:
        return self._session is not None

    def _attach(self, session: "Session") -> None:
        if self._session is not None:
            raise RuntimeError("Connection is already checked out")
        self._session = session

    def _detach(self) -> None:
        self._session = None

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Connection #{self.connection_id} in_use={self.in_use}>"


class Session:
    """A logical SQL session over one pooled connection.

    All mutable state lives here rather than on the connection, so reusing a
    connection cannot leak it.
    """

    def __init__(self, engine: "Engine", connection: Connection, session_id: str):
        self.engine = engine
        self.storage = engine.storage
        self._pool = engine.pool
        self.connection = connection
        self.session_id = session_id
        self.closed = False

        # Temporary tables, their default commit policy, and txn state.
        self.temp = TempNamespace(session_id)
        self.policy = PRESERVE_ON_COMMIT
        self.in_transaction = False
        self.tx_failed = False
        self.snapshot: Optional[Dict] = None
        self.cursors: List["Cursor"] = []

    # -- API -----------------------------------------------------------
    def execute(self, sql: str):
        from .executor import execute_sql

        return execute_sql(self, sql)

    def execute_many(self, sqls: List[str]):
        return [self.execute(sql) for sql in sqls]

    def get(self, name: str) -> Optional["object"]:
        """Resolve a name the way a statement would (temp before persistent)."""
        from .executor import resolve

        return resolve(self, name)

    def disconnect(self) -> None:
        """Close the session and return its connection to the pool.

        The temporary namespace is dropped and any cursors are closed, so no
        state survives the checkout.  Disconnecting twice is a no-op.
        """
        if self.closed:
            return
        from .executor import close_open_cursors

        close_open_cursors(self)
        self.temp.reset()
        self.cursors = []
        self.policy = PRESERVE_ON_COMMIT
        self.in_transaction = False
        self.tx_failed = False
        self.snapshot = None
        self.closed = True
        self.connection._detach()
        self._pool._release(self.connection)

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.disconnect()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Session {self.session_id} conn={self.connection.connection_id}>"


class ConnectionPool:
    """Hands out pooled connections and a clean session per checkout."""

    def __init__(self, engine: "Engine", size: int = 2):
        if size < 1:
            raise ValueError("Pool size must be at least 1")
        self.engine = engine
        self.size = size
        self._lock = threading.RLock()
        self._connections: List[Connection] = [
            Connection(self, i + 1) for i in range(size)
        ]
        self._idle: List[Connection] = list(self._connections)
        self._session_ids = itertools.count(1)

    def session(self, session_id: Optional[str] = None) -> Session:
        with self._lock:
            if not self._idle:
                raise PoolExhaustedError(
                    f"No pooled connection available (pool size {self.size}); "
                    "disconnect a session first"
                )
            conn = self._idle.pop()
            sid = session_id or f"session-{next(self._session_ids)}"
            session = Session(self.engine, conn, sid)
            conn._attach(session)
            return session

    @property
    def idle_connections(self) -> List[Connection]:
        with self._lock:
            return list(self._idle)

    def _release(self, connection: Connection) -> None:
        with self._lock:
            connection._detach()
            self._idle.append(connection)

    def close_all(self) -> None:
        to_close = []
        with self._lock:
            for conn in self._connections:
                if conn.in_use and conn._session is not None:
                    to_close.append(conn._session)
        for session in to_close:
            session.disconnect()
