"""Loopback relay service and local, one-time registration code issuance."""
from __future__ import annotations

import argparse
from contextlib import closing
from pathlib import Path

from .bandwidth import MAX_ROOMS
from .store import Store, StoreError


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m services.relay")
    parser.add_argument("--database", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("issue-code").add_argument("email")
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=29460)
    serve.add_argument("--limit", type=int, default=10, help=f"Maximum simultaneous rooms (1-{MAX_ROOMS})")
    serve.add_argument("--egress-mbps", type=int, default=0,
                       help="Shared outbound ceiling in Mbit/s (1-200), 0 for low bandwidth")
    args = parser.parse_args(argv)
    try:
        if args.command == "issue-code":
            with closing(Store(args.database)) as store:
                print(store.issue_code(args.email))
            return
        if not 1 <= args.port <= 65535 or not 1 <= args.limit <= MAX_ROOMS or not 0 <= args.egress_mbps <= 200:
            parser.error("invalid_port_or_limit")

        import uvicorn
        from .app import create_app

        app = create_app(args.database, args.limit, egress_mbps=args.egress_mbps)
        uvicorn.run(app, host="127.0.0.1", port=args.port, workers=1,
                    proxy_headers=False, access_log=False, log_level="warning",
                    backlog=64, limit_concurrency=max(64, 2 * args.limit + 28), timeout_keep_alive=5,
                    ws_ping_interval=10, ws_ping_timeout=15,
                    ws="websockets", ws_max_size=20 * 1024, ws_max_queue=4,
                    ws_per_message_deflate=False)
    except StoreError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
