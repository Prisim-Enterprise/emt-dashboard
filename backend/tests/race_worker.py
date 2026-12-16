"""One "instance" of the API for tests/test_concurrency.py: its own process and database connection, driven over stdin/stdout.

    python race_worker.py <write lock key> <escalation lock key> <pause at: move | create_case | -> <which call, 1 = first>

It prints "READY <server process id>", waits for one JSON command line, runs it, and prints RESULT <json>. At the chosen call of the chosen
function (after the reads and checks, before the writes) it prints PAUSED and waits for a line, so the test decides how two
instances interleave.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import db, escalation  # noqa: E402
from app import services as svc  # noqa: E402
from app.main import app  # noqa: E402


def say(line: str) -> None:
    print(line, flush=True)


def pause_at(name: str, which: int) -> None:
    attr = {"move": "_move", "create_case": "create_case"}[name]
    original, calls = getattr(svc, attr), [0]

    def paused(*args, **kwargs):
        calls[0] += 1
        if calls[0] == which:
            say("PAUSED")
            sys.stdin.readline()
        return original(*args, **kwargs)

    setattr(svc, attr, paused)


TOKENS: dict[str, str] = {}


def send(c: TestClient, cmd: dict) -> dict:
    token = cmd.get("token") or TOKENS.get(cmd.get("user"))
    if not token and cmd.get("user"):
        login = c.post("/api/auth/login", json={"username": cmd["user"], "password": os.environ["EMT_DEV_PASSWORD"]})
        token = TOKENS[cmd["user"]] = login.json()["access_token"]
    r = c.post(cmd["path"], json=cmd.get("body"), headers={"Authorization": f"Bearer {token}"} if token else {})
    is_json = r.headers.get("content-type", "").startswith("application/json")
    return {"status": r.status_code, "body": r.json() if is_json else r.text}


def main() -> None:
    svc.WRITE_LOCK, svc.ESCALATION_LOCK = int(sys.argv[1]), int(sys.argv[2])
    with TestClient(app, raise_server_exceptions=False) as c:  # start-up on an existing schema, as a new instance does
        if sys.argv[3] != "-":
            pause_at(sys.argv[3], int(sys.argv[4]))
        say(f"READY {db.conn().execute('SELECT pg_backend_pid() AS pid').fetchone()['pid']}")
        cmd = json.loads(sys.stdin.readline())
        if cmd.get("pass"):
            import asyncio

            asyncio.run(escalation.tick())
            result = {"status": 200, "body": None}
        elif "steps" in cmd:  # several requests in this one instance; "{case}" in a path is the id the first one returned
            done = []
            for step in cmd["steps"]:
                first = done[0]["body"] if done else None
                case_id = first.get("id") if isinstance(first, dict) else None
                done.append(send(c, {**step, "path": step["path"].format(case=case_id)}))
            result = {"status": 200, "body": done}
        else:
            result = send(c, cmd)
        say("RESULT " + json.dumps(result))


if __name__ == "__main__":
    main()
