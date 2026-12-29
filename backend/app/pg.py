"""PostgreSQL support for the storage layer (part of db.py: no other module talks to the driver).

The rest of the code was written against sqlite3 (`conn().execute(sql, args)`, rows readable by name, `lastrowid`,
`?` placeholders). `PgConnection` gives pg8000 (a pure-Python driver) the same surface, so services.py, master.py and
reports.py run unchanged on SQLite (local development, tests) and on Supabase Postgres (hosting):

* `?` becomes `%s` outside string literals; a literal `%` is escaped.
* An INSERT into a table with an `id` column gets `RETURNING id`, which becomes `cursor.lastrowid`.
* Python bools are sent as 0/1 (the columns are INTEGER flags, as in SQLite); Decimal results (AVG, SUM) become int/float.
* Constraint errors are re-raised as `sqlite3.IntegrityError` with SQLite's wording ("UNIQUE constraint failed: users.username"),
  so the existing error handling and messages keep working.
* The connection is in autocommit mode: `BEGIN` / `COMMIT` / `ROLLBACK` statements (services._tx) open and close real
  transactions, which is also what the Supabase transaction pooler (port 6543) needs: no session state, no prepared statements.

The DDL is generated from the SQLite schema in db.py by `translate_schema()`, so there is one definition of the tables.
"""

import contextvars
import re
import sqlite3
import ssl
import time
from decimal import Decimal
from urllib.parse import parse_qs, unquote, urlparse

import pg8000.dbapi
import pg8000.exceptions

from . import config

pg8000.dbapi.paramstyle = "format"


# ---------------------------------------------------------------- the request deadline

class DeadlineExceeded(RuntimeError):
    """The request used up its time for database work (config.PG_REQUEST_DEADLINE_SEC), or the server stopped a statement for
    taking too long. The transaction is rolled back; the API answers 503 "busy, try again". `reason` is what the log records."""

    def __init__(self, message: str, reason: str = "request_deadline") -> None:
        super().__init__(message)
        self.reason = reason


class OutcomeUnknown(RuntimeError):
    """The connection dropped while COMMIT was in flight: the change may or may not have been saved. Never reported as a plain failure."""


_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar("emt_db_deadline", default=None)


# Where a request's database time went, for the log line of a failed request: connecting (waiting for a free connection) or SQL.
# Numbers, a verb and a table name only: never a value from a statement.
_usage: contextvars.ContextVar[dict | None] = contextvars.ContextVar("emt_db_usage", default=None)
_TARGET = re.compile(r"\b(?:FROM|INTO|UPDATE)\s+([a-z_]+)", re.IGNORECASE)


def start_usage() -> dict:
    usage = {"connect": 0.0, "sql": 0.0, "statements": 0, "slowest": 0.0, "slowest_what": "-"}
    _usage.set(usage)
    return usage


def _count_connect(seconds: float) -> None:
    usage = _usage.get()
    if usage is not None:
        usage["connect"] += seconds


def _count_statement(seconds: float, sql: str) -> None:
    usage = _usage.get()
    if usage is None:
        return
    usage["sql"] += seconds
    usage["statements"] += 1
    if seconds > usage["slowest"]:
        target = _TARGET.search(sql)
        usage["slowest"] = seconds
        usage["slowest_what"] = sql.split(None, 1)[0].upper() + (":" + target.group(1) if target else "")


def start_deadline(seconds: float | None = None) -> contextvars.Token:
    """Give the current request `seconds` (default: the configured deadline) for all its database work."""
    return _deadline.set(time.monotonic() + (config.PG_REQUEST_DEADLINE_SEC if seconds is None else seconds))


def has_deadline() -> bool:
    return _deadline.get() is not None


def end_deadline(token: contextvars.Token) -> None:
    _deadline.reset(token)


def _remaining() -> float | None:
    d = _deadline.get()
    return None if d is None else d - time.monotonic()


