"""FTP, FTPS and SFTP servers over a folder, for the file connector's tests and the demo. Every command the client
sends is recorded in `commands`, so tests can show that the connector only lists, stats and reads.

    ftp = FtpServer(root, "daq", "secret").start()             # ftp.port; FtpServer(..., tls=True) for FTPS
    sftp = SftpServer(root, "daq", "secret"); await sftp.start()   # sftp.port, sftp.fingerprint

FTP and FTPS use pyftpdlib (MIT; FTPS also needs pyOpenSSL, Apache-2.0); SFTP uses asyncssh (EPL-2.0). Test-only.
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import tempfile
import threading


class FtpServer:
    def __init__(self, root: str, username: str, password: str, tls: bool = False, host: str = "127.0.0.1", port: int = 0):
        self.root, self.username, self.password, self.tls = str(root), username, password, tls
        self.host, self.port = host, port
        self.commands: list[str] = []
        self.server = None

    def start(self) -> "FtpServer":
        from pyftpdlib.authorizers import DummyAuthorizer
        from pyftpdlib.servers import ThreadedFTPServer
        if self.tls:
            from pyftpdlib.handlers import TLS_FTPHandler as Base
        else:
            from pyftpdlib.handlers import FTPHandler as Base
        auth = DummyAuthorizer()
        auth.add_user(self.username, self.password, self.root, perm="elradfmw")   # the server would allow writes
        log = self.commands

        class Handler(Base):
            def pre_process_command(self, line, cmd, arg):
                log.append(cmd)
                return super().pre_process_command(line, cmd, arg)

        Handler.authorizer = auth
        Handler.passive_ports = None
        if self.tls:
            cert = make_cert()
            Handler.certfile = cert
            Handler.tls_control_required = True
            Handler.tls_data_required = True
            self.certfile = cert
        self.server = ThreadedFTPServer((self.host, self.port), Handler)
        self.port = self.server.address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"timeout": 0.2}, daemon=True).start()
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close_all()
            self.server = None


def make_cert() -> str:
    d = tempfile.mkdtemp()
    pem = os.path.join(d, "server.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", pem, "-out", pem + ".crt"],
                   check=True, capture_output=True)
    pathlib.Path(pem).write_text(pathlib.Path(pem).read_text() + pathlib.Path(pem + ".crt").read_text())
    return pem


class SftpServer:
    """asyncssh SFTP server chrooted to `root`; password or public-key login."""

    def __init__(self, root: str, username: str, password: str | None = None, client_public_key: str | None = None,
                 host: str = "127.0.0.1", port: int = 0):
        self.root, self.username, self.password, self.client_key = str(root), username, password, client_public_key
        self.host, self.port = host, port
        self.commands: list[str] = []
        self.server = None
        self.fingerprint = None

    async def start(self) -> "SftpServer":
        import asyncssh
        key = asyncssh.generate_private_key("ssh-ed25519")
        self.fingerprint = key.get_fingerprint("sha256")
        srv = self

        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                return True

            def password_auth_supported(self):
                return srv.password is not None

            def validate_password(self, username, password):
                return username == srv.username and password == srv.password

            def public_key_auth_supported(self):
                return srv.client_key is not None

            def validate_public_key(self, username, key):
                return username == srv.username and key.export_public_key().decode().split()[1] == srv.client_key.split()[1]

        log = self.commands

        class Sftp(asyncssh.SFTPServer):
            def __init__(self, chan):
                super().__init__(chan, chroot=srv.root.encode())

            def open(self, path, pflags, attrs):
                log.append("OPEN_WRITE" if pflags & (asyncssh.FXF_WRITE | asyncssh.FXF_CREAT | asyncssh.FXF_APPEND) else "OPEN_READ")
                return super().open(path, pflags, attrs)

            def scandir(self, path):
                log.append("LISTDIR")
                return super().scandir(path)

            def write(self, file_obj, offset, data):
                log.append("WRITE")
                return super().write(file_obj, offset, data)

            def rmdir(self, path):
                log.append("RMDIR")
                return super().rmdir(path)

            def remove(self, path):
                log.append("REMOVE")
                return super().remove(path)

            def rename(self, oldpath, newpath):
                log.append("RENAME")
                return super().rename(oldpath, newpath)

            def mkdir(self, path, attrs):
                log.append("MKDIR")
                return super().mkdir(path, attrs)

            def setstat(self, path, attrs):
                log.append("SETSTAT")
                return super().setstat(path, attrs)

        self.server = await asyncssh.listen(self.host, self.port, server_host_keys=[key], server_factory=Server,
                                            sftp_factory=Sftp, allow_scp=False)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None


class S3Server:
    """A small S3-compatible server over a folder (path-style URLs: /<bucket>/<key>): ListObjectsV2 (prefix, delimiter,
    max-keys, continuation tokens) and GET (with Range). Requests must carry a valid Signature V4 for the configured
    key pair (checked by recomputing it); every request is recorded in `requests` (method, path), so tests can show the
    connector only lists and reads. Anything but GET is refused with 405."""

    def __init__(self, root: str, bucket: str = "plant-exports", access_key: str = "OPCAREKEY", secret_key: str = "opcare-secret",
                 region: str = "eu-central-1", host: str = "127.0.0.1", port: int = 0):
        self.root, self.bucket, self.access_key, self.secret_key, self.region = pathlib.Path(root), bucket, access_key, secret_key, region
        self.host, self.port = host, port
        self.requests: list[tuple[str, str]] = []
        self.httpd = None

    def start(self) -> "S3Server":
        import sys
        import urllib.parse
        import xml.sax.saxutils as X
        from datetime import datetime, timezone
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "connectors" / "file"))
        from file_connector.fs import sigv4_headers
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _fail(self, code: int, err: str) -> None:
                body = f"<?xml version=\"1.0\"?><Error><Code>{err}</Code><Message>{err}</Message></Error>".encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_PUT(self):
                srv.requests.append(("PUT", self.path))
                self._fail(405, "MethodNotAllowed")
            do_POST = do_DELETE = do_HEAD = do_PUT

            def do_GET(self):
                srv.requests.append(("GET", self.path))
                url = f"http://{self.headers['Host']}{self.path}"
                auth = self.headers.get("Authorization", "")
                when = datetime.strptime(self.headers.get("x-amz-date", "19700101T000000Z"), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                extra = {"Range": self.headers["Range"]} if self.headers.get("Range") else None
                want = sigv4_headers("GET", url, srv.region, srv.access_key, srv.secret_key, None, extra, now=when)["Authorization"]
                if auth != want:
                    return self._fail(403, "SignatureDoesNotMatch" if srv.access_key in auth else "InvalidAccessKeyId")
                u = urllib.parse.urlsplit(self.path)
                parts = urllib.parse.unquote(u.path).lstrip("/").split("/", 1)
                if parts[0] != srv.bucket:
                    return self._fail(404, "NoSuchBucket")
                key = parts[1] if len(parts) > 1 else ""
                q = dict(urllib.parse.parse_qsl(u.query, keep_blank_values=True))
                if not key and q.get("list-type") == "2":
                    prefix, delim = q.get("prefix", ""), q.get("delimiter", "")
                    files = sorted(p.relative_to(srv.root).as_posix() for p in srv.root.rglob("*") if p.is_file())
                    files = [f for f in files if f.startswith(prefix) and not (delim and delim in f[len(prefix):])]
                    start = int(q.get("continuation-token") or 0)
                    page = files[start:start + int(q.get("max-keys", 1000))]
                    more = start + len(page) < len(files)
                    items = "".join(f"<Contents><Key>{X.escape(f)}</Key><Size>{(srv.root / f).stat().st_size}</Size><LastModified>"
                                    f"{datetime.fromtimestamp((srv.root / f).stat().st_mtime, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')}</LastModified></Contents>" for f in page)
                    body = (f"<?xml version=\"1.0\" encoding=\"UTF-8\"?><ListBucketResult xmlns=\"http://s3.amazonaws.com/doc/2006-03-01/\">"
                            f"<Name>{srv.bucket}</Name><Prefix>{X.escape(prefix)}</Prefix><KeyCount>{len(page)}</KeyCount>{items}"
                            f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>{f'<NextContinuationToken>{start + len(page)}</NextContinuationToken>' if more else ''}"
                            f"</ListBucketResult>").encode()
                    self.send_response(200)
                else:
                    f = srv.root / key
                    if ".." in key.split("/") or not f.is_file():
                        return self._fail(404, "NoSuchKey")
                    data = f.read_bytes()
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        a, _, b = rng[6:].partition("-")
                        a, b = int(a), min(int(b) if b else len(data) - 1, len(data) - 1)
                        if a >= len(data):
                            return self._fail(416, "InvalidRange")
                        body = data[a:b + 1]
                        self.send_response(206)
                    else:
                        body = data
                        self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer((self.host, self.port), H)
        self.port = self.httpd.server_address[1]
        self.endpoint = f"http://{self.host}:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
