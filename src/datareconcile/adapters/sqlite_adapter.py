"""Streaming, read-only SQLite adapter."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from datareconcile.adapters.base import AdapterError, DatasetAdapter, RawValue, Row

__all__ = ["SqliteAdapter"]


def _quote_identifier(name: str) -> str:
    """Quote an identifier that is already known to exist in the schema."""
    return '"' + name.replace('"', '""') + '"'


class SqliteAdapter(DatasetAdapter):
    """Read one table of a SQLite database in batches.

    The database is opened with ``mode=ro``, so the adapter can never modify
    it and fails if the file does not exist instead of creating it. The table
    name is checked against ``sqlite_master`` with a bound parameter before it
    is used; only a name that exists is quoted into the ``SELECT``. Rows are
    fetched ``batch_size`` at a time with ``fetchmany`` and ordered by
    ``rowid`` when the table has one, which keeps output deterministic.
    """

    def __init__(self, path: Path, table: str, *, batch_size: int = 1000) -> None:
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise AdapterError("batch_size must be a positive integer")
        if not path.is_file():
            raise AdapterError(f"SQLite database not found: {path}")
        self._path = path
        self._batch_size = batch_size
        try:
            self._conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        except sqlite3.Error as exc:
            raise AdapterError(f"cannot open SQLite database {path}: {exc}") from exc
        try:
            self._table, has_rowid = self._resolve_table(table)
            self._columns = self._read_columns()
        except BaseException:
            self._conn.close()
            raise
        self._order_by = " ORDER BY rowid" if has_rowid else ""

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    @property
    def source_name(self) -> str:
        return f"{self._path}:{self._table}"

    @property
    def table(self) -> str:
        return self._table

    def _resolve_table(self, table: str) -> tuple[str, bool]:
        try:
            row = self._conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
                (table,),
            ).fetchone()
        except sqlite3.DatabaseError as exc:
            raise AdapterError(f"{self._path} is not a readable SQLite database: {exc}") from exc
        if row is None:
            raise AdapterError(f"table {table!r} does not exist in {self._path}")
        name, sql = row
        has_rowid = sql is not None and "WITHOUT ROWID" not in str(sql).upper()
        is_table = self._conn.execute(
            "SELECT type FROM sqlite_master WHERE name = ?", (name,)
        ).fetchone()[0]
        return str(name), has_rowid and is_table == "table"

    def _read_columns(self) -> tuple[str, ...]:
        cursor = self._conn.execute(
            "SELECT name FROM pragma_table_info(?) ORDER BY cid", (self._table,)
        )
        columns = tuple(str(r[0]) for r in cursor.fetchall())
        if not columns:
            raise AdapterError(f"table {self._table!r} in {self._path} has no columns")
        return columns

    def __iter__(self) -> Iterator[Row]:
        select_list = ", ".join(_quote_identifier(c) for c in self._columns)
        query = f"SELECT {select_list} FROM {_quote_identifier(self._table)}{self._order_by}"
        cursor = self._conn.execute(query)
        try:
            while True:
                batch: list[tuple[RawValue, ...]] = cursor.fetchmany(self._batch_size)
                if not batch:
                    return
                for values in batch:
                    yield dict(zip(self._columns, values, strict=True))
        finally:
            # A partially consumed iterator may be finalized after close().
            with contextlib.suppress(sqlite3.ProgrammingError):
                cursor.close()

    def close(self) -> None:
        self._conn.close()