def _wait_limit() -> float:
    """How long the socket may wait for the server now: the socket timeout, or less when the request's time is nearly gone."""
    left = _remaining()
    limit = config.PG_SOCKET_TIMEOUT_SEC
    return limit if left is None else max(0.05, min(limit, left))


# ---------------------------------------------------------------- SQL translation

def translate_sql(sql: str, escape: bool = True) -> str:
    """`?` -> `%s` and `%` -> `%%`, leaving string literals alone for `?` (a `?` inside quotes is text).
    pg8000 only reads placeholders when there are arguments, so a statement without any keeps its `%` (escape=False)."""
    out: list[str] = []
    in_quote = False
    for ch in sql:
        if ch == "'":
            in_quote = not in_quote
            out.append(ch)
        elif ch == "%":
            out.append("%%" if escape else "%")
        elif ch == "?" and not in_quote:
            out.append("%s")
        else:
            out.append(ch)
    return "".join(out)


_INSERT = re.compile(r"^\s*INSERT\s+INTO\s+(\w+)", re.IGNORECASE)


def _param(v):
    return int(v) if isinstance(v, bool) else v


def _number(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() and v.as_tuple().exponent >= 0 else float(v)
    return v


class Row:
    """What sqlite3.Row offers the code: by name, by position, keys(), iteration over values."""

    __slots__ = ("_names", "_values")

    def __init__(self, names: tuple[str, ...], values: tuple) -> None:
        self._names = names
        self._values = values

    def __getitem__(self, key):
        if isinstance(key, str):
            return self._values[self._names.index(key)]
        return self._values[key]

    def keys(self):
        return list(self._names)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


class Cursor:
    def __init__(self, rows: list[Row], rowcount: int, lastrowid: int | None) -> None:
        self._rows = rows
        self._pos = 0
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        self._pos += 1
        return self._rows[self._pos - 1]

    def fetchall(self):
        rows = self._rows[self._pos:]
        self._pos = len(self._rows)
        return rows

    def __iter__(self):
        return iter(self.fetchall())


# Constraint names we created for case-insensitive uniqueness -> the SQLite-style "table.column" they stand for.
_CI_INDEXES: dict[str, str] = {}


def _integrity(e: pg8000.exceptions.DatabaseError) -> sqlite3.IntegrityError | None:
    info = e.args[0] if e.args and isinstance(e.args[0], dict) else {}
    code = info.get("C", "")
    if not (code.startswith("23") or code == "P0001"):  # integrity violations, and RAISE EXCEPTION from our triggers
        return None
    message = info.get("M", "")
    if code == "23505":  # unique
        name = info.get("n", "")
        where = _CI_INDEXES.get(name)
        if not where:
            cols = re.search(r"Key \((.*?)\)=", info.get("D", ""))
            col = cols.group(1).split(",")[-1].strip() if cols else "?"
            where = f"{info.get('t', '?')}.{col}"
        return sqlite3.IntegrityError(f"UNIQUE constraint failed: {where}")
    if code == "23503":
        return sqlite3.IntegrityError("FOREIGN KEY constraint failed")
    if code == "23502":
        return sqlite3.IntegrityError(f"NOT NULL constraint failed: {info.get('t', '?')}.{info.get('c', '?')}")
    if code == "23514":
        return sqlite3.IntegrityError(f"CHECK constraint failed: {info.get('n', message)}")
    return sqlite3.IntegrityError(message)


def _sqlstate(e: Exception) -> str:
    info = e.args[0] if e.args and isinstance(e.args[0], dict) else {}
    return info.get("C", "")


def _connection_lost(e: Exception) -> bool:
    """True when the connection itself is unusable. pg8000 raises InterfaceError when the socket is gone ("network error",
    "connection is closed"); a server that says goodbye first sends a FATAL DatabaseError (57P01 after pg_terminate_backend
    or a restart, class 08 from a pooler). An ordinary SQL error is neither."""
    if isinstance(e, (pg8000.exceptions.InterfaceError, OSError)):
        return True
    info = e.args[0] if e.args and isinstance(e.args[0], dict) else {}
    code = info.get("C", "")
    return info.get("S") in ("FATAL", "PANIC") or code.startswith("08") or code in ("57P01", "57P02", "57P03")


class PgConnection:
    _in_tx = False
    _lost_tx = False  # the connection died inside a transaction that the caller has not yet ended
    generation = 0    # counts the connections this object has made: a holder can tell its connection from a later one

    def __init__(self, url: str, schema: str | None = None) -> None:
        self._url = url
        self._schema = schema
        self._c: pg8000.dbapi.Connection | None = None
        self._connect()

    # -- connection

    def _connect(self) -> None:
        u = urlparse(self._url)
        query = parse_qs(u.query)
        mode = (query.get("sslmode") or ["require"])[0]
        ctx = None
        if mode != "disable":
            ctx = ssl.create_default_context()
            if mode in ("require", "prefer", "allow"):  # encrypted, certificate not checked (what libpq's "require" does)
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
        began = time.monotonic()
        try:
            self._c = pg8000.dbapi.connect(
                user=unquote(u.username or ""), password=unquote(u.password or ""), host=u.hostname, port=u.port or 5432,
                database=(u.path or "/postgres").lstrip("/") or "postgres", ssl_context=ctx, timeout=_wait_limit(),
            )
        finally:
            _count_connect(time.monotonic() - began)
        self._c.autocommit = True
        self._in_tx = False
        self.generation += 1
        if self._schema:  # tests run in a throwaway schema (session mode only: the transaction pooler keeps no session state)
            self._run(f'SET search_path TO "{self._schema}"', ())

    @property
    def in_transaction(self) -> bool:
        return self._in_tx

    def _discard(self) -> None:
        c, self._c = self._c, None
        if c is not None:
            try:
                c.close()
            except Exception:  # closing a dead connection fails too; there is nothing left to save
                pass

    def close(self) -> None:
        self._discard()
        self._in_tx = self._lost_tx = False

    def _run(self, sql: str, args) -> tuple[list[Row], int]:
        """One statement. A statement with parameters that is not already inside a transaction gets one of its own:
        pg8000 sends such a statement in three steps (parse, describe, bind and execute), and outside a transaction the
        transaction pooler may give each step a different server connection, which then answers "prepared statement
        does not exist" (26000). Inside BEGIN ... COMMIT the pooler keeps one server connection for all of it."""
        cur = self._c.cursor()
        pinned = bool(args) and not self._in_tx
        try:
            if pinned:
                cur.execute("BEGIN")
            try:
                cur.execute(sql, [_param(a) for a in args])
                rows: list[Row] = []
                if cur.description:
                    names = tuple(d[0] for d in cur.description)
                    rows = [Row(names, tuple(_number(v) for v in r)) for r in cur.fetchall()]
                rowcount = cur.rowcount
            except BaseException:
                if pinned:
                    try:
                        cur.execute("ROLLBACK")
                    except Exception:  # the connection is gone, and the server has rolled back with it
                        pass
                raise
            if pinned:
                cur.execute("COMMIT")
            return rows, rowcount
        finally:
            cur.close()

    # -- the sqlite3.Connection surface the code uses

    def execute(self, sql: str, args=()) -> Cursor:
        """Run one statement. If the connection drops (see _connection_lost):
        - outside a transaction, BEGIN and reads reconnect and try once more; a write is not repeated (it may have happened);
        - inside one, the request fails, later statements of that transaction are refused (on a new connection they would
          commit one by one), and the next BEGIN or ROLLBACK starts clean;
        - COMMIT is never retried: its outcome is unknown, so it is reported as an error."""
        # PostgreSQL cannot store the NUL character in text (error 22021): a phone that sends one inside an SOS description
        # would lose the SOS. It never carries meaning in text, so it is dropped here (crash test, 28 Dec).
        if any(isinstance(a, str) and "\x00" in a for a in args):
            args = tuple(a.replace("\x00", "") if isinstance(a, str) else a for a in args)
        stripped = sql.strip().upper()
        verb = stripped.split(None, 1)[0] if stripped else ""
        if verb == "BEGIN":
            sql = "BEGIN"  # BEGIN IMMEDIATE is SQLite; a Postgres transaction takes its locks as it goes
        left = _remaining()
        if left is not None and left <= 0 and verb != "ROLLBACK":  # out of time: nothing more is sent; the caller rolls back
            if verb == "COMMIT" and self._in_tx and not self._lost_tx:
                self.execute("ROLLBACK")  # a transaction that overran is never committed
            raise DeadlineExceeded("The request ran out of time for database work")
        if self._lost_tx:
            if verb in ("BEGIN", "ROLLBACK", "COMMIT"):
                self._lost_tx = self._in_tx = False
            if verb == "ROLLBACK":
                return Cursor([], 0, None)  # the server rolled back when the connection went
            if verb != "BEGIN":
                raise pg8000.exceptions.InterfaceError("the connection was lost during the transaction; nothing was committed")
        returning = False
        m = _INSERT.match(sql)
        if m and m.group(1).lower() in ID_TABLES and "RETURNING" not in stripped:
            sql += " RETURNING id"
            returning = True
        attempts = 2 if not self._in_tx and verb in ("BEGIN", "SELECT") else 1
        while True:
            attempts -= 1
            try:
                if self._c is None:
                    self._connect()
                sock = getattr(self._c, "_usock", None)  # (the test stand-in for pg8000 has none)
                if sock is not None:
                    sock.settimeout(_wait_limit())  # a stalled server fails within the socket timeout, or the request's time
                began = time.monotonic()
                try:
                    rows, rowcount = self._run(translate_sql(sql, escape=bool(args)), args)
                finally:
                    _count_statement(time.monotonic() - began, sql)  # the table name as written
                break
            except (pg8000.exceptions.DatabaseError, pg8000.exceptions.InterfaceError, OSError) as e:
                if _connection_lost(e):
                    self._discard()
                    left = _remaining()
                    out_of_time = left is not None and left <= 0
                    if verb == "ROLLBACK":  # the connection is gone, so is its transaction: the server rolled it back
                        self._in_tx = False
                        return Cursor([], 0, None)  # do not hide the error that led here
                    if verb == "COMMIT" and self._in_tx:  # whether the server applied it before the connection went is unknown
                        self._in_tx = False
                        raise OutcomeUnknown("The connection dropped while the change was being saved") from e
                    if self._in_tx:
                        self._lost_tx = True
                    elif attempts and not out_of_time:
                        continue
                    if out_of_time:
                        raise DeadlineExceeded("The request ran out of time for database work", "request_deadline_waiting_on_network") from e
                    raise
                if isinstance(e, pg8000.exceptions.DatabaseError) and _sqlstate(e) == "57014":  # query_canceled: statement_timeout
                    if verb in ("COMMIT", "ROLLBACK"):
                        self._in_tx = False
                    raise DeadlineExceeded("A database statement took too long", "statement_timeout") from e
                if verb in ("COMMIT", "ROLLBACK"):
                    self._in_tx = False  # a COMMIT the server refuses ends the transaction
                integrity = _integrity(e) if isinstance(e, pg8000.exceptions.DatabaseError) else None
                if integrity is not None:
                    raise integrity from e
                raise
        if verb == "BEGIN":
            self._in_tx = True
        elif verb in ("COMMIT", "ROLLBACK"):
            self._in_tx = False
        return Cursor(rows, rowcount, rows[0][0] if returning and rows else None)

    def executescript(self, statements: list[str]) -> None:
        for s in statements:
            self.execute(s)


# ---------------------------------------------------------------- schema translation

ID_TABLES: set[str] = set()  # tables with an `id` identity column; filled by translate_schema()


def translate_schema(script: str, *, rls: bool = True) -> list[str]:
    """SQLite DDL (db.SCHEMA / AUTH_SCHEMA) -> a list of PostgreSQL statements, same tables, same constraints."""
    text = re.sub(r"--[^\n]*", "", script)
    # SQLite triggers are replaced by PostgreSQL ones below.
    text = re.sub(r"CREATE TRIGGER IF NOT EXISTS .*?END;", "", text, flags=re.S)
    statements = [s.strip() for s in text.split(";") if s.strip()]
    out: list[str] = []
    tables: list[str] = []
    ci: list[tuple[str, str]] = []
    deferred: list[str] = []
    for s in statements:
        t = re.match(r"CREATE TABLE IF NOT EXISTS (\w+)", s)
        if t:
            table = t.group(1)
            tables.append(table)
            if re.search(r"^\s+id INTEGER PRIMARY KEY", s, re.M):
                ID_TABLES.add(table)
            s = re.sub(r"^(\s+)id INTEGER PRIMARY KEY", r"\1id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY", s, flags=re.M)
            for col in re.findall(r"^\s+(\w+) TEXT NOT NULL UNIQUE COLLATE NOCASE", s, re.M):
                ci.append((table, col))
            s = s.replace(" UNIQUE COLLATE NOCASE", "")
            s = s.replace("INTEGER", "BIGINT").replace(" REAL", " DOUBLE PRECISION")
            # responders -> cases -> responders: add the second foreign key once both tables exist
            if table == "responders":
                s = s.replace("current_case_id BIGINT REFERENCES cases(id)", "current_case_id BIGINT")
                deferred.append(
                    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_responders_case' "
                    "AND connamespace = current_schema()::regnamespace) THEN ALTER TABLE responders ADD CONSTRAINT fk_responders_case "
                    "FOREIGN KEY (current_case_id) REFERENCES cases(id); END IF; END $$"
                )
        else:
            s = s.replace("INTEGER", "BIGINT")
        out.append(s)
    for table, col in ci:
        name = f"ux_{table}_{col}_ci"
        _CI_INDEXES[name] = f"{table}.{col}"
        out.append(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON {table} (LOWER({col}))")
    if "cases" in tables and "responders" in tables:
        out.extend(deferred)
    if "case_messages" in tables:
        out += [
            "CREATE OR REPLACE FUNCTION case_messages_guard() RETURNS trigger LANGUAGE plpgsql AS $$ "
            "BEGIN RAISE EXCEPTION USING MESSAGE = 'chat messages cannot be ' || lower(TG_OP), ERRCODE = 'P0001'; END $$",
            "DROP TRIGGER IF EXISTS case_messages_no_update ON case_messages",
            "CREATE TRIGGER case_messages_no_update BEFORE UPDATE ON case_messages FOR EACH ROW EXECUTE FUNCTION case_messages_guard()",
            "DROP TRIGGER IF EXISTS case_messages_no_delete ON case_messages",
            "CREATE TRIGGER case_messages_no_delete BEFORE DELETE ON case_messages FOR EACH ROW EXECUTE FUNCTION case_messages_guard()",
        ]
    if rls:
        out.extend(lockdown_statements(tables))
    return out


def lockdown_statements(tables: list[str]) -> list[str]:
    """Row Level Security on every table and no policies: the Supabase public (anon) and signed-in (authenticated) API roles
    can read and write nothing. Only the backend's own connection (the table owner, which bypasses RLS) sees the data.
    The privileges are revoked as well, so the tables stay closed even if someone adds a policy by mistake."""
    out = [f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY" for t in tables]
    out.append(
        "DO $$ BEGIN "
        "IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN "
        "EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM anon, authenticated', current_schema()); "
        "EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM anon, authenticated', current_schema()); "
        "EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA %I FROM anon, authenticated', current_schema()); "
        "EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I REVOKE ALL ON TABLES FROM anon, authenticated', current_schema()); "
        "EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I REVOKE ALL ON SEQUENCES FROM anon, authenticated', current_schema()); "
        "END IF; END $$"
    )
    return out
