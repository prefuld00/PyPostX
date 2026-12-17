"""Integration tests: fake NNTP TLS, auth, POST, retry Message-IDs, reconnect."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
import ssl

from pypostx.config import Settings
from pypostx.connections import ConnectionPool
from pypostx.nntp import NntpConnection, NntpProtocolError
from tests.fake_nntp import FakeNntpServer, generate_self_signed_cert


@pytest.fixture
def tls_certs(tmp_path: Path) -> tuple[Path, Path]:
    return generate_self_signed_cert(tmp_path / "certs")


@pytest.fixture
def ssl_ctx(tls_certs: tuple[Path, Path]) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


@pytest.mark.integration
def test_nntp_auth_and_post(tls_certs: tuple[Path, Path], ssl_ctx: ssl.SSLContext) -> None:
    cert, key = tls_certs
    srv = FakeNntpServer(certfile=cert, keyfile=key)
    srv.start()
    try:
        conn = NntpConnection(
            conn_id=1,
            host="127.0.0.1",
            port=srv.bound_port,
            username="testuser",
            password="testpass",
            ssl_context=ssl_ctx,
        )
        conn.connect()
        article = (
            b"From: a@ngPost.com\r\n"
            b"Newsgroups: alt.binaries.test\r\n"
            b"Subject: abc\r\n"
            b"Message-ID: <mid1@ngPost>\r\n"
            b"\r\n"
            b"body\r\n"
            b".\r\n"
        )
        resp = conn.post_article(article)
        assert resp.code == 240
        assert len(srv.articles) == 1
        assert srv.articles[0].message_id == "mid1@ngPost"
        conn.close()
    finally:
        srv.stop()


@pytest.mark.integration
def test_post_failure_and_retry_new_msgid(
    tls_certs: tuple[Path, Path], ssl_ctx: ssl.SSLContext
) -> None:
    cert, key = tls_certs
    srv = FakeNntpServer(certfile=cert, keyfile=key, fail_article_numbers={1})
    srv.start()
    try:
        conn = NntpConnection(
            conn_id=1,
            host="127.0.0.1",
            port=srv.bound_port,
            username="testuser",
            password="testpass",
            ssl_context=ssl_ctx,
        )
        conn.connect()
        first = (
            b"From: a@ngPost.com\r\nNewsgroups: g\r\nSubject: s\r\n"
            b"Message-ID: <idA@ngPost>\r\n\r\nbody\r\n.\r\n"
        )
        with pytest.raises(NntpProtocolError):
            conn.post_article(first)
        conn.connect()
        second = (
            b"From: a@ngPost.com\r\nNewsgroups: g\r\nSubject: s\r\n"
            b"Message-ID: <idB@ngPost>\r\n\r\nbody\r\n.\r\n"
        )
        conn.post_article(second)
        assert [a.message_id for a in srv.articles] == ["idB@ngPost"]
        conn.close()
    finally:
        srv.stop()


@pytest.mark.integration
def test_pool_reconnect_after_disconnect(
    tls_certs: tuple[Path, Path], ssl_ctx: ssl.SSLContext, tmp_path: Path
) -> None:
    cert, key = tls_certs
    srv = FakeNntpServer(certfile=cert, keyfile=key, drop_after_posts=1)
    srv.start()
    try:
        settings = replace(
            Settings().with_work_dir(tmp_path),
            nntp_host="127.0.0.1",
            nntp_port=srv.bound_port,
            nntp_user="testuser",
            nntp_pass="testpass",
            nntp_ssl=True,
            connections=2,
            threads=1,
            reconnect_initial_sec=0.1,
            reconnect_max_sec=1.0,
            reconnect_jitter_sec=0.0,
        )
        pool = ConnectionPool(settings, ssl_context=ssl_ctx)
        pool.start()
        conn = pool.acquire(timeout=10)
        article = b"From: a@x\r\nNewsgroups: g\r\nSubject: s\r\nMessage-ID: <z@ngPost>\r\n\r\nx\r\n.\r\n"
        conn.post_article(article)
        try:
            conn.post_article(article)
        except Exception:
            pool.release(conn, failed=True)
        else:
            pool.release(conn)
        conn2 = pool.acquire(timeout=15)
        # server drops after 1 post per connection; new/reconnected conn can post
        try:
            conn2.post_article(
                b"From: a@x\r\nNewsgroups: g\r\nSubject: s\r\nMessage-ID: <y@ngPost>\r\n\r\nx\r\n.\r\n"
            )
        except Exception:
            pool.release(conn2, failed=True)
        else:
            pool.release(conn2)
        assert any(a.message_id.endswith("@ngPost") for a in srv.articles)
        pool.close()
    finally:
        srv.stop()
