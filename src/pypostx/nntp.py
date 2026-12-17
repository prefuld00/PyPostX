"""NNTP client protocol over TLS (AUTHINFO + POST)."""

from __future__ import annotations

import logging
import socket
import ssl
import time
from dataclasses import dataclass
from enum import Enum

from pypostx.utils import scrub_secrets

logger = logging.getLogger("pypostx.nntp")

CRLF = b"\r\n"


class NntpError(RuntimeError):
    pass


class NntpProtocolError(NntpError):
    def __init__(self, code: int, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"NNTP {code}: {message}")


class ConnState(str, Enum):
    CREATED = "CREATED"
    CONNECTING = "CONNECTING"
    TLS_HANDSHAKE = "TLS_HANDSHAKE"
    AUTHENTICATING = "AUTHENTICATING"
    AUTHENTICATED = "AUTHENTICATED"
    IDLE = "IDLE"
    POSTING = "POSTING"
    FAILED = "FAILED"
    RECONNECTING = "RECONNECTING"
    CLOSED = "CLOSED"


@dataclass
class NntpResponse:
    code: int
    text: str

    @property
    def ok(self) -> bool:
        return 200 <= self.code < 400


def parse_response_line(line: bytes) -> NntpResponse:
    text = line.decode("utf-8", errors="replace").rstrip("\r\n")
    if len(text) < 3 or not text[:3].isdigit():
        raise NntpProtocolError(0, f"malformed response: {text!r}")
    code = int(text[:3])
    msg = text[4:] if len(text) > 4 else ""
    return NntpResponse(code=code, text=msg)


