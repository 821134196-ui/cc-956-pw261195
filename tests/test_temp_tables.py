"""Behavioural tests for session-local temporary tables.

The tests target the object-visibility contract rather than line coverage:

* two sessions may hold same-named temporary tables and also reach the
  persistent relation of that name;
* a pooled connection never carries one session's temporary data into the
  next checkout;
* ``COMMIT`` either preserves or clears temporary rows, and name resolution
  after ``ROLLBACK`` follows the restored namespace;
* a statement still being iterated when the session disconnects is closed
  rather than leaking across the pool boundary.
"""

from __future__ import annotations

import pytest

from sqlengine import (
    CursorClosedError,
    DuplicateTableError,
    Engine,
    PoolExhaustedError,
    SessionClosedError,
    SqlSyntaxError,
    TableNotFoundError,
    TempPolicyError,
    TempTableClearedError,
    TransactionStateError,
)

PRESERVE = "PRESERVE_ON_COMMIT"
DELETE = "DELETE_ON_COMMIT"


@pytest.fixture()
def engine():
    engine = Engine(pool_size=2)
    yield engine
    engine.close()


def rows(cursor):
    return [r.values for r in cursor.fetch()]


# ---------------------------------------------------------------------------
# Name resolution and session isolation
# ---------------------------------------------------------------------------

def test_two_sessions_create_same_named_temp_tables_independently(engine):
    a = engine.session("a")
    b = engine.session("b")

    a.execute("CREATE TEMPORARY TABLE t (id INT, label TEXT)")
    a.execute("INSERT INTO t VALUES (1, 'from-a')")

    b.execute("CREATE TEMPORARY TABLE t (id INT)")
    b.execute("INSERT INTO t VALUES (2)")

    assert rows(a.execute("SELECT * FROM t")) == [(1, "from-a")]
    assert rows(b.execute("SELECT * FROM t")) == [(2,)]
    # Neither temporary table entered the shared persistent catalogue.
    assert engine.storage.get("t") is None

    a.disconnect()
    b.disconnect()


def test_temp_shadowing_and_fallback_to_persistent(engine):
    setup = engine.session("setup")
    setup.execute("CREATE TABLE t (v TEXT)")
    setup.execute("INSERT INTO t VALUES ('persistent')")
    setup.disconnect()

    a = engine.session("a")
    a.execute("CREATE TEMPORARY TABLE t (v TEXT)")
    a.execute("INSERT INTO t VALUES ('temporary')")

    b = engine.session("b")
    # B has no temp table, so it resolves the persistent relation.
    assert rows(b.execute("SELECT * FROM t")) == [("persistent",)]
    # A resolves its own temp table first.
    assert rows(a.execute("SELECT * FROM t")) == [("temporary",)]

    # Dropping A's temp table exposes the persistent relation again, without
    # touching it.
    a.execute("DROP TABLE t")
    assert rows(a.execute("SELECT * FROM t")) == [("persistent",)]
    assert engine.storage.get("t").row_count() == 1

    a.disconnect()
    b.disconnect()


def test_same_named_persistent_and_temp_can_coexist(engine):
    setup = engine.session("setup")
    setup.execute("CREATE TABLE dual (id INT)")
    setup.execute("INSERT INTO dual VALUES (100)")
    setup.disconnect()

    a = engine.session("a")
    # The persistent name already exists; a temp definition of the same name
    # is legal in this session and shadows it.
    a.execute("CREATE TEMPORARY TABLE dual (id INT)")
    a.execute("INSERT INTO dual VALUES (1)")
    assert rows(a.execute("SELECT * FROM dual")) == [(1,)]

    b = engine.session("b")
    assert rows(b.execute("SELECT * FROM dual")) == [(100,)]

    a.execute("DROP TABLE dual")  # drops the temp one only
    assert rows(a.execute("SELECT * FROM dual")) == [(100,)]
    # The persistent row was never touched by the temp-table DML.
    assert engine.storage.get("dual").rows == [[100]]
    a.disconnect()
    b.disconnect()


