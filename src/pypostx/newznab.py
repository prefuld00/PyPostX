"""NNTmux / newznab-tmux API v2 NZB upload (POST /api/v2/nzbadd).

Uses the Python standard library only (urllib). After a successful Usenet
post, PyPostX can stage the NZB (and optional NFO) on one or more indexers
configured under ``[newznab]`` / ``[newznab.name]`` when the master switch
``enabled = true``.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import ssl
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from pypostx.nzb import contains_password_meta, strip_password_meta
from pypostx.settings import NewznabTarget, Settings
from pypostx.utils import host_from_url, is_loopback_host, is_private_host, scrub_secrets

logger = logging.getLogger("pypostx.newznab")

# NNTmux rejects NFOs larger than this (bytes).
_NFO_MAX_BYTES = 65535
# Indexer answers are small JSON documents; cap what a hostile peer can feed us.
_MAX_RESPONSE_BYTES = 1_048_576


class _RefuseRedirects(HTTPRedirectHandler):
    """Never follow redirects: urllib would replay the api key to the new host."""

    def redirect_request(  # noqa: D102 - urllib hook
        self,
        req: Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> None:
        raise NewznabError(
            f"refusing HTTP {code} redirect to {_redirect_target(newurl)!r}: "
            "credentials are never replayed to a redirect target"
        )


def _redirect_target(newurl: str) -> str:
    """Scheme + host of a redirect, without any credential-bearing query."""
    host = host_from_url(newurl)
    scheme = str(newurl).split(":", 1)[0].lower() if ":" in str(newurl) else ""
    return f"{scheme}://{host}" if host else "<unparsable>"


def safe_display_url(url: str) -> str:
    """Scheme, host and port only — drops userinfo, path and query.

    A configured url may carry ``user:password@``; logs must not repeat it.
    """
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(str(url))
    except ValueError:
        return "<unparsable url>"
    if not parts.hostname:
        return "<unparsable url>"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}"


class NewznabError(RuntimeError):
    """Indexer nzbadd failed (HTTP, network, or ``success: false``)."""


@dataclass(frozen=True)
class NewznabUploadResult:
    status_code: int
    body: str
    success: bool
    target_name: str = "default"


def normalize_indexer_url(value: str) -> str:
    """Strip the trailing slash. The scheme must be explicit.

    Guessing ``http://`` for a bare host would silently downgrade the
    transport and ship the api key in the clear, so a missing scheme is an
    error instead.
    """
    text = value.strip()
    if not text:
        return text
    lower = text.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        return text.rstrip("/")
    raise ValueError(
        f"indexer url {value!r} has no scheme: write https://… "
        "(or http://… together with allow_plaintext = true)"
    )


def assert_transport_allowed(target: NewznabTarget) -> None:
    """Fail closed before any request leaves the process.

    ``Settings.validate`` covers the conf path; this guard also protects
    ad-hoc CLI targets, which never pass through ``Settings``.
    """
    url = str(target.url).strip()
    lower = url.lower()
    if not (lower.startswith("http://") or lower.startswith("https://")):
        raise NewznabError(
            f"newznab target {target.name!r}: url must start with http:// or https://"
        )
    host = host_from_url(url)
    if (
        lower.startswith("http://")
        and not target.allow_plaintext
        and not is_loopback_host(host)
    ):
        raise NewznabError(
            f"newznab target {target.name!r}: refusing plaintext http:// upload "
            "(api key and NZB would be readable on the wire); use https:// or "
            "set allow_plaintext = true"
        )
    if not target.ssl_verify:
        if not lower.startswith("https://"):
            raise NewznabError(
                f"newznab target {target.name!r}: ssl_verify = false is only "
                "valid for https:// urls"
            )
        if not is_private_host(host):
            raise NewznabError(
                f"newznab target {target.name!r}: refusing ssl_verify = false "
                f"for public host {host!r}"
            )


def build_nzbadd_url(target: NewznabTarget) -> str:
    """Return the full nzbadd URL for one indexer target."""
    base = normalize_indexer_url(str(target.url))
    path = str(target.path).strip() or "/api/v2/nzbadd"
    if not path.startswith("/"):
        path = "/" + path
    return base + path


def _safe_multipart_filename(name: str) -> str:
    """Keep Content-Disposition filenames free of quotes and control chars."""
    cleaned = Path(name).name.replace('"', "_").replace("\r", "").replace("\n", "")
    return cleaned or "upload.bin"


def find_nfo_for_source(source_path: Path) -> Path | None:
    """Locate a scene ``*.nfo`` next to / inside the release source."""
    source = Path(source_path)
    if source.is_file():
        sibling = source.with_suffix(".nfo")
        if sibling.is_file() and not sibling.is_symlink():
            return sibling
        matches = sorted(
            p
            for p in source.parent.glob("*.nfo")
            if p.is_file() and not p.is_symlink()
        )
        return matches[0] if matches else None
    if source.is_dir() and not source.is_symlink():
        top = sorted(
            p for p in source.glob("*.nfo") if p.is_file() and not p.is_symlink()
        )
        if top:
            return top[0]
        nested = sorted(
            p
            for p in source.rglob("*.nfo")
            if p.is_file() and not p.is_symlink() and p.parent != source
        )
        return nested[0] if nested else None
    return None


def _multipart_encode(
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]],
) -> tuple[bytes, str]:
    """Build a multipart/form-data body. Returns ``(body, content_type)``."""
    boundary = f"----PyPostXBoundary{uuid.uuid4().hex}"
    lines: list[bytes] = []

    for name, value in fields.items():
        lines.append(f"--{boundary}\r\n".encode("ascii"))
        lines.append(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8")
        )
        lines.append(value.encode("utf-8"))
        lines.append(b"\r\n")

    for name, (filename, data, content_type) in files.items():
        safe_name = _safe_multipart_filename(filename)
        lines.append(f"--{boundary}\r\n".encode("ascii"))
        lines.append(
            (
                f'Content-Disposition: form-data; name="{name}"; '
                f'filename="{safe_name}"\r\n'
            ).encode("utf-8")
        )
        lines.append(f"Content-Type: {content_type}\r\n\r\n".encode("ascii"))
        lines.append(data)
        lines.append(b"\r\n")

    lines.append(f"--{boundary}--\r\n".encode("ascii"))
    body = b"".join(lines)
    content_type = f"multipart/form-data; boundary={boundary}"
    return body, content_type


def post_nzbadd(
    *,
    target: NewznabTarget,
    nzb_path: Path,
    nfo_path: Path | None = None,
    user_agent_version: str = "",
) -> NewznabUploadResult:
    """POST NZB (+ optional NFO) to one NNTmux ``/api/v2/nzbadd`` target.

    Sends both ``api_token`` (API v2) and ``apikey`` (legacy alias recognized
    by NNTmux middleware) with the same configured secret.
    """
    if not target.enabled:
        raise NewznabError(f"newznab target {target.name!r} is disabled")

    assert_transport_allowed(target)

    nzb = Path(nzb_path)
    if not nzb.is_file() or nzb.is_symlink():
        raise NewznabError(f"NZB missing or symlink: {nzb}")

    key = str(target.apikey).strip()
    if not key:
        raise NewznabError(f"newznab target {target.name!r}: apikey is empty")

    url = build_nzbadd_url(target)
    fields: dict[str, str] = {
        "api_token": key,
        "apikey": key,
    }
    cat = str(target.cat).strip()
    if cat:
        fields["cat"] = cat

    files: dict[str, tuple[str, bytes, str]] = {}
    nzb_type = mimetypes.guess_type(nzb.name)[0] or "application/x-nzb"
    with ExitStack() as stack:
        nzb_handle = stack.enter_context(nzb.open("rb"))
        nzb_bytes = nzb_handle.read()
        if not target.upload_password_meta:
            # The NZB carries the RAR password in <meta type="password">.
            # Strip it in memory so no indexer (and no temp file) ever sees it.
            nzb_bytes = strip_password_meta(nzb_bytes)
            if contains_password_meta(nzb_bytes):
                # Fail closed: never ship an NZB whose password survived.
                raise NewznabError(
                    f"newznab target {target.name!r}: refusing upload, the "
                    "password meta element could not be removed from the NZB"
                )
        files["nzb"] = (nzb.name, nzb_bytes, nzb_type)

        use_nfo = bool(target.upload_nfo) and nfo_path is not None
        if use_nfo:
            nfo = Path(nfo_path)
            if nfo.is_file() and not nfo.is_symlink():
                size = nfo.stat().st_size
                if size <= 0:
                    logger.warning("Skipping empty NFO: %s", nfo)
                elif size > _NFO_MAX_BYTES:
                    logger.warning(
                        "Skipping NFO over %s bytes (NNTmux limit): %s (%s bytes)",
                        _NFO_MAX_BYTES,
                        nfo,
                        size,
                    )
                else:
                    nfo_handle = stack.enter_context(nfo.open("rb"))
                    files["nfo"] = (nfo.name, nfo_handle.read(), "text/plain")
            else:
                logger.warning("NFO not found for upload: %s", nfo_path)

        body, content_type = _multipart_encode(fields, files)

    ua = f"PyPostX/{user_agent_version}" if user_agent_version else "PyPostX"
    req = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": content_type,
            "User-Agent": ua,
            "Accept": "application/json",
        },
    )

    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if url.lower().startswith("https://") and not target.ssl_verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        logger.warning(
            "newznab.%s SSL verification disabled (ssl_verify = false, private host only)",
            target.name,
        )

    # No env proxies (http_proxy/https_proxy could divert credentials) and no
    # redirects (urllib would replay the api key and NZB to the new target).
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ctx), _RefuseRedirects())

    secrets = [key]
    try:
        with opener.open(req, timeout=float(target.timeout_sec)) as resp:
            body = resp.read(_MAX_RESPONSE_BYTES + 1)
            if len(body) > _MAX_RESPONSE_BYTES:
                raise NewznabError(
                    f"[{target.name}] indexer response exceeds "
                    f"{_MAX_RESPONSE_BYTES} bytes"
                )
            raw = body.decode("utf-8", errors="replace")
            code = getattr(resp, "status", None) or resp.getcode()
    except HTTPError as exc:
        raw = (
            exc.read(_MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
            if exc.fp
            else str(exc)
        )
        code = int(exc.code)
        raise NewznabError(
            scrub_secrets(f"[{target.name}] HTTP {code}: {raw[:2000]}", secrets)
        ) from exc
    except URLError as exc:
        raise NewznabError(
            scrub_secrets(f"[{target.name}] URL error: {exc}", secrets)
        ) from exc

    success = 200 <= int(code) < 300
    if success:
        try:
            payload = json.loads(raw) if raw.strip() else {}
            if isinstance(payload, dict) and payload.get("success") is False:
                success = False
        except json.JSONDecodeError:
            pass

    result = NewznabUploadResult(
        status_code=int(code),
        body=raw,
        success=success,
        target_name=target.name,
    )
    if not success:
        raise NewznabError(
            scrub_secrets(
                f"[{target.name}] nzbadd failed HTTP {result.status_code}: "
                f"{result.body[:2000]}",
                secrets,
            )
        )
    return result


def upload_after_usenet(
    *,
    settings: Settings,
    nzb_path: Path,
    source_path: Path | None = None,
) -> list[NewznabUploadResult]:
    """Upload NZB to every enabled indexer when master ``newznab_enabled``.

    Returns an empty list when the master switch is off. Per-target failures
    are collected; if any fail, raises ``NewznabError`` after attempting all
    targets (earlier successes already completed). The scheduler catches this
    and does not undo COMPLETED.
    """
    targets = settings.enabled_newznab_targets()
    if not targets:
        return []

    nfo: Path | None = None
    if source_path is not None and any(t.upload_nfo for t in targets):
        nfo = find_nfo_for_source(Path(source_path))
        if nfo is None:
            logger.info("No NFO found beside source; uploading NZB only")

    results: list[NewznabUploadResult] = []
    errors: list[str] = []
    for target in targets:
        nfo_for_target = nfo if target.upload_nfo else None
        logger.info(
            "Uploading NZB to newznab.%s nzbadd: %s (nfo=%s url=%s)",
            target.name,
            Path(nzb_path).name,
            nfo_for_target.name if nfo_for_target else "none",
            safe_display_url(target.url),
        )
        try:
            result = post_nzbadd(
                target=target,
                nzb_path=nzb_path,
                nfo_path=nfo_for_target,
                user_agent_version=settings.version,
            )
        except NewznabError as exc:
            errors.append(str(exc))
            logger.error(
                "newznab.%s nzbadd failed: %s",
                target.name,
                scrub_secrets(str(exc), [target.apikey]),
            )
            continue
        logger.info(
            "newznab.%s nzbadd OK HTTP %s body=%s",
            target.name,
            result.status_code,
            scrub_secrets(result.body[:500], [target.apikey]),
        )
        results.append(result)
    if errors:
        raise NewznabError(
            scrub_secrets(
                f"{len(errors)}/{len(targets)} newznab upload(s) failed: "
                + " | ".join(errors),
                settings.newznab_apikeys(),
            )
        )
    return results
