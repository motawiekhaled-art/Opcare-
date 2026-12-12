"""Read-only file access for the file connector: a local (or mounted network) folder, FTP, FTPS (explicit TLS,
protected data channel), SFTP and S3-compatible object storage (draft.17). Each backend can only list, stat and read; nothing here can write, rename or
delete, and every operation passes the read-only guard (CONNECT, LIST, STAT, READ).

SFTP uses asyncssh (EPL-2.0, used unmodified as a library); FTP and FTPS use the standard library (ftplib).
"""
from __future__ import annotations

import asyncio
import fnmatch
import ftplib
import io
import os
import pathlib
import posixpath
import socket
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard


@dataclass(frozen=True)
class Entry:
    path: str          # relative to the root, with forward slashes
    size: int
    mtime: float       # Unix time


def split_pattern(pattern: str) -> tuple[str, str]:
    """'reports/daily_*.csv' -> ('reports', 'daily_*.csv'). Wildcards only in the last part."""
    p = pattern.strip().lstrip("/").replace("\\", "/")
    folder, _, name = p.rpartition("/")
    if any(c in folder for c in "*?["):
        raise ConnectorError("CFG_INVALID", f"pattern '{pattern}': wildcards are allowed in the file name only")
    if ".." in folder.split("/"):
        raise ConnectorError("CFG_INVALID", f"pattern '{pattern}': '..' is not allowed")
    return folder, name or "*"


class Backend:
    kind = ""

    def __init__(self, conn: dict, guard: ReadOnlyGuard):
        self.conn, self.guard = conn, guard
        self.root = conn["root"]
        self.timeout = conn.get("timeout_ms", 15000) / 1000

    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def list(self, pattern: str) -> list[Entry]: ...
    async def read(self, path: str, offset: int = 0, limit: int = 64 * 1024 * 1024) -> bytes: ...

    async def newest(self, pattern: str) -> Entry | None:
        files = await self.list(pattern)
        return max(files, key=lambda e: (e.mtime, e.path)) if files else None

    def info(self) -> dict:
        return {"kind": self.kind, "root": self.root}


# ===================================================================== local / mounted folder
class LocalFs(Backend):
    kind = "local"

    async def connect(self) -> None:
        self.guard.check("CONNECT")
        r = pathlib.Path(self.root)
        if not r.is_dir():
            raise ConnectorError("CONN_REFUSED", f"folder {self.root} does not exist or is not mounted")
        if not os.access(r, os.R_OK | os.X_OK):
            raise ConnectorError("AUTH_FAILED", f"no read permission on {self.root}")

    def _abs(self, rel: str) -> pathlib.Path:
        base = pathlib.Path(self.root).resolve()
        p = (base / rel).resolve()
        if p != base and base not in p.parents:
            raise ConnectorError("ADDR_INVALID", f"{rel} is outside the root folder")
        return p

    async def list(self, pattern: str) -> list[Entry]:
        self.guard.check("LIST")
        folder, name = split_pattern(pattern)

        def ls():
            d = self._abs(folder)
            if not d.is_dir():
                return []
            out = []
            for f in d.iterdir():
                if fnmatch.fnmatchcase(f.name, name) and f.is_file():
                    st = f.stat()
                    out.append(Entry(posixpath.join(folder, f.name) if folder else f.name, st.st_size, st.st_mtime))
            return out
        return await asyncio.to_thread(ls)

    async def read(self, path: str, offset: int = 0, limit: int = 64 * 1024 * 1024) -> bytes:
        self.guard.check("READ")

        def rd():
            with open(self._abs(path), "rb") as f:             # opened for reading only
                f.seek(offset)
                return f.read(limit)
        try:
            return await asyncio.to_thread(rd)
        except FileNotFoundError:
            raise ConnectorError("ADDR_INVALID", f"{path} disappeared") from None
        except PermissionError:
            raise ConnectorError("AUTH_FAILED", f"no read permission on {path}") from None


