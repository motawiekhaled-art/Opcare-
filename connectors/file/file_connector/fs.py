"""Read-only file access for the file connector: a local (or mounted network) folder, FTP, FTPS (explicit TLS,
protected data channel) and SFTP. Each backend can only list, stat and read; nothing here can write, rename or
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
