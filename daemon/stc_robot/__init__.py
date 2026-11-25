"""STC Link PR robot daemon."""

from importlib.metadata import PackageNotFoundError, version as _package_version

try:
    # Single source of truth: [project].version in daemon/pyproject.toml (via the installed metadata).
    __version__ = _package_version("stc-robot")
except PackageNotFoundError:  # running from a source tree that was never pip-installed
    __version__ = "0.0.0+unknown"