class NntpConnection:
    """Single NNTP connection with explicit state machine."""

    def __init__(
        self,
        *,
        conn_id: int,
        host: str,
        port: int,
        username: str,
        password: str,
        use_ssl: bool = True,
        timeout: float = 30.0,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self.conn_id = conn_id
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.use_ssl = use_ssl
        self.timeout = timeout
        if ssl_context is None:
            ssl_context = ssl.create_default_context()
            ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.ssl_context = ssl_context
        self.state = ConnState.CREATED
        self._sock: socket.socket | ssl.SSLSocket | None = None
        self._buf = bytearray()
        self.last_error: str | None = None
        self.posts_ok = 0
        self.posts_fail = 0
        self.last_used_at: float = 0.0

    def _set(self, state: ConnState) -> None:
        self.state = state

    def close(self, *, graceful: bool = True) -> None:
        sock = self._sock
        self._sock = None
        self._buf.clear()
        if sock is not None:
            try:
                if graceful and self.state not in {ConnState.CLOSED, ConnState.FAILED, ConnState.CREATED}:
                    try:
                        sock.settimeout(0.2)
                        sock.sendall(b"QUIT\r\n")
                    except OSError:
                        pass
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()
            except OSError:
                pass
        self._set(ConnState.CLOSED)

    def connect(self) -> None:
        self.close()
        self._set(ConnState.CONNECTING)
        try:
            raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
            raw.settimeout(self.timeout)
            if self.use_ssl:
                self._set(ConnState.TLS_HANDSHAKE)
                self._sock = self.ssl_context.wrap_socket(raw, server_hostname=self.host)
            else:
                self._sock = raw
            greeting = self._read_response()
            if greeting.code not in (200, 201):
                raise NntpProtocolError(greeting.code, greeting.text)
            self._authenticate()
            self._set(ConnState.IDLE)
            self.last_used_at = time.monotonic()
        except Exception as exc:
            self.last_error = scrub_secrets(str(exc), [self.password])
            self._set(ConnState.FAILED)
            try:
                if self._sock is not None:
                    try:
                        self._sock.close()
                    except OSError:
                        pass
                    self._sock = None
            finally:
                self._set(ConnState.FAILED)
            raise NntpError(self.last_error) from exc

    def _authenticate(self) -> None:
        self._set(ConnState.AUTHENTICATING)
        self._send_line(f"AUTHINFO USER {self.username}")
        resp = self._read_response()
        if resp.code == 281:
            self._set(ConnState.AUTHENTICATED)
            return
        if resp.code != 381:
            raise NntpProtocolError(resp.code, resp.text)
        self._send_line(f"AUTHINFO PASS {self.password}")
        resp = self._read_response()
        if resp.code != 281:
            raise NntpProtocolError(resp.code, scrub_secrets(resp.text, [self.password]))
        self._set(ConnState.AUTHENTICATED)

    def ensure_ready(self) -> None:
        if self.state == ConnState.IDLE and self._sock is not None:
            return
        if self.state in {
            ConnState.FAILED,
            ConnState.CLOSED,
            ConnState.CREATED,
            ConnState.RECONNECTING,
        }:
            self._set(ConnState.RECONNECTING)
        self.connect()

    def post_article(self, article_bytes: bytes) -> NntpResponse:
        """POST an article (headers+body already including terminating .\\r\\n)."""
        self.ensure_ready()
        self._set(ConnState.POSTING)
        try:
            self._send_line("POST")
            resp = self._read_response()
            if resp.code not in (340, 354):
                raise NntpProtocolError(resp.code, resp.text)
            assert self._sock is not None
            payload = article_bytes
            if not payload.endswith(b"\r\n.\r\n"):
                if not payload.endswith(b".\r\n"):
                    if not payload.endswith(b"\r\n"):
                        payload += b"\r\n"
                    payload += b".\r\n"
            self._sock.sendall(payload)
            result = self._read_response()
            if result.code != 240:
                self.posts_fail += 1
                raise NntpProtocolError(result.code, result.text)
            self.posts_ok += 1
            self.last_used_at = time.monotonic()
            self._set(ConnState.IDLE)
            return result
        except Exception as exc:
            self.last_error = scrub_secrets(str(exc), [self.password])
            self._set(ConnState.FAILED)
            try:
                sock = self._sock
                self._sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            finally:
                self._set(ConnState.FAILED)
            raise

    @staticmethod
    def normalize_message_id(message_id: str) -> str:
        """Return Message-ID with angle brackets for NNTP commands."""
        mid = message_id.strip()
        if not mid:
            raise NntpError("empty Message-ID")
        if mid[0] != "<":
            mid = f"<{mid}"
        if mid[-1] != ">":
            mid = f"{mid}>"
        return mid

    def stat_article(self, message_id: str) -> NntpResponse:
        """STAT by Message-ID: 223 present, 430 missing. Presence only (not body CRC)."""
        mid = self.normalize_message_id(message_id)
        self.ensure_ready()
        try:
            self._send_line(f"STAT {mid}")
            resp = self._read_response()
            self.last_used_at = time.monotonic()
            self._set(ConnState.IDLE)
            return resp
        except Exception as exc:
            self.last_error = scrub_secrets(str(exc), [self.password])
            self._set(ConnState.FAILED)
            try:
                sock = self._sock
                self._sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            finally:
                self._set(ConnState.FAILED)
            raise

    def _send_line(self, line: str) -> None:
        assert self._sock is not None
        if any(ch in line for ch in ("\r", "\n", "\x00")):
            # A credential or group name carrying CRLF would smuggle an extra
            # command onto the control channel. The verb is safe to name, the
            # rest of the line is not (it may hold the password).
            verb = line.split(" ", 1)[0][:16]
            raise NntpError(f"refusing to send {verb!r} command with embedded newline")
        data = line.encode("utf-8") + CRLF
        if line.upper().startswith("AUTHINFO PASS"):
            logger.debug("conn#%s > AUTHINFO PASS [REDACTED]", self.conn_id)
        else:
            logger.debug("conn#%s > %s", self.conn_id, line)
        self._sock.sendall(data)

    def _read_response(self) -> NntpResponse:
        line = self._readline()
        resp = parse_response_line(line)
        logger.debug("conn#%s < %s %s", self.conn_id, resp.code, resp.text)
        return resp

    def _readline(self) -> bytes:
        assert self._sock is not None
        max_line = 1_048_576  # 1 MiB — hostile/broken servers must not grow forever
        while True:
            idx = self._buf.find(b"\n")
            if idx >= 0:
                line = bytes(self._buf[: idx + 1])
                del self._buf[: idx + 1]
                return line
            if len(self._buf) > max_line:
                raise NntpError(f"NNTP response line exceeds {max_line} bytes")
            chunk = self._sock.recv(65536)
            if not chunk:
                raise NntpError("connection closed while reading response")
            self._buf.extend(chunk)
            if len(self._buf) > max_line:
                raise NntpError(f"NNTP response line exceeds {max_line} bytes")
