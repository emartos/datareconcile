"""Load and validate declarative schema mappings written in YAML.

The file format is described in docs/adr/001-declarative-schema-mapping.md.
Parsing is done in two stages:

1. YAML is read with a :class:`yaml.SafeLoader` subclass, so no arbitrary Python
   objects can be constructed. Unquoted floats (``0.01``) are not converted to
   ``float``; they are kept as markers that carry their position, so the
   loader can reject them with a precise message instead of silently
   introducing binary rounding error.
2. The resulting plain data is checked structurally (allowed keys, value
   shapes) with errors that name the offending path, and then handed to
   :meth:`SchemaMapping.from_dict`, which enforces the domain invariants.

Every failure is raised as :class:`MappingError`.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from datareconcile.models import ModelValidationError, SchemaMapping

__all__ = [
    "MAPPING_FORMAT_VERSION",
    "MappingError",
    "dump_mapping",
    "load_mapping",
    "parse_mapping",
]

MAPPING_FORMAT_VERSION = 1

_TOP_LEVEL_KEYS = frozenset(
    {"version", "name", "source_key", "target_key", "columns", "normalization", "tolerances"}
)
_REQUIRED_TOP_LEVEL_KEYS = ("name", "source_key", "target_key", "columns")
_COLUMN_KEYS = frozenset({"source", "target", "type", "nullable"})
_REQUIRED_COLUMN_KEYS = ("source", "target", "type")
_NORMALIZATION_KEYS = frozenset(
    {"trim_strings", "casefold_strings", "null_tokens", "decimal_places", "assume_timezone"}
)
_TOLERANCE_KEYS = frozenset({"column", "absolute", "relative"})


class MappingError(ValueError):
    """Raised when a mapping file cannot be parsed or is invalid."""

    def __init__(self, message: str, *, source: str | None = None) -> None:
        self.source = source
        super().__init__(f"{source}: {message}" if source else message)


@dataclass(frozen=True, slots=True)
class _UnquotedFloat:
    """Placeholder for a YAML float, kept so it can be reported, never used."""

    text: str
    line: int
    column: int


class _MappingLoader(yaml.SafeLoader):
    """Safe loader that refuses to turn YAML floats into Python floats."""


def _construct_float(loader: yaml.SafeLoader, node: yaml.Node) -> _UnquotedFloat:
    assert isinstance(node, yaml.ScalarNode)
    text = str(loader.construct_scalar(node))
    return _UnquotedFloat(text, node.start_mark.line + 1, node.start_mark.column + 1)


_MappingLoader.add_constructor("tag:yaml.org,2002:float", _construct_float)


def _path(parent: str, child: str | int) -> str:
    if isinstance(child, int):
        return f"{parent}[{child}]"
    return f"{parent}.{child}" if parent else child


def _check_no_floats(value: object, where: str) -> None:
    if isinstance(value, _UnquotedFloat):
        raise MappingError(
            f"{where or 'document'} (line {value.line}, column {value.column}): "
            f"unquoted number {value.text!r} would be read as a binary float; "
            f"write it as a quoted decimal string, e.g. '{value.text}'"
        )
    if isinstance(value, Mapping):
        for key, item in value.items():
            _check_no_floats(item, _path(where, str(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_no_floats(item, _path(where, index))


def _check_keys(
    data: Mapping[Any, object],
    allowed: frozenset[str],
    required: tuple[str, ...],
    where: str,
) -> None:
    label = where or "mapping"
    for key in data:
        if not isinstance(key, str):
            raise MappingError(f"{label}: keys must be strings, got {key!r}")
    unknown = sorted(set(data) - allowed)
    if unknown:
        hints = []
        for key in unknown:
            close = difflib.get_close_matches(key, sorted(allowed), n=1)
            hints.append(f"{key!r} (did you mean {close[0]!r}?)" if close else repr(key))
        raise MappingError(f"{label}: unknown key(s): {', '.join(hints)}")
    missing = [key for key in required if key not in data]
    if missing:
        raise MappingError(f"{label}: missing required key(s): {', '.join(missing)}")


def _expect_mapping(value: object, where: str) -> Mapping[Any, object]:
    if not isinstance(value, Mapping):
        raise MappingError(f"{where}: expected a mapping, got {type(value).__name__}")
    return value


def _expect_list(value: object, where: str) -> list[object]:
    if not isinstance(value, list):
        raise MappingError(f"{where}: expected a list, got {type(value).__name__}")
    return value


def _validate_structure(document: object) -> Mapping[str, object]:
    if document is None:
        raise MappingError("mapping document is empty")
    root = _expect_mapping(document, "mapping")
    _check_no_floats(root, "")
    _check_keys(root, _TOP_LEVEL_KEYS, _REQUIRED_TOP_LEVEL_KEYS, "")
    version = root.get("version", MAPPING_FORMAT_VERSION)
    if isinstance(version, bool) or version != MAPPING_FORMAT_VERSION:
        raise MappingError(
            f"version: unsupported mapping format version {version!r} "
            f"(expected {MAPPING_FORMAT_VERSION})"
        )
    columns = _expect_list(root["columns"], "columns")
    for index, column in enumerate(columns):
        where = _path("columns", index)
        _check_keys(_expect_mapping(column, where), _COLUMN_KEYS, _REQUIRED_COLUMN_KEYS, where)
    if "normalization" in root:
        normalization = _expect_mapping(root["normalization"], "normalization")
        _check_keys(normalization, _NORMALIZATION_KEYS, (), "normalization")
        if "null_tokens" in normalization:
            tokens = _expect_list(normalization["null_tokens"], "normalization.null_tokens")
            for index, token in enumerate(tokens):
                if not isinstance(token, str):
                    raise MappingError(
                        f"{_path('normalization.null_tokens', index)}: null tokens must be "
                        f"quoted strings, got {token!r} (YAML reads unquoted NULL as null)"
                    )
    for index, rule in enumerate(_expect_list(root.get("tolerances", []), "tolerances")):
        where = _path("tolerances", index)
        _check_keys(_expect_mapping(rule, where), _TOLERANCE_KEYS, ("column",), where)
    return {str(key): value for key, value in root.items() if key != "version"}


def parse_mapping(text: str, *, source: str | None = None) -> SchemaMapping:
    """Parse a mapping from YAML text. ``source`` labels error messages."""
    try:
        document = yaml.load(text, Loader=_MappingLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(exc, "problem", None) or str(exc)
        raise MappingError(f"invalid YAML{where}: {problem}", source=source) from exc
    try:
        data = _validate_structure(document)
        return SchemaMapping.from_dict(data)
    except MappingError as exc:
        raise MappingError(str(exc), source=source) from exc
    except ModelValidationError as exc:
        raise MappingError(f"invalid mapping: {exc}", source=source) from exc


def load_mapping(path: Path) -> SchemaMapping:
    """Read and parse a mapping file (UTF-8)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise MappingError(f"cannot read mapping file: {exc}", source=str(path)) from exc
    return parse_mapping(text, source=str(path))


def dump_mapping(mapping: SchemaMapping) -> str:
    """Render a mapping as YAML that :func:`parse_mapping` reads back unchanged.

    Decimal tolerances are written as quoted strings and unset tolerance
    bounds are omitted.
    """
    data = mapping.to_dict()
    tolerances = data["tolerances"]
    assert isinstance(tolerances, list)
    data["tolerances"] = [
        {key: value for key, value in rule.items() if value is not None} for rule in tolerances
    ]
    document = {"version": MAPPING_FORMAT_VERSION, **data}
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True, default_flow_style=False)
