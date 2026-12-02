"""Admin helpers that work from a shell: ``python -m arkmail reset-password [email] [password]``."""

from __future__ import annotations

import secrets
import sys

from arkmail.app import create_app


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in {"reset-password", "version"}:
        print("usage: python -m arkmail reset-password [email] [new-password]\n       python -m arkmail version")
        return 2
    if argv[0] == "version":
        from arkmail.version import __version__

        print(__version__)
        return 0
    app = create_app(start_background=False)
    users = app.extensions["users"]
    target = users.get(argv[1]) if len(argv) > 1 else users.root()
    if target is None:
        print("No such account.")
        return 1
    password = argv[2] if len(argv) > 2 else secrets.token_urlsafe(9)
    users.set_password(target.email, password)
    print(f"Password for {target.email} is now: {password}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
