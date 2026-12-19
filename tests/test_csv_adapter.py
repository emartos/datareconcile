from __future__ import annotations

import tracemalloc
from pathlib import Path

import pytest

from datareconcile.adapters import (
    AdapterError,
    CsvAdapter,
    MalformedRowError,
    MalformedRowPolicy,
)


def _write(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.write_text(text, encoding=encoding, newline="")
    return path


def test_reads_header_and_rows(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.csv", "id,name\r\n1,Ana\r\n2,Bo\r\n")
    with CsvAdapter(path) as adapter:
        assert adapter.columns == ("id", "name")
        assert list(adapter) == [{"id": "1", "name": "Ana"}, {"id": "2", "name": "Bo"}]


def test_values_are_returned_verbatim(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.csv", 'id,note\n1,"  padded  "\n2,\n3,N/A\n4,"a,b\nc"\n')
    with CsvAdapter(path) as adapter:
        notes = [row["note"] for row in adapter]
    assert notes == ["  padded  ", "", "N/A", "a,b\nc"]


def test_header_names_are_trimmed(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.csv", " id , name \n1,x\n")
    with CsvAdapter(path) as adapter:
        assert adapter.columns == ("id", "name")


def test_unicode_and_utf8_bom(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.csv", "id,city\n1,São Paulo\n2,Zürich\n", encoding="utf-8-sig")
    with CsvAdapter(path) as adapter:
        assert adapter.columns == ("id", "city")
        assert [r["city"] for r in adapter] == ["São Paulo", "Zürich"]


def test_explicit_utf8_sig_and_latin1(tmp_path: Path) -> None:
    bom = _write(tmp_path / "bom.csv", "id\n1\n", encoding="utf-8-sig")
    with CsvAdapter(bom, encoding="utf-8-sig") as adapter:
        assert adapter.columns == ("id",)
    latin = _write(tmp_path / "latin.csv", "id;name\n1;Peña\n", encoding="latin-1")
    with CsvAdapter(latin, encoding="latin-1", delimiter=";") as adapter:
        assert list(adapter) == [{"id": "1", "name": "Peña"}]


def test_invalid_utf8_raises_malformed_row(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_bytes(b"id,name\n1,ok\n2,\xff\xfe\n")
    # Depending on buffering the bad bytes surface while reading the header or a row.
    with pytest.raises(AdapterError), CsvAdapter(path) as adapter:
        list(adapter)


def test_blank_lines_are_ignored(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.csv", "id\n1\n\n2\n\n")
    with CsvAdapter(path) as adapter:
        assert [r["id"] for r in adapter] == ["1", "2"]


@pytest.mark.parametrize("text", ["", "\n", " , \n"])
def test_empty_file_or_header_is_rejected(tmp_path: Path, text: str) -> None:
    path = _write(tmp_path / "a.csv", text)
    with pytest.raises(AdapterError, match="empty or has no header"):
        CsvAdapter(path)


def test_header_only_yields_no_rows(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.csv", "id,name\n")
    with CsvAdapter(path) as adapter:
        assert adapter.columns == ("id", "name")
        assert list(adapter) == []


def test_duplicate_and_empty_header_columns(tmp_path: Path) -> None:
    with pytest.raises(AdapterError, match="duplicate CSV header columns: id"):
        CsvAdapter(_write(tmp_path / "a.csv", "id,name,id\n"))
    with pytest.raises(AdapterError, match="empty column name"):
        CsvAdapter(_write(tmp_path / "b.csv", "id,,name\n"))


def test_malformed_row_raises_with_line_number(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.csv", "id,name\n1,a\n2,b,extra\n")
    with CsvAdapter(path) as adapter:
        rows = iter(adapter)
        assert next(rows) == {"id": "1", "name": "a"}
        with pytest.raises(MalformedRowError, match="line 3: expected 2 fields, got 3") as info:
            next(rows)
    assert info.value.line == 3


def test_malformed_rows_can_be_skipped(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.csv", "id,name\n1,a\n2\n3,c,x\n4,d\n")
    with CsvAdapter(path, on_malformed=MalformedRowPolicy.SKIP) as adapter:
        assert [r["id"] for r in adapter] == ["1", "4"]
        assert adapter.skipped_rows == 2


def test_rejects_bad_options_and_missing_file(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.csv", "id\n")
    with pytest.raises(AdapterError, match="single character"):
        CsvAdapter(path, delimiter=";;")
    with pytest.raises(AdapterError, match="unknown encoding"):
        CsvAdapter(path, encoding="no-such-codec")
    with pytest.raises(AdapterError, match="cannot open CSV file"):
        CsvAdapter(tmp_path / "missing.csv")
    with pytest.raises(ValueError):
        CsvAdapter(path, on_malformed="ignore")


def test_close_is_idempotent(tmp_path: Path) -> None:
    adapter = CsvAdapter(_write(tmp_path / "a.csv", "id\n1\n"))
    adapter.close()
    adapter.close()


def test_streams_without_loading_the_file(tmp_path: Path) -> None:
    path = tmp_path / "big.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write("id,payload\n")
        for i in range(50_000):
            handle.write(f"{i},{'x' * 100}\n")
    tracemalloc.start()
    try:
        with CsvAdapter(path) as adapter:
            count = sum(1 for _ in adapter)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert count == 50_000
    # The file is about 5 MB; streaming must keep the peak far below that.
    assert peak < 1_000_000
