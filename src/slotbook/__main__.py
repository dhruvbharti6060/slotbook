"""Run the server: ``python -m slotbook`` or the ``slotbook`` command."""

from __future__ import annotations

import os
import sys

from .config import ConfigError


def main() -> int:
    import uvicorn

    from .app import create_app
    from .config import Settings

    try:
        app = create_app(Settings.from_env())
    except ConfigError as exc:
        print(f"slotbook: configuration error: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(
        app,
        host=os.environ.get("SLOTBOOK_HOST", "0.0.0.0"),
        port=int(os.environ.get("SLOTBOOK_PORT", "8000")),
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
