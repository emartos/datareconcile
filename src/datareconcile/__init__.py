"""Semantic data migration verification and reconciliation engine."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("datareconcile")
except PackageNotFoundError:  # pragma: no cover - only when the package is not installed
    __version__ = "0.0.0"

__all__ = ["__version__"]
