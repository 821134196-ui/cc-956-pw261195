"""Per-session temporary-table state and the commit-time policy."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .errors import DuplicateTableError, TableNotFoundError, TempPolicyError
from .storage import Table

# Policy values, mirroring SQL's ON COMMIT PRESERVE/DELETE ROWS.
PRESERVE_ON_COMMIT = "PRESERVE_ON_COMMIT"
DELETE_ON_COMMIT = "DELETE_ON_COMMIT"

KNOWN_POLICIES = {
    "PERSIST": PRESERVE_ON_COMMIT,
    "PRESERVE": PRESERVE_ON_COMMIT,
    "PRESERVE_ON_COMMIT": PRESERVE_ON_COMMIT,
    "PRESERVE_ROWS": PRESERVE_ON_COMMIT,
    "DELETE": DELETE_ON_COMMIT,
    "DELETE_ROWS": DELETE_ON_COMMIT,
    "DELETE_ON_COMMIT": DELETE_ON_COMMIT,
    "CLEAR": DELETE_ON_COMMIT,
}


def normalise_policy(policy: str) -> str:
    try:
        return KNOWN_POLICIES[policy.upper()]
    except KeyError:
        raise TempPolicyError(
            f"Unknown temporary-table commit policy {policy!r}; expected "
            "PRESERVE_ON_COMMIT or DELETE_ON_COMMIT"
        ) from None


# Snapshot entry: (table object, copy of its rows, its clear epoch).
_Snapshot = Dict[str, Tuple[Table, List[List[Any]], int]]


class TempNamespace:
    """The temporary tables visible to exactly one session.

    Table objects are owned by the session and never shared with persistent
    storage.  The namespace can snapshot/restore its contents so that a
    ``ROLLBACK`` undoes both definition changes (CREATE/DROP) and row changes.
    """

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._tables: Dict[str, Table] = {}

    # -- resolution -----------------------------------------------------
    def get(self, name: str) -> Optional[Table]:
        return self._tables.get(name.lower())

    def has(self, name: str) -> bool:
        return name.lower() in self._tables

    def names(self) -> List[str]:
        return [t.name for t in self._tables.values()]

    def all_tables(self) -> List[Table]:
        return list(self._tables.values())

    # -- mutation -------------------------------------------------------
    def create(self, table: Table) -> Table:
        key = table.name.lower()
        if key in self._tables:
            raise DuplicateTableError(
                f"Temporary table {table.name!r} already exists in this session"
            )
        self._tables[key] = table
        return table

    def drop(self, name: str) -> Table:
        key = name.lower()
        table = self._tables.get(key)
        if table is None:
            raise TableNotFoundError(f"No temporary table named {name!r}")
        del self._tables[key]
        return table

    # -- rollback -------------------------------------------------------
    def snapshot(self) -> _Snapshot:
        return {
            name: (table, [list(row) for row in table.rows], table.clear_epoch)
            for name, table in self._tables.items()
        }

    def restore(self, snapshot: _Snapshot) -> None:
        """Restore the namespace to *snapshot*.

        Tables that still exist keep their object identity, so a cursor that
        was already iterating one is not disturbed by a rollback that does not
        change it.  Tables dropped during the transaction reappear under their
        original object; tables created during it disappear.
        """
        current = self._tables
        self._tables = {}
        for name, (table, rows, epoch) in snapshot.items():
            live = current.get(name)
            if live is not table:
                # Recreate: either the table was dropped, or a new table was
                # created under the same name during the transaction.
                table.clear_epoch = epoch
            table.rows = [list(row) for row in rows]
            self._tables[name] = table

    # -- commit ---------------------------------------------------------
    def apply_commit(self, default_delete: bool) -> List[Table]:
        """Clear rows per table policy; return the tables that lost rows.

        A per-table ``ON COMMIT`` clause overrides the session default.  Rows
        are cleared on the *same* ``Table`` object (bumping its epoch) so a
        live statement that captured that object observes the clearing.
        """
        cleared: List[Table] = []
        for table in self._tables.values():
            delete = default_delete
            if table.on_commit is not None:
                delete = table.on_commit == DELETE_ON_COMMIT
            if delete and table.rows:
                table.rows = []
                table.clear_epoch += 1
                cleared.append(table)
        return cleared

    def reset(self) -> None:
        self._tables.clear()
