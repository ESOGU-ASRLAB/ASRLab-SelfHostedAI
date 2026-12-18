"""Isolated, authenticated, strictly read-only ASRLab Endurance Monitor server.

Serves the integrated ASRLab dashboard and real-time Endurance Monitor endpoints on
loopback port 19002 without restarting or mutating port 19001 or any monitored service.
All POST mutations return HTTP 405.
"""
import argparse
import os
from pathlib import Path
import signal
from threading import Thread

from orchestrator.native_dashboard import DashboardServer, HOST, Handler
from orchestrator.native_profile import NATIVE
from orchestrator.native_worker import Workflow

MONITOR_PORT = 19002


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=MONITOR_PORT)
    parser.add_argument("--evidence-dir", default=None)
    args = parser.parse_args()

    key_path = NATIVE / "dashboard.key"
    if not key_path.is_file():
        raise SystemExit("Existing dashboard.key is required for authenticated read-only monitoring")
    token = key_path.read_text(encoding="utf-8").strip()
    if not token:
        raise SystemExit("dashboard.key is empty")

    with DashboardServer((HOST, args.port), Handler) as server:
        server.token = token
        server.workflow = Workflow()
        server.read_only = True
        server.endurance_dir = Path(args.evidence_dir) if args.evidence_dir else None
        signal.signal(signal.SIGTERM, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        signal.signal(signal.SIGINT, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        print(f"Isolated read-only Endurance Monitor on http://{HOST}:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
