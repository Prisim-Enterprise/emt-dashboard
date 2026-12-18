"""Operator commands. Works in any EMT_ENV, including production (it does not need the JWT secret).

    cd backend
    python -m app.manage create-user --username priya --role ADMIN
    python -m app.manage init-db
    python -m app.manage check-database
    python -m app.manage check-files

Uses the same database as the API (DATABASE_URL, else EMT_DB_PATH, default backend/emt.db). The password is asked for with
getpass (typed twice, not echoed); there is deliberately no password argument, so it never lands in shell
history or a process list.
"""

import argparse
import getpass
import re
import sqlite3
import sys

import httpx

from . import config, files
from . import services as svc
from .db import init_db
from .permissions import DEVICE_ROLES, Role
from .security import hash_password

MIN_PASSWORD_LEN = config.MIN_PASSWORD_LEN
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,79}$")


def _refuse(message: str) -> int:
    print(f"Error: {message}", file=sys.stderr)
    return 1


def create_user(args: argparse.Namespace) -> int:
    username = args.username.strip()
    role = Role(args.role)
    if not USERNAME_RE.match(username):
        return _refuse("username must be 3-80 characters: letters, digits, '.', '_' or '-', starting with a letter or digit")
    if role == Role.RESPONDER and args.responder_id is None:
        return _refuse("a RESPONDER account must be linked to a responder: add --responder-id")
    if role == Role.HOSPITAL and args.hospital_id is None:
        return _refuse("a HOSPITAL account must be linked to a hospital: add --hospital-id")
    if role != Role.RESPONDER and args.responder_id is not None:
        return _refuse("--responder-id is only for RESPONDER accounts")
    if role != Role.HOSPITAL and args.hospital_id is not None:
        return _refuse("--hospital-id is only for HOSPITAL accounts")

    init_db(seed=False)  # create the tables if this is a brand-new database; never loads demo data
    if svc.find_user(username):  # check before asking for a password
        return _refuse(f"a user named '{username}' already exists")

    password = getpass.getpass("Password: ")
    if len(password) < MIN_PASSWORD_LEN:
        return _refuse(f"password must be at least {MIN_PASSWORD_LEN} characters")
    if password != getpass.getpass("Repeat password: "):
        return _refuse("the two passwords do not match")

    try:
        user = svc.create_user(
            username, args.display_name or username, hash_password(password), role.value,
            args.responder_id, args.hospital_id,
        )
    except (svc.BadRequest, svc.NotFound) as e:  # duplicate created meanwhile, or a bad responder / hospital id
        return _refuse(str(e))
    kind = "device account" if role in DEVICE_ROLES else "user"
    print(f"Created {kind} '{user['username']}' with role {role.value} (id {user['id']}).")
    return 0


def init_database(args: argparse.Namespace) -> int:
    """Create the tables (and, on PostgreSQL, turn on Row Level Security for each) and the demo master data on a database
    that is still empty. Safe to repeat. Never creates a user: use create-user for the first admin."""
    init_db(seed=True)
    print(f"Database ready ({_describe()}).")
    return check_database(args)


def _describe() -> str:
    from . import db

    return "PostgreSQL" + (f", schema {config.PG_SCHEMA}" if config.PG_SCHEMA else "") if db.is_postgres() else f"SQLite file {config.DB_PATH}"


def check_database(args: argparse.Namespace) -> int:
    """Report where the app's database is and, on PostgreSQL, that every table has Row Level Security on and that the
    public API roles (anon, authenticated) hold no privilege on any of them. Exit status 1 if anything is open."""
    from . import db

    print(f"Database: {_describe()}")
    if not db.is_postgres():
        print("SQLite: nothing is served over a public API; the check applies to PostgreSQL.")
        return 0
    c = db.conn()
    problems = []
    tables = [r["tablename"] for r in c.execute("SELECT tablename FROM pg_tables WHERE schemaname = current_schema() ORDER BY 1").fetchall()]
    for t in tables:
        rls = c.execute("SELECT relrowsecurity AS on_ FROM pg_class WHERE oid = to_regclass(?)", (t,)).fetchone()["on_"]
        if not rls:
            problems.append(f"{t}: Row Level Security is OFF")
        for role in ("anon", "authenticated"):
            if c.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = ?) AS e", (role,)).fetchone()["e"] and c.execute(
                "SELECT has_any_column_privilege(?, to_regclass(?), 'SELECT,INSERT,UPDATE,REFERENCES') AS p", (role, t)
            ).fetchone()["p"]:
                problems.append(f"{t}: role {role} has privileges")
        n = c.execute("SELECT COUNT(*) AS n FROM pg_policies WHERE schemaname = current_schema() AND tablename = ?", (t,)).fetchone()["n"]
        if n:
            problems.append(f"{t}: has {n} policy(ies); the database must have none")
    print(f"{len(tables)} tables checked.")
    for p in problems:
        print(f"OPEN: {p}", file=sys.stderr)
    if not problems:
        print("OK: every table has Row Level Security on, no policies, and no privileges for the public API roles.")
    return 1 if problems else 0


def check_files(args: argparse.Namespace) -> int:
    """Make sure the private bucket exists and works, with a made-up file. Asks for the secret key if it is not set."""
    if not config.SUPABASE_SECRET_KEY and config.SUPABASE_URL:
        config.SUPABASE_SECRET_KEY = getpass.getpass("Supabase secret key (nothing is shown while you type): ").strip()
    if not config.SUPABASE_SECRET_KEY:
        return _refuse("set SUPABASE_URL first (without it, files are kept in " + str(config.UPLOAD_DIR) + ")")
    storage = files.SupabaseFiles(config.SUPABASE_URL.rstrip("/"), config.SUPABASE_SECRET_KEY, config.FILES_BUCKET)
    print(f"Private bucket '{config.FILES_BUCKET}' {storage.check()}. Saving, opening and deleting a test file works.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.manage", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    cu = sub.add_parser("create-user", help="create a user (asks for the password)")
    cu.add_argument("--username", required=True)
    cu.add_argument("--role", required=True, type=str.upper, choices=[r.value for r in Role])
    cu.add_argument("--display-name", help="shown in the dashboard (default: the username)")
    cu.add_argument("--responder-id", type=int, help="RESPONDER accounts: the responder this device is bound to")
    cu.add_argument("--hospital-id", type=int, help="HOSPITAL accounts: the hospital this portal is bound to")
    cu.set_defaults(run=create_user)
    sub.add_parser("init-db", help="create or update the tables (hosted: run once against the Supabase database, then check-database)").set_defaults(run=init_database)
    sub.add_parser("check-database", help="show which database this is and prove every table is closed to the public API roles").set_defaults(run=check_database)
    sub.add_parser("check-files", help="create or check the private file bucket").set_defaults(run=check_files)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (RuntimeError, httpx.HTTPError, sqlite3.OperationalError, OSError) as e:  # wrong address, password or certificate
        return _refuse(str(e))


if __name__ == "__main__":
    sys.exit(main())
