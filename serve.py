"""Start Ark Mail. One command everywhere: ``python serve.py`` (Docker, Render, a VPS, your laptop).

Uses gunicorn when it is available (Linux/macOS) and falls back to Werkzeug's threaded server otherwise
(Windows). Always a single process: accounts and settings are cached in memory.
"""

from __future__ import annotations

import os
import sys


def main() -> int:
    host = os.environ.get("HOST", "0.0.0.0")  # noqa: S104 - a server has to listen on all interfaces
    port = int(os.environ.get("PORT", "8000"))
    threads = os.environ.get("WEB_THREADS", "16")
    timeout = os.environ.get("WEB_TIMEOUT", "60")
    if os.name != "nt":
        try:
            import gunicorn  # noqa: F401
        except ImportError:
            pass
        else:
            args = [
                sys.executable, "-m", "gunicorn", "arkmail:create_app()",
                "--workers", "1", "--threads", threads, "--timeout", timeout,
                "--bind", f"{host}:{port}", "--access-logfile", "-", "--graceful-timeout", "20",
                "--no-control-socket",
            ]  # fmt: skip
            os.execv(sys.executable, args)  # noqa: S606
    from werkzeug.serving import run_simple

    from arkmail import create_app

    run_simple(host, port, create_app(), threaded=True, use_reloader=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
