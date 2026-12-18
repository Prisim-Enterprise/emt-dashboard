"""Prove the Supabase public API key can read and write none of the application's tables.

    cd backend
    $env:EMT_CHECK_SUPABASE_URL = "https://<ref>.supabase.co"
    $env:EMT_CHECK_PUBLISHABLE_KEY = Read-Host "Paste the publishable key"
    python -m tools.check_public_access

It calls the project's public data API (PostgREST) the way anyone holding the publishable key can, once per table, for a read and a
write. Every answer must be a refusal (401 or 403) or "not exposed" (404): the tables have Row Level Security on, no policies and
no privileges for the public roles. Exit status 1 and a list of the open tables otherwise. The publishable key is public by design;
this script never needs the secret key.
"""

import os
import re
import sys

import httpx

REFUSED = {401, 403, 404}


def probe(url: str, key: str, tables: list[str]) -> list[str]:
    problems: list[str] = []
    base = url.rstrip("/") + "/rest/v1/"
    headers = {"apikey": key, "Content-Type": "application/json"}
    with httpx.Client(timeout=15) as client:
        for t in tables:
            read = client.get(f"{base}{t}", params={"select": "*", "limit": "1"}, headers=headers)
            if read.status_code not in REFUSED:
                problems.append(f"{t}: READ answered HTTP {read.status_code}")
            write = client.post(f"{base}{t}", json={}, headers={**headers, "Prefer": "return=minimal"})
            if write.status_code not in REFUSED:
                problems.append(f"{t}: WRITE answered HTTP {write.status_code}")
    return problems


def _tables() -> list[str]:
    from app import db

    return re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", db.SCHEMA + db.AUTH_SCHEMA)


def main() -> int:
    url = os.environ.get("EMT_CHECK_SUPABASE_URL", "").strip()
    key = os.environ.get("EMT_CHECK_PUBLISHABLE_KEY", "").strip()
    if not (url and key):
        print("Set EMT_CHECK_SUPABASE_URL and EMT_CHECK_PUBLISHABLE_KEY first (see the top of this file).", file=sys.stderr)
        return 2
    tables = _tables()
    problems = probe(url, key, tables)
    print(f"{len(tables)} tables probed with the publishable key (read and write).")
    for p in problems:
        print(f"OPEN: {p}", file=sys.stderr)
    if not problems:
        print("OK: the public key can read and write nothing.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
