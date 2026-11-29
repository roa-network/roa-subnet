"""Run the public read-only API.

    python -m roa.api --publish-dir /var/lib/roa/publish [--host 127.0.0.1] [--port 8080]

The service listens on the loopback address by default. Put a web server in front of
it for TLS and rate limits (docs/RUNBOOK.md). It needs read access to the publish
folder and nothing else: no key, no database, no chain connection.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Sequence

from roa.api.public import PUBLISH_DIR_ENV, create_app
from roa.api.store import PublishStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roa.api", description="ROA public read-only API")
    parser.add_argument("--publish-dir", default=None, help=f"the publish folder (default: ${PUBLISH_DIR_ENV})")
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on (default: loopback)")
    parser.add_argument("--port", type=int, default=8080)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    folder = args.publish_dir or os.environ.get(PUBLISH_DIR_ENV)
    if not folder:
        sys.stderr.write(f"error: give --publish-dir or set {PUBLISH_DIR_ENV}\n")
        return 1
    if not os.path.isdir(folder):
        sys.stderr.write("error: the publish folder does not exist\n")
        return 1
    import uvicorn

    uvicorn.run(create_app(PublishStore(folder)), host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
