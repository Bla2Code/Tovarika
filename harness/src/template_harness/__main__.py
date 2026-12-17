"""CLI for the single background worker and out-of-band control commands."""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from .catalog import PublishConflict
from .codex import Codex
from .pipeline import Pipeline
from .scheduler import run
from .state import Busy, Queue


def main() -> int:
    parser = argparse.ArgumentParser(prog="template-harness")
    commands = parser.add_subparsers(dest="command")
    for name in ("watch", "login", "status", "once"):
        commands.add_parser(name)
    commands.add_parser("retry").add_argument("job_id", type=int)
    args = parser.parse_args()

    root = Path(os.environ.get("HARNESS_ROOT", Path.cwd())).absolute()
    state = Path(os.environ.get("HARNESS_STATE", "/state")).absolute()
    home = Path(os.environ.get("CODEX_HOME", "/codex-home")).absolute()
    interval = int(os.environ.get("HARNESS_INTERVAL", "30"))
    if interval <= 0:
        parser.error("HARNESS_INTERVAL must be positive")
    try:
        queue = Queue(state)
        if args.command == "retry":
            if not queue.retry(args.job_id):
                print("job_not_retryable", file=sys.stderr)
                return 1
            return 0
        cli = Codex(home)
        if args.command == "status":
            print(
                json.dumps(
                    {"auth": "chatgpt" if cli.logged_in() else "auth_required", **queue.show()},
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0
        if args.command == "login":
            if not cli.login():
                print("auth_required https://developers.openai.com/codex/auth/", file=sys.stderr)
                return 1
            queue.db.execute(
                "UPDATE jobs SET status='pending', error=NULL WHERE status='auth_required'"
            )
            print("chatgpt")
            return 0
        once = args.command == "once"
        run(Pipeline(root, queue, cli), once, interval)
        if once:
            report = queue.show()
            print(json.dumps(report, ensure_ascii=False, indent=2))
            if report["jobs"] or report["stabilizing"]:
                return 1
        return 0
    except Busy:
        print("worker_already_running", file=sys.stderr)
    except (OSError, sqlite3.Error, PublishConflict):
        print("storage_unavailable", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