# ---------------------------------------------------------------------------
# Rollback and post-rollback name resolution
# ---------------------------------------------------------------------------

def test_rollback_restores_dropped_temp_table_and_rows(engine):
    a = engine.session("a")
    a.execute("CREATE TEMPORARY TABLE cache (id INT, label TEXT)")
    a.execute("INSERT INTO cache VALUES (1, 'kept')")

    a.execute("BEGIN")
    a.execute("UPDATE cache SET label = 'modified' WHERE id = 1")
    a.execute("DROP TABLE cache")
    with pytest.raises(TableNotFoundError):
        a.execute("SELECT * FROM cache")
    a.execute("ROLLBACK")

    # Name resolution finds the restored definition with its old rows.
    assert rows(a.execute("SELECT * FROM cache")) == [(1, "kept")]
    a.disconnect()


def test_rollback_of_temp_create_falls_back_to_persistent_name(engine):
    a = engine.session("a")
    a.execute("CREATE TABLE t (v TEXT)")
    a.execute("INSERT INTO t VALUES ('persistent')")

    a.execute("BEGIN")
    a.execute("CREATE TEMPORARY TABLE t (v TEXT)")
    a.execute("INSERT INTO t VALUES ('temporary')")
    assert rows(a.execute("SELECT * FROM t")) == [("temporary",)]
    a.execute("ROLLBACK")

    # The temp definition vanished in the rollback; the same name now
    # resolves to the persistent table again.
    assert rows(a.execute("SELECT * FROM t")) == [("persistent",)]
    a.disconnect()


def test_rollback_of_inserts_into_temp_table(engine):
    a = engine.session("a")
    a.execute("CREATE TEMPORARY TABLE scratch (id INT)")
    a.execute("INSERT INTO scratch VALUES (1)")

    a.execute("BEGIN")
    a.execute("INSERT INTO scratch VALUES (2), (3)")
    assert rows(a.execute("SELECT * FROM scratch")) == [(1,), (2,), (3,)]
    a.execute("ROLLBACK")
    assert rows(a.execute("SELECT * FROM scratch")) == [(1,)]
    a.disconnect()


def test_statements_after_rollback_see_fresh_names(engine):
    a = engine.session("a")
    a.execute("BEGIN")
    a.execute("CREATE TEMPORARY TABLE ephemeral (id INT)")
    a.execute("INSERT INTO ephemeral VALUES (1)")
    a.execute("ROLLBACK")
    with pytest.raises(TableNotFoundError):
        a.execute("SELECT * FROM ephemeral")
    # Recreating the same name afterwards is not a duplicate error.
    a.execute("CREATE TEMPORARY TABLE ephemeral (id INT)")
    a.execute("INSERT INTO ephemeral VALUES (2)")
    assert rows(a.execute("SELECT * FROM ephemeral")) == [(2,)]
    a.disconnect()


# ---------------------------------------------------------------------------
# Commit-time policy
# ---------------------------------------------------------------------------

def test_preserve_policy_keeps_temp_rows_across_commit(engine):
    a = engine.session("a")
    a.execute(f"SET TEMP_TABLE_POLICY {PRESERVE}")
    a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    a.execute("INSERT INTO tmp VALUES (1)")

    a.execute("BEGIN")
    a.execute("INSERT INTO tmp VALUES (2)")
    a.execute("COMMIT")

    assert rows(a.execute("SELECT * FROM tmp")) == [(1,), (2,)]
    a.disconnect()


def test_delete_policy_clears_temp_rows_at_commit(engine):
    a = engine.session("a")
    a.execute(f"SET TEMP_TABLE_POLICY {DELETE}")
    a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    a.execute("INSERT INTO tmp VALUES (1)")

    a.execute("BEGIN")
    a.execute("INSERT INTO tmp VALUES (2)")
    result = a.execute("COMMIT")

    assert result["cleared_tables"] == ["tmp"]
    # Definition survives; rows do not.
    assert rows(a.execute("SELECT * FROM tmp")) == []
    a.execute("INSERT INTO tmp VALUES (3)")
    assert rows(a.execute("SELECT * FROM tmp")) == [(3,)]
    a.disconnect()


