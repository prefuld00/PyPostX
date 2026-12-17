"""CLI to **test** an indexer nzbadd endpoint (not part of the bot loop).

Production uploads run automatically after Usenet COMPLETED via
``upload_after_usenet`` in the scheduler. Use this CLI only to verify that an
indexer accepts an NZB before (or beside) running the bot:

  python -m pypostx.newznab_cli --conf ./PyPostX.conf \\
    --nzb ./tests/fixtures/newznab/sample.nzb

Entry point: ``pypostx-newznab``.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from pypostx.conf_loader import load_settings
from pypostx.newznab import NewznabError, normalize_indexer_url, post_nzbadd
from pypostx.settings import NewznabTarget


class CliError(Exception):
    """User-facing CLI configuration / argument error."""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pypostx.newznab_cli",
        description=(
            "Test POST of an NZB (+ optional NFO) to NNTmux /api/v2/nzbadd. "
            "Production uploads happen automatically after Usenet COMPLETED; "
            "this CLI is for connectivity / API checks only."
        ),
    )
    p.add_argument(
        "--conf",
        type=Path,
        default=None,
        help="PyPostX.conf (loads [newznab] / [newznab.name])",
    )
    p.add_argument("--nzb", type=Path, required=True, help="Path to .nzb file")
    p.add_argument("--nfo", type=Path, default=None, help="Optional .nfo file")
    p.add_argument(
        "--target",
        default=None,
        help="Only upload to this [newznab.name] (default: all enabled)",
    )
    p.add_argument("--url", default=None, help="Indexer base URL (single ad-hoc target)")
    p.add_argument("--apikey", default=None, help="API key / token (ad-hoc target)")
    p.add_argument("--cat", default=None, help="Category id")
    p.add_argument("--path", default=None, help="API path (default /api/v2/nzbadd)")
    p.add_argument(
        "--no-ssl-verify",
        action="store_true",
        help="Disable TLS certificate verification (private hosts only)",
    )
    p.add_argument(
        "--allow-plaintext",
        action="store_true",
        help="Allow http:// to a non-loopback host (API token travels unencrypted)",
    )
    p.add_argument(
        "--upload-password-meta",
        action="store_true",
        help='Keep <meta type="password"> in the uploaded NZB (default: strip)',
    )
    p.add_argument("--timeout", type=float, default=None, help="HTTP timeout seconds")
    return p


def _adhoc_target(args: argparse.Namespace) -> NewznabTarget:
    return NewznabTarget(
        name="cli",
        enabled=True,
        url=normalize_indexer_url(str(args.url)),
        apikey=str(args.apikey),
        cat=args.cat if args.cat is not None else "5000",
        path=args.path or "/api/v2/nzbadd",
        upload_nfo=args.nfo is not None,
        ssl_verify=not args.no_ssl_verify,
        allow_plaintext=bool(args.allow_plaintext),
        upload_password_meta=bool(args.upload_password_meta),
        timeout_sec=float(args.timeout) if args.timeout is not None else 60.0,
    )


def _targets_from_conf(args: argparse.Namespace) -> list[NewznabTarget]:
    settings = load_settings(args.conf, require_conf=True)
    if not settings.newznab_enabled:
        raise CliError(
            "[newznab] enabled = false — refusing upload. "
            "Set enabled = true in PyPostX.conf, or pass --url and --apikey."
        )
    targets = list(settings.enabled_newznab_targets())
    if args.target:
        wanted = args.target.strip().lower()
        targets = [t for t in targets if t.name.lower() == wanted]
        if not targets:
            raise CliError(f"No enabled newznab target named {args.target!r}.")
    if not targets:
        raise CliError("No enabled newznab targets in conf.")

    out: list[NewznabTarget] = []
    for t in targets:
        out.append(
            replace(
                t,
                cat=args.cat if args.cat is not None else t.cat,
                path=args.path if args.path else t.path,
                ssl_verify=False if args.no_ssl_verify else t.ssl_verify,
                allow_plaintext=True if args.allow_plaintext else t.allow_plaintext,
                upload_password_meta=(
                    True if args.upload_password_meta else t.upload_password_meta
                ),
                timeout_sec=float(args.timeout)
                if args.timeout is not None
                else t.timeout_sec,
                upload_nfo=True if args.nfo is not None else t.upload_nfo,
            )
        )
    return out


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        if args.url or args.apikey:
            if not args.url or not args.apikey:
                raise CliError("Ad-hoc upload needs both --url and --apikey.")
            targets = [_adhoc_target(args)]
        elif args.conf is not None:
            targets = _targets_from_conf(args)
        else:
            raise CliError("Pass --conf PyPostX.conf, or --url and --apikey.")
    except CliError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if not args.nzb.is_file():
        print(f"NZB not found: {args.nzb}", file=sys.stderr)
        return 2

    failed = 0
    for target in targets:
        try:
            result = post_nzbadd(
                target=target,
                nzb_path=args.nzb,
                nfo_path=args.nfo if target.upload_nfo else None,
            )
        except NewznabError as exc:
            print(f"ERROR [{target.name}]: {exc}", file=sys.stderr)
            failed += 1
            continue
        print(f"OK [{result.target_name}] HTTP {result.status_code}")
        print(result.body)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
