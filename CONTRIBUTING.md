# Contributing

Thanks for helping improve PyPostX.

## Before you start

1. Read [README.md](README.md) and [docs/README.md](docs/README.md).
2. Copy `PyPostX.conf.example` → `PyPostX.conf` for local runs (never commit the live file).
3. Do not paste real NNTP credentials, RAR passwords, or personal paths into issues or PRs.

## Development setup

```bash
./install.sh --dev
.venv/bin/python -m pytest -q
```

Runtime uses the Python standard library only. Host binaries `rar` and `par2` are required for packing tests that exercise those tools.

## Pull requests

- Keep changes focused; match existing style and module layout under `src/pypostx/`.
- Add or update tests under `tests/` for behavior changes.
- Update docs when operator-visible behavior changes (`README.md`, `docs/`, `PyPostX.conf.example`, `CHANGELOG.md` as appropriate).
- Security / obfuscation flags live in `src/pypostx/config.py` only — they cannot be toggled from `PyPostX.conf`.
- **New languages:** open a pull request with `lang/<name>.conf` (same keys as `lang/english.conf`) and optional aliases in `src/pypostx/language.py`. Do not open an issue asking someone else to translate — submit the pack via PR.

## Issues

Use the GitHub issue templates when available. For security-sensitive reports, follow [docs/SECURITY.md](docs/SECURITY.md) instead of a public bug ticket.
