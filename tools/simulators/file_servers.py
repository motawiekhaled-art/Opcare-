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