def test_delete_policy_leaves_persistent_rows_alone(engine):
    a = engine.session("a")
    a.execute(f"SET TEMP_TABLE_POLICY {DELETE}")
    a.execute("CREATE TABLE durable (id INT)")
    a.execute("CREATE TEMPORARY TABLE volatile (id INT)")
    a.execute("INSERT INTO durable VALUES (1)")
    a.execute("INSERT INTO volatile VALUES (2)")

    a.execute("BEGIN")
    a.execute("INSERT INTO volatile VALUES (3)")
    a.execute("COMMIT")

    assert rows(a.execute("SELECT * FROM durable")) == [(1,)]
    assert rows(a.execute("SELECT * FROM volatile")) == []
    a.disconnect()


def test_per_table_on_commit_overrides_session_default(engine):
    a = engine.session("a")
    a.execute(f"SET TEMP_TABLE_POLICY {PRESERVE}")
    a.execute("CREATE TEMPORARY TABLE keep (id INT) ON COMMIT PRESERVE ROWS")
    a.execute("CREATE TEMPORARY TABLE clear (id INT) ON COMMIT DELETE ROWS")
    a.execute("INSERT INTO keep VALUES (1)")
    a.execute("INSERT INTO clear VALUES (2)")

    a.execute("BEGIN")
    a.execute("COMMIT")

    assert rows(a.execute("SELECT * FROM keep")) == [(1,)]
    assert rows(a.execute("SELECT * FROM clear")) == []
    a.disconnect()


def test_policy_is_session_local(engine):
    a = engine.session("a")
    b = engine.session("b")
    a.execute(f"SET TEMP_TABLE_POLICY {DELETE}")
    b.execute(f"SET TEMP_TABLE_POLICY {PRESERVE}")
    assert a.policy == DELETE
    assert b.policy == PRESERVE
    a.disconnect()
    b.disconnect()


def test_unknown_policy_is_rejected(engine):
    a = engine.session("a")
    with pytest.raises(TempPolicyError):
        a.execute("SET TEMP_TABLE_POLICY EXPLODE")
    a.disconnect()


def test_commit_requires_a_transaction(engine):
    a = engine.session("a")
    with pytest.raises(TransactionStateError):
        a.execute("COMMIT")
    a.disconnect()


# ---------------------------------------------------------------------------
# Cursors: iteration, disconnection, commit-time clearing
# ---------------------------------------------------------------------------

def test_open_cursor_keeps_its_snapshot_after_writes(engine):
    a = engine.session("a")
    a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    a.execute("INSERT INTO tmp VALUES (1), (2)")
    cursor = a.execute("SELECT * FROM tmp")
    assert cursor.next_row().values == (1,)
    a.execute("DELETE FROM tmp WHERE id = 1")
    # Already-started statement reads its own snapshot.
    assert cursor.next_row().values == (2,)
    with pytest.raises(StopIteration):
        cursor.next_row()
    a.disconnect()


def test_for_read_cursor_sees_commit_time_clear(engine):
    a = engine.session("a")
    a.execute(f"SET TEMP_TABLE_POLICY {DELETE}")
    a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    a.execute("INSERT INTO tmp VALUES (1), (2)")

    cursor = a.execute("SELECT * FROM tmp FOR READ")
    assert cursor.next_row().values == (1,)

    a.execute("BEGIN")
    a.execute("COMMIT")  # clears tmp while the statement is still open

    with pytest.raises(TempTableClearedError):
        cursor.next_row()
    a.disconnect()


def test_for_read_cursor_errors_when_table_dropped_mid_iteration(engine):
    a = engine.session("a")
    a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    a.execute("INSERT INTO tmp VALUES (1), (2)")
    cursor = a.execute("SELECT * FROM tmp FOR READ")
    assert cursor.next_row().values == (1,)
    a.execute("DROP TABLE tmp")
    with pytest.raises(TempTableClearedError):
        cursor.next_row()
    a.disconnect()