# ===================================================================== FTP / FTPS
class FtpFs(Backend):
    kind = "ftp"

    def __init__(self, conn: dict, guard: ReadOnlyGuard, password: str, ca_pem: str | None = None):
        super().__init__(conn, guard)
        self.password, self.ca_pem = password, ca_pem
        self.kind = conn["kind"]
        self.ftp: ftplib.FTP | None = None
        self.lock = asyncio.Lock()
        self.mlsd = True

    def _connect(self) -> None:
        port = self.conn.get("port") or 21
        if self.kind == "ftps":
            tls = self.conn.get("tls") or {}
            ctx = ssl.create_default_context(cadata=self.ca_pem) if self.ca_pem else ssl.create_default_context()
            if tls.get("insecure_skip_verify"):
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            ftp = ftplib.FTP_TLS(context=ctx, timeout=self.timeout)
        else:
            ftp = ftplib.FTP(timeout=self.timeout)
        try:
            ftp.connect(self.conn["host"], port)
            ftp.login(self.conn.get("username") or "anonymous", self.password or "")
            if self.kind == "ftps":
                ftp.prot_p()
            ftp.voidcmd("TYPE I")
        except ftplib.error_perm as e:
            ftp.close()
            code = str(e)[:3]
            raise ConnectorError("AUTH_FAILED" if code in ("530", "331", "332") else "PROTOCOL_ERROR", str(e)[:200]) from None
        except ssl.SSLError as e:
            ftp.close()
            raise ConnectorError("TLS_FAILED", str(e)[:200]) from None
        except (socket.timeout, TimeoutError):
            ftp.close()
            raise ConnectorError("CONN_TIMEOUT", f"no answer from {self.conn['host']}:{port}") from None
        except ConnectionRefusedError:
            raise ConnectorError("CONN_REFUSED", f"{self.conn['host']}:{port} refused the connection") from None
        except (OSError, EOFError, ftplib.Error) as e:
            ftp.close()
            raise ConnectorError("CONN_CLOSED", str(e)[:200]) from None
        self.ftp = ftp

    async def connect(self) -> None:
        self.guard.check("CONNECT")
        async with self.lock:
            await asyncio.to_thread(self._connect)

    async def close(self) -> None:
        if self.ftp:
            ftp, self.ftp = self.ftp, None
            await asyncio.to_thread(self._quit, ftp)

    @staticmethod
    def _quit(ftp) -> None:
        try:
            ftp.quit()
        except (OSError, EOFError, ftplib.Error):
            ftp.close()

    async def _do(self, fn):
        async with self.lock:
            if self.ftp is None:
                await asyncio.to_thread(self._connect)
            try:
                return await asyncio.to_thread(fn, self.ftp)
            except ftplib.error_perm as e:
                if str(e)[:3] == "550":
                    raise ConnectorError("ADDR_INVALID", str(e)[:200]) from None
                raise ConnectorError("PROTOCOL_ERROR", str(e)[:200]) from None
            except (OSError, EOFError, ftplib.Error) as e:
                ftp, self.ftp = self.ftp, None
                if ftp:
                    ftp.close()
                raise ConnectorError("CONN_CLOSED", f"FTP connection lost: {str(e)[:150]}") from None

    def _dir(self, folder: str) -> str:
        return posixpath.join(self.root, folder) if folder else self.root

    async def list(self, pattern: str) -> list[Entry]:
        self.guard.check("LIST")
        folder, name = split_pattern(pattern)
        d = self._dir(folder)

        def ls(ftp):
            out = []
            if self.mlsd:
                try:
                    for fname, facts in ftp.mlsd(d, facts=["type", "size", "modify"]):
                        if facts.get("type") == "file" and fnmatch.fnmatchcase(fname, name):
                            out.append(Entry(posixpath.join(folder, fname) if folder else fname, int(facts.get("size", 0)),
                                             _mdtm(facts.get("modify"))))
                    return out
                except ftplib.error_perm as e:
                    if _missing(e):
                        return []                                # no such folder (yet): no files
                    if not str(e).startswith("500") and not str(e).startswith("502"):
                        raise
                    self.mlsd = False                            # old server: NLST + SIZE + MDTM
            try:
                listing = ftp.nlst(d)
            except ftplib.error_perm as e:
                if _missing(e):
                    return []
                raise
            for full in listing:
                fname = posixpath.basename(full)
                if not fnmatch.fnmatchcase(fname, name):
                    continue
                p = posixpath.join(d, fname)
                try:
                    size = ftp.size(p) or 0
                    mt = _mdtm(ftp.voidcmd(f"MDTM {p}")[4:].strip())
                except ftplib.error_perm:
                    continue                                     # a folder
                out.append(Entry(posixpath.join(folder, fname) if folder else fname, size, mt))
            return out
        return await self._do(ls)

    async def read(self, path: str, offset: int = 0, limit: int = 64 * 1024 * 1024) -> bytes:
        self.guard.check("READ")
        full = posixpath.join(self.root, path)

        def rd(ftp):
            ftp.voidcmd("TYPE I")                                # listings switch to ASCII; offsets are bytes
            buf = io.BytesIO()
            conn = ftp.transfercmd(f"RETR {full}", rest=offset or None)
            try:
                while buf.tell() <= limit:                      # one byte more than the limit tells "larger"
                    chunk = conn.recv(min(65536, limit + 1 - buf.tell()))
                    if not chunk:
                        break
                    buf.write(chunk)
                if isinstance(conn, ssl.SSLSocket) and buf.tell() <= limit:
                    try:
                        conn.unwrap()
                    except (OSError, ssl.SSLError):
                        pass
            finally:
                conn.close()
            if buf.tell() > limit:
                try:
                    ftp.abort()
                except (OSError, EOFError, ftplib.Error):
                    pass
                try:
                    ftp.voidresp()
                except (OSError, EOFError, ftplib.Error):
                    pass
            else:
                ftp.voidresp()
            return buf.getvalue()[:limit]
        return await self._do(rd)

    def info(self) -> dict:
        return {"kind": self.kind, "root": self.root, "host": self.conn["host"],
                "welcome": (self.ftp.getwelcome()[:120] if self.ftp else None)}


