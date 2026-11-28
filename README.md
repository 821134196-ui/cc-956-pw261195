# sqlengine — session-scoped temporary tables

A small in-memory SQL engine whose point is the visibility rules around
temporary tables. No dependencies; Python 3.11+.

## Model

```
Engine ─┬─ Storage             persistent relations, shared by every session
        └─ ConnectionPool ─┬─ Connection ── Session  (temp namespace, policy, cursors)
                           └─ Connection ── Session
```

* **Temporary tables live on the `Session`, never on `Storage`.**
  Two sessions can each create `t` with different schemas, insert different
  rows, and drop them without affecting each other. A session *can* also read
  a persistent table of the same name — its temporary definition shadows it,
  and dropping the temporary one makes the persistent relation visible again
  at the next statement.
* **Name resolution is per-statement, never cached.** After
  `DROP`/`ROLLBACK` the same name can resolve to a different object
  immediately.
* **A pooled connection carries no session state.** `Session.disconnect()`
  drops the temporary namespace, resets the policy to `PRESERVE_ON_COMMIT`,
  and closes cursors that are still mid-iteration. The next `session()`
  checkout over that connection starts empty.

## Commit policy

```
SET TEMP_TABLE_POLICY PRESERVE_ON_COMMIT   -- default
SET TEMP_TABLE_POLICY DELETE_ON_COMMIT
CREATE TEMPORARY TABLE t (...) ON COMMIT PRESERVE ROWS
CREATE TEMPORARY TABLE t (...) ON COMMIT DELETE ROWS   -- per-table override
```

`COMMIT` applies the policy to every temporary table: `DELETE` keeps the
definition and empties the rows; `PRESERVE` leaves both. Persistent tables are
never touched. An explicit `BEGIN` snapshots the temporary namespace, so
`ROLLBACK` restores dropped definitions and their rows, and removes tables
created inside the transaction.

## Statements and cursors

`SELECT` returns a `Cursor`; rows are pulled with `next_row()` / `fetch()` /
iteration. Two visibility behaviours are exercised by the tests:

* a plain `SELECT` iterates a private snapshot — writes issued after it starts
  do not change rows it will still return;
* `SELECT ... FOR READ` on a temporary table is **live**: if `COMMIT` clears
  that table (or it is dropped/redefined) before the cursor is exhausted, the
  next advance raises `TempTableClearedError`. An already-exhausted cursor is
  not affected. A cursor still open at `disconnect()` is closed and raises
  `CursorClosedError` if advanced.

## Supported SQL

`CREATE [TEMPORARY] TABLE ... (name type [PRIMARY KEY], ...) [IF NOT EXISTS]
[ON COMMIT ...]`, `DROP TABLE [IF EXISTS]`, `INSERT ... VALUES`,
`DEFAULT VALUES`, `UPDATE ... SET ... [WHERE]`, ``DELETE FROM ... [WHERE]``,
`SELECT` with `*`, expressions, `WHERE`, `ORDER BY`, `LIMIT`/`OFFSET`,
`FOR READ`, `BEGIN`, `COMMIT`, `ROLLBACK`, `SET TEMP_TABLE_POLICY`.

Column types: `INT`, `REAL`, `TEXT`, `BOOL`, `ANY`.

## Run

```
python -m pytest tests -q
```

## Deliberate scope

This is a session/visibility model, not a transactional database: `ROLLBACK`
undoes temporary-namespace changes, and writes to persistent tables are
applied immediately and are not rolled back.