def test_disconnect_closes_cursors_that_were_mid_iteration(engine):
    a = engine.session("a")
    a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    a.execute("INSERT INTO tmp VALUES (1), (2)")
    cursor = a.execute("SELECT * FROM tmp FOR READ")
    conn = a.connection
    assert cursor.next_row().values == (1,)

    a.disconnect()  # statement still iterating at disconnect time

    with pytest.raises(CursorClosedError):
        cursor.next_row()
    # The session's cursor registry was discarded with the session.
    assert a.cursors == []

    # Reusing the very same connection gives an unrelated session with no
    # trace of the old table or cursor.
    b = engine.session("b")
    assert b.connection is conn
    with pytest.raises(TableNotFoundError):
        b.execute("SELECT * FROM tmp")
    assert b.cursors == []
    b.disconnect()


def test_exhausted_cursor_is_not_invalidated_by_commit(engine):
    a = engine.session("a")
    a.execute(f"SET TEMP_TABLE_POLICY {DELETE}")
    a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    a.execute("INSERT INTO tmp VALUES (1)")
    cursor = a.execute("SELECT * FROM tmp FOR READ")
    assert cursor.next_row().values == (1,)
    assert cursor.fetch() == []
    # Nothing left to read, so a later clear is not an error.
    a.execute("BEGIN")
    a.execute("COMMIT")
    assert cursor.fetch() == []
    a.disconnect()


# ---------------------------------------------------------------------------
# Connection reuse
# ---------------------------------------------------------------------------

@pytest.fixture()
def single_engine():
    engine = Engine(pool_size=1)
    yield engine
    engine.close()


def test_no_temp_data_survives_connection_reuse(single_engine):
    a = single_engine.session("a")
    a.execute("CREATE TEMPORARY TABLE leaky (id INT)")
    a.execute("INSERT INTO leaky VALUES (7)")
    a.execute(f"SET TEMP_TABLE_POLICY {DELETE}")
    conn = a.connection
    a.disconnect()

    b = single_engine.session("b")
    assert b.connection is conn
    with pytest.raises(TableNotFoundError):
        b.execute("SELECT * FROM leaky")
    assert b.temp.all_tables() == []
    assert b.policy == PRESERVE  # policy reset too
    assert b.cursors == []
    b.disconnect()


def test_reuse_after_rollback_and_drop(single_engine):
    a = single_engine.session("a")
    a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    a.execute("INSERT INTO tmp VALUES (1)")
    a.disconnect()

    b = single_engine.session("b")
    assert b.connection is a.connection
    b.execute("CREATE TEMPORARY TABLE tmp (id INT)")  # no duplicate leftover
    b.execute("INSERT INTO tmp VALUES (2)")
    assert rows(b.execute("SELECT * FROM tmp")) == [(2,)]
    b.disconnect()


def test_disconnected_session_refuses_statements(single_engine):
    a = single_engine.session("a")
    a.disconnect()
    with pytest.raises(SessionClosedError):
        a.execute("SELECT 1")
    a.disconnect()  # idempotent


def test_pool_exhaustion_and_recovery(single_engine):
    a = single_engine.session("a")
    with pytest.raises(PoolExhaustedError):
        single_engine.session("b")
    conn = a.connection
    a.disconnect()
    b = single_engine.session("b")
    assert b.connection is conn
    b.disconnect()


def test_duplicate_temp_requires_if_not_exists(engine):
    a = engine.session("a")
    a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    with pytest.raises(DuplicateTableError):
        a.execute("CREATE TEMPORARY TABLE tmp (id INT)")
    result = a.execute("CREATE TEMPORARY TABLE IF NOT EXISTS tmp (id INT)")
    assert result["created"] is False
    a.disconnect()


def test_on_commit_clause_rejected_for_persistent_table(engine):
    a = engine.session("a")
    with pytest.raises(SqlSyntaxError):
        a.execute("CREATE TABLE p (id INT) ON COMMIT DELETE ROWS")
    a.disconnect()
