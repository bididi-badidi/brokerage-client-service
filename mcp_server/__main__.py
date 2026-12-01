import argparse
import sys
from contextlib import closing
from pathlib import Path

from . import db
from .server import build_server

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "brokerage.db"


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="mcp_server",
        description="Stdio MCP server for brokerage client service.",
    )
    parser.add_argument(
        "--client",
        metavar="CLIENT_ID",
        help="Restrict account tools to this client; account tools are unavailable without it.",
    )
    args = parser.parse_args()
    if args.client is not None:
        with closing(db.connect(DB_PATH)) as conn:
            if not db.client_exists(conn, args.client):
                print(f"Unknown client '{args.client}': no such client in the database.", file=sys.stderr)
                sys.exit(1)
    build_server(db.ClientSession(args.client, DB_PATH)).run(transport="stdio")


if __name__ == "__main__":
    main()