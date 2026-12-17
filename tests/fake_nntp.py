"""Fake NNTP/TLS server for integration tests."""

from __future__ import annotations

import socket
import ssl
import threading
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class PostedArticle:
    message_id: str
    subject: str
    from_header: str
    groups: str
    body: bytes
    raw: bytes


@dataclass
class FakeNntpServer:
    host: str = "127.0.0.1"
    port: int = 0
    require_auth: bool = True
    username: str = "testuser"
    password: str = "testpass"
    fail_article_numbers: set[int] = field(default_factory=set)
    fail_once_message_ids: set[str] = field(default_factory=set)
    # POST returns 240 but article is not stored — STAT will return 430.
    swallow_article_numbers: set[int] = field(default_factory=set)
    drop_after_posts: int | None = None
    use_tls: bool = True
    certfile: Path | None = None
    keyfile: Path | None = None

    articles: list[PostedArticle] = field(default_factory=list)
    _sock: socket.socket | None = None
    _thread: threading.Thread | None = None
    _stop: threading.Event = field(default_factory=threading.Event)
    _post_count: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _article_seq: int = 0

    def has_message_id(self, message_id: str) -> bool:
        mid = message_id.strip().strip("<>")
        with self._lock:
            return any(a.message_id == mid for a in self.articles)

    @property
    def bound_port(self) -> int:
        assert self._sock is not None
        return int(self._sock.getsockname()[1])

    def start(self) -> None:
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        raw.bind((self.host, self.port))
        raw.listen(50)
        raw.settimeout(1.0)
        self._sock = raw
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._thread:
            self._thread.join(timeout=5)

    def _wrap(self, conn: socket.socket) -> socket.socket:
        if not self.use_tls:
            return conn
        assert self.certfile and self.keyfile
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(self.certfile), keyfile=str(self.keyfile))
        return ctx.wrap_socket(conn, server_side=True)

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._client, args=(conn,), daemon=True)
            t.start()

    def _send(self, conn: socket.socket, line: str) -> None:
        conn.sendall((line + "\r\n").encode("utf-8"))

    def _readline(self, conn: socket.socket, buf: bytearray) -> bytes:
        while True:
            idx = buf.find(b"\n")
            if idx >= 0:
                line = bytes(buf[: idx + 1])
                del buf[: idx + 1]
                return line
            chunk = conn.recv(65536)
            if not chunk:
                return b""
            buf.extend(chunk)

    def _read_until_dot(self, conn: socket.socket, buf: bytearray) -> bytes:
        data = bytearray()
        while True:
            line = self._readline(conn, buf)
            if not line:
                break
            data.extend(line)
            if line == b".\r\n" or line == b".\n":
                break
        return bytes(data)

    def _client(self, raw_conn: socket.socket) -> None:
        conn: socket.socket | None = None
        try:
            conn = self._wrap(raw_conn)
            conn.settimeout(30)
            self._send(conn, "200 fake nntp ready - posting allowed")
            buf = bytearray()
            authed = not self.require_auth
            while not self._stop.is_set():
                line_b = self._readline(conn, buf)
                if not line_b:
                    break
                line = line_b.decode("utf-8", errors="replace").rstrip("\r\n")
                upper = line.upper()
                if upper.startswith("AUTHINFO USER"):
                    self._send(conn, "381 Password required")
                elif upper.startswith("AUTHINFO PASS"):
                    pw = line.split(" ", 2)[-1]
                    if pw == self.password:
                        authed = True
                        self._send(conn, "281 Authentication accepted")
                    else:
                        self._send(conn, "481 Authentication failed")
                elif upper == "POST":
                    if not authed:
                        self._send(conn, "480 Authentication Required")
                        continue
                    self._send(conn, "340 send article")
                    article = self._read_until_dot(conn, buf)
                    with self._lock:
                        self._post_count += 1
                        self._article_seq += 1
                        seq = self._article_seq
                        if self.drop_after_posts is not None and self._post_count > self.drop_after_posts:
                            try:
                                conn.close()
                            except OSError:
                                pass
                            return
                    parsed = self._parse_article(article)
                    fail = False
                    if seq in self.fail_article_numbers:
                        fail = True
                    if parsed.message_id in self.fail_once_message_ids:
                        fail = True
                        self.fail_once_message_ids.discard(parsed.message_id)
                    if fail:
                        self._send(conn, "441 posting failed")
                    elif seq in self.swallow_article_numbers:
                        # Accept POST but do not store — simulates lost article after 240.
                        self._send(conn, "240 article posted ok")
                    else:
                        with self._lock:
                            self.articles.append(parsed)
                        self._send(conn, "240 article posted ok")
                elif upper.startswith("STAT"):
                    if not authed:
                        self._send(conn, "480 Authentication Required")
                        continue
                    parts = line.split(None, 1)
                    if len(parts) < 2:
                        self._send(conn, "501 missing Message-ID")
                        continue
                    mid = parts[1].strip().strip("<>")
                    if self.has_message_id(mid):
                        self._send(conn, f"223 0 <{mid}>")
                    else:
                        self._send(conn, "430 No such article")
                elif upper == "QUIT":
                    self._send(conn, "205 bye")
                    break
                else:
                    self._send(conn, "500 command not recognized")
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
            try:
                raw_conn.close()
            except OSError:
                pass

    def _parse_article(self, raw: bytes) -> PostedArticle:
        if b"\r\n\r\n" in raw:
            header_blob, body = raw.split(b"\r\n\r\n", 1)
        else:
            header_blob, body = raw, b""
        headers = {}
        for line in header_blob.split(b"\r\n"):
            if b":" in line:
                k, v = line.split(b":", 1)
                headers[k.decode().lower()] = v.decode().strip()
        mid = headers.get("message-id", "").strip("<>")
        return PostedArticle(
            message_id=mid,
            subject=headers.get("subject", ""),
            from_header=headers.get("from", ""),
            groups=headers.get("newsgroups", ""),
            body=body,
            raw=raw,
        )


def generate_self_signed_cert(dir_path: Path) -> tuple[Path, Path]:
    """Generate a temporary self-signed cert using openssl."""
    import subprocess

    dir_path.mkdir(parents=True, exist_ok=True)
    cert = dir_path / "cert.pem"
    key = dir_path / "key.pem"
    if cert.exists() and key.exists():
        return cert, key
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=localhost",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key
