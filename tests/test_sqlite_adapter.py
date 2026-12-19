from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from datareconcile.adapters import AdapterError, SqliteAdapter, detect_format, open_dataset
from datareconcile.adapters.csv_adapter import CsvAdapter


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "data.db"
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("CREATE TABLE invoices (id TEXT PRIMARY KEY, amount TEXT, qty INTEGER)")
        conn.executemany(
            "INSERT INTO invoices VALUES (?, ?, ?)",
            [(f"INV-{i:03d}", f"{i}.50", i) for i in range(1, 26)],
        )
        conn.execute('CREATE TABLE "odd ""name""" (city TEXT)')
        conn.execute('INSERT INTO "odd ""name""" VALUES (\'Malmö\'), (NULL)')
        conn.execute("CREATE TABLE empty (a TEXT)")
    conn.close()
    return path


def test_reads_columns_and_rows(database: Path) -> None:
    with SqliteAdapter(database, "invoices") as adapter:
        assert adapter.columns == ("id", "amount", "qty")
        rows = list(adapter)
    assert len(rows) == 25
    assert rows[0] == {"id": "INV-001", "amount": "1.50", "qty": 1}
    assert rows[-1]["id"] == "INV-025"


@pytest.mark.parametrize("batch_size", [1, 7, 25, 1000])
def test_batch_size_does_not_change_output(database: Path, batch_size: int) -> None:
    with SqliteAdapter(database, "invoices", batch_size=batch_size) as adapter:
        ids = [row["id"] for row in adapter]
    assert ids == [f"INV-{i:03d}" for i in range(1, 26)]


def test_iteration_is_lazy(database: Path) -> None:
    with SqliteAdapter(database, "invoices", batch_size=2) as adapter:
        rows = iter(adapter)
        assert next(rows)["id"] == "INV-001"
        assert next(rows)["id"] == "INV-002"
        assert next(rows)["id"] == "INV-003"


def test_unicode_nulls_and_quoted_table_names(database: Path) -> None:
    with SqliteAdapter(database, 'odd "name"') as adapter:
        assert adapter.columns == ("city",)
        assert list(adapter) == [{"city": "Malmö"}, {"city": None}]


def test_empty_table(database: Path) -> None:
    with SqliteAdapter(database, "empty") as adapter:
        assert list(adapter) == []


@pytest.mark.parametrize(
    "table",
    ["missing", "invoices; DROP TABLE invoices", "INVOICES", "invoices --", "sqlite_master x"],
)
def test_rejects_unknown_tables_without_running_sql(database: Path, table: str) -> None:
    with pytest.raises(AdapterError, match="does not exist"):
        SqliteAdapter(database, table)
    with SqliteAdapter(database, "invoices") as adapter:
        assert sum(1 for _ in adapter) == 25


def test_connection_is_read_only(database: Path) -> None:
    with SqliteAdapter(database, "invoices") as adapter, pytest.raises(sqlite3.OperationalError):
        adapter._conn.execute("DELETE FROM invoices")


def test_missing_database_is_not_created(tmp_path: Path) -> None:
    path = tmp_path / "nope.db"
    with pytest.raises(AdapterError, match="not found"):
        SqliteAdapter(path, "t")
    assert not path.exists()


def test_not_a_database(tmp_path: Path) -> None:
    path = tmp_path / "fake.db"
    path.write_text("hello", encoding="utf-8")
    with pytest.raises(AdapterError, match="not a readable SQLite database"):
        SqliteAdapter(path, "t")


@pytest.mark.parametrize("batch_size", [0, -1, True])
def test_rejects_bad_batch_size(database: Path, batch_size: int) -> None:
    with pytest.raises(AdapterError, match="batch_size"):
        SqliteAdapter(database, "invoices", batch_size=batch_size)


def test_detect_format_and_open_dataset(database: Path, tmp_path: Path) -> None:
    disguised = tmp_path / "export.bin"
    disguised.write_bytes(database.read_bytes())
    csv_path = tmp_path / "a.csv"
    csv_path.write_text("id\n1\n", encoding="utf-8")
    assert detect_format(database) == "sqlite"
    assert detect_format(disguised) == "sqlite"
    assert detect_format(csv_path) == "csv"
    with open_dataset(csv_path) as adapter:
        assert isinstance(adapter, CsvAdapter)
    with open_dataset(disguised, table="invoices") as adapter:
        assert isinstance(adapter, SqliteAdapter)
    with pytest.raises(AdapterError, match="table name is required"):
        open_dataset(database)
    with pytest.raises(AdapterError, match="unsupported dataset format"):
        open_dataset(csv_path, dataset_format="parquet")
    unknown = tmp_path / "data.json"
    unknown.write_text("{}", encoding="utf-8")
    with pytest.raises(AdapterError, match="cannot detect"):
        detect_format(unknown)
    with pytest.raises(AdapterError, match="cannot open dataset"):
        detect_format(tmp_path / "missing.csv")
