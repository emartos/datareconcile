"""Streaming CSV adapter."""

from __future__ import annotations

import codecs
import csv
from collections import Counter
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import TextIO

from datareconcile.adapters.base import AdapterError, DatasetAdapter, MalformedRowError, Row

__all__ = ["CsvAdapter", "MalformedRowPolicy"]


class MalformedRowPolicy(StrEnum):
    """What to do with a row whose field count does not match the header."""

    ERROR = "error"
    SKIP = "skip"


class CsvAdapter(DatasetAdapter):
    """Read a CSV file one row at a time.

    The header is read and validated when the adapter is created, so
    :attr:`columns` is available before iteration. Values are returned as
    strings exactly as written (no trimming, no null interpretation): that is
    the normalizer's job. Blank lines are ignored. Rows with too few or too
    many fields raise :class:`MalformedRowError` or are skipped and counted in
    :attr:`skipped_rows`, depending on ``on_malformed``.

    A UTF-8 byte order mark is stripped transparently when ``encoding`` is
    ``"utf-8"``, because spreadsheet exports often add one.
    """

    def __init__(
        self,
        path: Path,
        *,
        encoding: str = "utf-8",
        delimiter: str = ",",
        on_malformed: MalformedRowPolicy | str = MalformedRowPolicy.ERROR,
    ) -> None:
        if len(delimiter) != 1:
            raise AdapterError("delimiter must be a single character")
        try:
            codec = codecs.lookup(encoding).name
        except LookupError as exc:
            raise AdapterError(f"unknown encoding: {encoding!r}") from exc
        self._path = path
        self._policy = MalformedRowPolicy(on_malformed)
        self._delimiter = delimiter
        self.skipped_rows = 0
        # utf-8-sig decodes plain UTF-8 too, and drops a leading BOM if present.
        effective = "utf-8-sig" if codec == "utf-8" else encoding
        try:
            self._handle: TextIO = path.open("r", encoding=effective, newline="")
        except OSError as exc:
            raise AdapterError(f"cannot open CSV file {path}: {exc}") from exc
        try:
            self._reader = csv.reader(self._handle, delimiter=delimiter, strict=True)
            self._columns = self._read_header()
        except BaseException:
            self._handle.close()
            raise

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    @property
    def source_name(self) -> str:
        return str(self._path)

    def _read_header(self) -> tuple[str, ...]:
        try:
            header = next(self._reader, None)
        except (csv.Error, UnicodeDecodeError) as exc:
            raise AdapterError(f"{self._path}: cannot read CSV header: {exc}") from exc
        if header is None or not any(name.strip() for name in header):
            raise AdapterError(f"{self._path}: CSV file is empty or has no header")
        names = tuple(name.strip() for name in header)
        if any(not name for name in names):
            raise AdapterError(f"{self._path}: CSV header contains an empty column name")
        duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
        if duplicates:
            raise AdapterError(
                f"{self._path}: duplicate CSV header columns: {', '.join(duplicates)}"
            )
        return names

    def __iter__(self) -> Iterator[Row]:
        width = len(self._columns)
        while True:
            try:
                fields = next(self._reader)
            except StopIteration:
                return
            except (csv.Error, UnicodeDecodeError) as exc:
                raise MalformedRowError(str(exc), line=self._reader.line_num) from exc
            if not fields:
                continue
            if len(fields) != width:
                if self._policy is MalformedRowPolicy.SKIP:
                    self.skipped_rows += 1
                    continue
                raise MalformedRowError(
                    f"expected {width} fields, got {len(fields)}", line=self._reader.line_num
                )
            yield dict(zip(self._columns, fields, strict=True))

    def close(self) -> None:
        self._handle.close()
