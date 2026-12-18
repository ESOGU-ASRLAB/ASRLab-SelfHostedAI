"""Local equipment pilot entrypoint."""
import argparse

from database import initialize, snapshot, restore
from http_api import make_server


def main(argv=None):
    parser = argparse.ArgumentParser(description="ASRLab local equipment register")
    parser.add_argument("--db", required=True)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--container", action="store_true")
    parser.add_argument("--public-host")
    actions = parser.add_subparsers(dest="action")
    actions.add_parser("backup").add_argument("destination")
    actions.add_parser("restore").add_argument("destination")
    args = parser.parse_args(argv)
    if args.action:
        operation = snapshot if args.action == "backup" else restore
        operation(args.db, args.destination)
        return
    if args.container != bool(args.public_host):
        parser.error("--container and --public-host are required together")
    initialize(args.db)
    host = "0.0.0.0" if args.container else "127.0.0.1"
    server_options = {"public_host": args.public_host} if args.container else {}
    server = make_server(args.db, host=host, port=args.port, **server_options)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