def _missing(e: Exception) -> bool:
    t = str(e)
    return t.startswith("550") or "no such" in t.lower() or "not found" in t.lower()


def _mdtm(s: str | None) -> float:
    if not s:
        return 0.0
    try:
        return datetime.strptime(s[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


# ===================================================================== SFTP
class SftpFs(Backend):
    kind = "sftp"

    def __init__(self, conn: dict, guard: ReadOnlyGuard, password: str | None, private_key: str | None):
        super().__init__(conn, guard)
        self.password, self.private_key = password, private_key
        self.ssh = None
        self.sftp = None
        self.fingerprint: str | None = None

    async def connect(self) -> None:
        import asyncssh
        self.guard.check("CONNECT")
        port = self.conn.get("port") or 22
        keys = [asyncssh.import_private_key(self.private_key)] if self.private_key else None
        try:
            self.ssh = await asyncio.wait_for(asyncssh.connect(
                self.conn["host"], port, username=self.conn.get("username"), password=self.password,
                client_keys=keys, known_hosts=None, agent_path=None, connect_timeout=self.timeout,
                preferred_auth=("publickey", "password") if keys else ("password", "keyboard-interactive")), self.timeout + 2)
        except asyncssh.PermissionDenied:
            raise ConnectorError("AUTH_FAILED", f"SFTP login refused for {self.conn.get('username')}") from None
        except (asyncio.TimeoutError, TimeoutError):
            raise ConnectorError("CONN_TIMEOUT", f"no answer from {self.conn['host']}:{port}") from None
        except ConnectionRefusedError:
            raise ConnectorError("CONN_REFUSED", f"{self.conn['host']}:{port} refused the connection") from None
        except (OSError, asyncssh.Error) as e:
            raise ConnectorError("CONN_CLOSED", str(e)[:200]) from None
        key = self.ssh.get_server_host_key()
        self.fingerprint = key.get_fingerprint("sha256") if key else None
        pinned = self.conn.get("host_key_fingerprint")
        if pinned and (self.fingerprint or "").rstrip("=") != pinned.rstrip("="):
            await self.close()
            raise ConnectorError("TLS_FAILED", f"SSH host key {self.fingerprint} does not match the pinned {pinned}")
        self.sftp = await self.ssh.start_sftp_client()

    async def close(self) -> None:
        if self.sftp:
            self.sftp.exit()
            self.sftp = None
        if self.ssh:
            self.ssh.close()
            await self.ssh.wait_closed()
            self.ssh = None

    async def _ensure(self):
        if self.sftp is None:
            await self.connect()
        return self.sftp

    def _dir(self, folder: str) -> str:
        return posixpath.join(self.root, folder) if folder else self.root

    async def list(self, pattern: str) -> list[Entry]:
        import asyncssh
        self.guard.check("LIST")
        folder, name = split_pattern(pattern)
        sftp = await self._ensure()
        try:
            names = await sftp.readdir(self._dir(folder))
        except asyncssh.SFTPNoSuchFile:
            return []
        except asyncssh.SFTPPermissionDenied:
            raise ConnectorError("AUTH_FAILED", f"no permission to list {self._dir(folder)}") from None
        except (OSError, asyncssh.Error) as e:
            await self.close()
            raise ConnectorError("CONN_CLOSED", f"SFTP connection lost: {str(e)[:150]}") from None
        out = []
        for n in names:
            a = n.attrs
            if a.type == asyncssh.FILEXFER_TYPE_REGULAR and fnmatch.fnmatchcase(n.filename, name):
                out.append(Entry(posixpath.join(folder, n.filename) if folder else n.filename, a.size or 0, float(a.mtime or 0)))
        return out

    async def read(self, path: str, offset: int = 0, limit: int = 64 * 1024 * 1024) -> bytes:
        import asyncssh
        self.guard.check("READ")
        sftp = await self._ensure()
        try:
            async with sftp.open(posixpath.join(self.root, path), "rb") as f:   # read-only open
                await f.seek(offset)
                return await f.read(limit)
        except asyncssh.SFTPNoSuchFile:
            raise ConnectorError("ADDR_INVALID", f"{path} disappeared") from None
        except asyncssh.SFTPPermissionDenied:
            raise ConnectorError("AUTH_FAILED", f"no read permission on {path}") from None
        except (OSError, asyncssh.Error) as e:
            await self.close()
            raise ConnectorError("CONN_CLOSED", f"SFTP connection lost: {str(e)[:150]}") from None

    def info(self) -> dict:
        return {"kind": "sftp", "root": self.root, "host": self.conn["host"], "host_key": self.fingerprint,
                "host_key_pinned": bool(self.conn.get("host_key_fingerprint"))}


# ===================================================================== S3-compatible object storage (draft.17)
def sigv4_headers(method: str, url: str, region: str, access_key: str, secret_key: str, session_token: str | None = None,
                  headers: dict | None = None, payload_hash: str = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                  now: datetime | None = None, service: str = "s3") -> dict:
    """AWS Signature Version 4 (header form) for a request without a body: the headers to send, Authorization included.
    Opcare's own code on hashlib / hmac; checked against AWS's documented example and botocore's signer in the tests."""
    import hashlib
    import hmac
    import urllib.parse
    u = urllib.parse.urlsplit(url)
    t = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    h = {k.lower(): str(v).strip() for k, v in (headers or {}).items()}
    h.update({"host": u.netloc, "x-amz-date": t, "x-amz-content-sha256": payload_hash})
    if session_token:
        h["x-amz-security-token"] = session_token
    path = urllib.parse.quote(urllib.parse.unquote(u.path or "/"), safe="/~")
    q = sorted(urllib.parse.parse_qsl(u.query, keep_blank_values=True))
    query = "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}" for k, v in q)
    signed = ";".join(sorted(h))
    canonical = "\n".join([method, path, query, "".join(f"{k}:{h[k]}\n" for k in sorted(h)), signed, payload_hash])
    scope = f"{t[:8]}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", t, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = ("AWS4" + secret_key).encode()
    for part in (t[:8], region, service, "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    out = {name: v for name, v in h.items() if name != "host"}
    out["Authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={sig}"
    return out


class S3Fs(Backend):
    """Amazon S3 and S3-compatible stores (MinIO, Ceph RGW, Wasabi, Cloudflare R2, NetApp StorageGRID ...): list with
    ListObjectsV2 and read with GET (ranges for appended files); `root` is the key prefix inside the bucket. Requests
    are signed with Signature V4 by our own code (sigv4_headers); nothing here can PUT, POST, DELETE or copy."""
    kind = "s3"

    def __init__(self, conn: dict, guard: ReadOnlyGuard, secret_key: str, session_token: str | None = None, ca_pem: str | None = None):
        super().__init__({**conn, "root": conn.get("root", "")}, guard)
        self.secret_key, self.session_token, self.ca_pem = secret_key, session_token, ca_pem
        self.root = conn.get("root", "").strip("/")
        self.endpoint = conn.get("endpoint") or f"https://s3.{conn.get('region', 'us-east-1')}.amazonaws.com"
        self.region = conn.get("region", "us-east-1")
        self.bucket = conn["bucket"]
        self.path_style = conn.get("path_style", bool(conn.get("endpoint")))

    def _url(self, key: str = "", query: dict | None = None) -> str:
        import urllib.parse
        e = urllib.parse.urlsplit(self.endpoint.rstrip("/"))
        host, base = (e.netloc, f"/{self.bucket}") if self.path_style else (f"{self.bucket}.{e.netloc}", "")
        path = base + "/" + urllib.parse.quote(key, safe="/~")
        qs = urllib.parse.urlencode(sorted((query or {}).items()), quote_via=urllib.parse.quote)
        return urllib.parse.urlunsplit((e.scheme, host, path if key or self.path_style else "/", qs, ""))

    def _ssl(self):
        ctx = ssl.create_default_context(cadata=self.ca_pem) if self.ca_pem else ssl.create_default_context()
        if (self.conn.get("tls") or {}).get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _request(self, url: str, extra: dict | None = None) -> tuple[int, bytes, dict]:
        import urllib.error
        import urllib.request
        hdrs = sigv4_headers("GET", url, self.region, self.conn["access_key_id"], self.secret_key, self.session_token, extra)
        req = urllib.request.Request(url, method="GET", headers={**(extra or {}), **hdrs})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl() if url.startswith("https") else None) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as exc:
            body = exc.read() if exc.fp else b""
            code = _xml_text(body, "Code") or str(exc.code)
            if exc.code in (401, 403):
                raise ConnectorError("AUTH_FAILED", f"S3 {exc.code} {code}: {_xml_text(body, 'Message') or 'access denied'}") from None
            if exc.code == 404:
                raise ConnectorError("POINT_NOT_FOUND", f"S3 404 {code}") from None
            if exc.code == 416:
                return 416, b"", {}
            raise ConnectorError("PROTOCOL_ERROR", f"S3 HTTP {exc.code} {code}") from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLError):
                raise ConnectorError("TLS_FAILED", f"{self.endpoint}: {exc.reason}") from None
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise ConnectorError("CONN_TIMEOUT", f"{self.endpoint}: no answer") from None
            raise ConnectorError("CONN_REFUSED", f"{self.endpoint}: {getattr(exc.reason, 'strerror', None) or exc.reason}") from None
        except (TimeoutError, socket.timeout):
            raise ConnectorError("CONN_TIMEOUT", f"{self.endpoint}: no answer") from None

    async def connect(self) -> None:
        self.guard.check("CONNECT")
        await asyncio.to_thread(self._request, self._url("", {"list-type": "2", "max-keys": "1", "prefix": self.root + "/" if self.root else ""}))

    async def close(self) -> None:
        return None

    def _key(self, rel: str) -> str:
        rel = rel.lstrip("/")
        if ".." in rel.split("/"):
            raise ConnectorError("CFG_INVALID", "'..' is not allowed")
        return f"{self.root}/{rel}" if self.root else rel

    async def list(self, pattern: str) -> list[Entry]:
        import xml.etree.ElementTree as ET
        folder, name = split_pattern(pattern)
        self.guard.check("LIST")
        prefix = self._key(folder + "/") if folder else (self.root + "/" if self.root else "")
        out, token = [], None
        for _ in range(100):                                       # at most 100 000 keys per listing
            q = {"list-type": "2", "prefix": prefix, "delimiter": "/", "max-keys": "1000", **({"continuation-token": token} if token else {})}
            _, body, _ = await asyncio.to_thread(self._request, self._url("", q))
            root = ET.fromstring(body)
            ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
            for c in root.findall(f"{ns}Contents"):
                key = c.findtext(f"{ns}Key", "")
                base = key[len(prefix):]
                if not base or "/" in base or not fnmatch.fnmatchcase(base, name):
                    continue
                lm = c.findtext(f"{ns}LastModified", "")
                mt = datetime.fromisoformat(lm.replace("Z", "+00:00")).timestamp() if lm else 0.0
                rel = key[len(self.root) + 1:] if self.root else key
                out.append(Entry(rel, int(c.findtext(f"{ns}Size", "0")), mt))
            if root.findtext(f"{ns}IsTruncated") != "true":
                break
            token = root.findtext(f"{ns}NextContinuationToken")
        return out

    async def read(self, path: str, offset: int = 0, limit: int = 64 * 1024 * 1024) -> bytes:
        self.guard.check("READ")
        status, body, _ = await asyncio.to_thread(self._request, self._url(self._key(path)), {"Range": f"bytes={offset}-{offset + limit - 1}"})
        return b"" if status == 416 else body[:limit]

    def info(self) -> dict:
        return {"kind": "s3", "endpoint": self.endpoint, "bucket": self.bucket, "prefix": self.root, "region": self.region}


def _xml_text(body: bytes, tag: str) -> str | None:
    import re
    m = re.search(rf"<{tag}>([^<]*)</{tag}>".encode(), body or b"")
    return m.group(1).decode("utf-8", "replace") if m else None
