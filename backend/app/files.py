"""Where uploaded files live (medical records, patient photos, SOS photos): a private Supabase Storage bucket when
SUPABASE_SECRET_KEY is set, else the folder EMT_UPLOAD_DIR. Paths look like "records/<install>/<random name>".

put / get / delete are async and do the transfer on another thread: the API, the SOS flow included, runs on one event
loop, and a slow upload must never hold it up. Never call them inside services._tx(): the transaction would stay open
while other requests run.

Files only reach people through the API's own permission-checked routes. The bucket is never public and no signed links
are handed out.
"""

import asyncio
import logging
import secrets
from pathlib import Path
from urllib.parse import quote

import httpx

from . import config

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)  # it would log every file's address


class Missing(RuntimeError):
    """There is no file at this path."""


class Unavailable(RuntimeError):
    """The file storage did not answer, or refused (HTTP 503: the phone tries again later)."""


class LocalFiles:
    def put(self, path: str, data: bytes, mime: str) -> None:
        target = config.UPLOAD_DIR / path
        tmp = target.with_name(target.name + ".tmp")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            tmp.replace(target)
        except OSError as e:
            log.error("a file could not be saved: %s", type(e).__name__)
            raise Unavailable("The file could not be saved right now. Please try again.") from None

    def get(self, path: str) -> bytes:
        try:
            return (config.UPLOAD_DIR / path).read_bytes()
        except FileNotFoundError:
            raise Missing("The file is missing") from None

    def delete(self, path: str) -> None:
        try:
            (config.UPLOAD_DIR / path).unlink(missing_ok=True)
        except OSError as e:
            raise Unavailable(type(e).__name__) from None


class SupabaseFiles:
    """Supabase Storage's REST API. The secret key can read everything in the project: server environment only."""

    def __init__(self, url: str, key: str, bucket: str, transport: httpx.BaseTransport | None = None) -> None:
        if not url:
            raise RuntimeError("Set SUPABASE_URL as well: SUPABASE_SECRET_KEY needs the project's address")
        if key.startswith("sb_publishable_"):
            raise RuntimeError("That is the publishable key. SUPABASE_SECRET_KEY needs the secret key (sb_secret_...)")
        self.bucket = bucket
        self._http = httpx.Client(
            base_url=f"{url}/storage/v1", headers={"apikey": key, "Authorization": f"Bearer {key}"},
            # No connection is kept for the next call: a serverless instance is frozen between requests, and a connection
            # kept from before can hang until the function's own time limit instead of failing. 12 s per step leaves
            # room for the one retry inside that limit.
            timeout=httpx.Timeout(12, connect=5), limits=httpx.Limits(max_keepalive_connections=0), transport=transport,
        )

    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        """Every call here is safe to repeat, so a dropped connection is tried once more."""
        for last in (False, True):
            try:
                return self._http.request(method, url, **kwargs)
            except httpx.TransportError as e:
                if last:
                    log.warning("file storage unreachable: %s", type(e).__name__)
                    raise Unavailable("Files are not available right now. Please try again.") from None
        raise AssertionError

    @staticmethod
    def _status(r: httpx.Response) -> int:
        """Storage reports a missing file or a bad key as 400, with the real status in the body."""
        try:
            return int(r.json()["statusCode"]) if r.status_code == 400 else r.status_code
        except (ValueError, KeyError, TypeError):
            return r.status_code

    def _not_found(self, r: httpx.Response) -> bool:
        return self._status(r) == 404

    def _refused(self, r: httpx.Response) -> Unavailable:
        status = self._status(r)
        log.error("file storage answered %s", status)  # never the path or the body
        if status in (401, 403):
            return Unavailable("File storage did not accept this server's key")
        return Unavailable("Files are not available right now. Please try again.")

    def _object(self, path: str) -> str:
        return f"/object/{self.bucket}/{quote(path)}"

    def put(self, path: str, data: bytes, mime: str) -> None:
        r = self._send("POST", self._object(path), content=data, headers={"Content-Type": mime, "x-upsert": "true", "Cache-Control": "no-store"})
        if not r.is_success:
            raise self._refused(r)

    def get(self, path: str) -> bytes:
        r = self._send("GET", f"/object/authenticated/{self.bucket}/{quote(path)}")
        if self._not_found(r):
            raise Missing("The file is missing")
        if not r.is_success:
            raise self._refused(r)
        return r.content

    def delete(self, path: str) -> None:
        r = self._send("DELETE", f"/object/{self.bucket}", json={"prefixes": [path]})
        if not r.is_success and not self._not_found(r):
            raise self._refused(r)

    def check(self) -> str:
        """Create the bucket if needed, refuse a public one, and try a made-up file. For `manage check-files`."""
        r = self._send("GET", f"/bucket/{self.bucket}")
        created = self._not_found(r)
        if created:
            r = self._send("POST", "/bucket", json={
                "id": self.bucket, "name": self.bucket, "public": False, "file_size_limit": config.MAX_RECORD_BYTES,
                "allowed_mime_types": ["application/pdf", "image/jpeg", "image/png"],
            })
        if not r.is_success:
            raise self._refused(r)
        if not created and r.json().get("public") is not False:
            raise RuntimeError(f"The bucket '{self.bucket}' is public: anyone could open medical files. Make it private first.")
        path, data = f"check/{secrets.token_hex(8)}", b"\x89PNG\r\n\x1a\ncheck"
        self.put(path, data, "image/png")
        try:
            if self.get(path) != data:
                raise RuntimeError("A test file came back different")
            if self._send("GET", f"/object/public/{self.bucket}/{path}").is_success:
                raise RuntimeError("A test file could be opened publicly. Make the bucket private first.")
        finally:
            self.delete(path)
        try:
            self.get(path)
        except Missing:
            return "created" if created else "found"
        raise RuntimeError("A test file was still there after deleting it")


_store: LocalFiles | SupabaseFiles | None = None


def store() -> LocalFiles | SupabaseFiles:
    global _store
    if _store is None:
        key = config.SUPABASE_SECRET_KEY
        _store = SupabaseFiles(config.SUPABASE_URL.rstrip("/"), key, config.FILES_BUCKET) if key else LocalFiles()
    return _store


async def put(path: str, data: bytes, mime: str) -> None:
    await asyncio.to_thread(store().put, path, data, mime)


async def get(path: str) -> bytes:
    return await asyncio.to_thread(store().get, path)


async def delete(path: str) -> None:
    await asyncio.to_thread(store().delete, path)


def safe_name(name: str) -> str:
    """A file name for Content-Disposition."""
    return f"attachment; filename*=utf-8''{quote(Path(name).name)}"
