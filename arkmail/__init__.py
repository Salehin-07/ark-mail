"""Ark Mail: a Gmail-style web mail interface on Resend."""

from arkmail.app import create_app
from arkmail.version import __version__

__all__ = ["__version__", "create_app"]
