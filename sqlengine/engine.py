"""Engine factory tying a storage catalogue to a connection pool."""

from __future__ import annotations

from .session import ConnectionPool
from .storage import Storage


class Engine:
    def __init__(self, pool_size: int = 2):
        self.storage = Storage()
        self.pool = ConnectionPool(self, pool_size)

    def session(self, session_id: str | None = None):
        return self.pool.session(session_id)

    def close(self) -> None:
        self.pool.close_all()
