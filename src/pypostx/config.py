"""Security / obfuscation for Usenet uploads — edit these values here.

Operator settings (paths, NNTP, groups, connections, RAR/PAR2 sizes, …)
belong only in ``PyPostX.conf`` (see ``PyPostX.conf.example``).

After every conf load, ``apply_security_lock`` re-applies the values below.
They cannot be set or disabled from PyPostX.conf.
"""

from __future__ import annotations

from dataclasses import replace

from pypostx.settings import Settings

# ---------------------------------------------------------------------------
# SECURITY — change these to control how uploads are obfuscated / encrypted
# ---------------------------------------------------------------------------

# If True: create encrypted RAR volumes
COMPRESS = True
# If True: use a random alphanumeric RAR/archive name
GEN_NAME = True
# If True: generate a random RAR password (-hp)
GEN_PASS = True
# Character count for generated archive names when GEN_NAME is True
LENGTH_NAME = 50
# Character count for generated RAR passwords when GEN_PASS is True
LENGTH_PASS = 99
# Extra rar argv flags (e.g. -ep1 -m0)
RAR_EXTRA_OPTIONS: tuple[str, ...] = ("-ep1", "-m0")
# If True: pack directory contents only (no root folder in archive)
RAR_NO_ROOT_FOLDER = True

# If True: UUID subject, Message-ID @signature, random From/yEnc name per article
OBFUSCATE = True
# If True: generate a random job-level From for NZB poster metadata
GEN_FROM = True
# Domain part of Message-ID: <uuid@MSG_ID_SIGNATURE>
MSG_ID_SIGNATURE = "PyPostX"
# Local-part length for generated From addresses
FROM_LOCAL_LENGTH = 13
# Max yEnc line length (bytes) when encoding article bodies
YENC_LINE_LENGTH = 128
# Min length of per-article random yEnc name= when OBFUSCATE
YENC_NAME_MIN_LENGTH = 32
# Max length of per-article random yEnc name= when OBFUSCATE
YENC_NAME_MAX_LENGTH = 62

# File modes for secrets on disk (history CSV has RAR passwords; SQLite has job state)
# Locked — cannot be weakened via PyPostX.conf
HISTORY_MODE = 0o600
DB_MODE = 0o600

# Used by random name/password/From generators
RANDOM_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def apply_security_lock(settings: Settings) -> Settings:
    """Force the security profile from this module onto a Settings instance."""
    return replace(
        settings,
        compress=COMPRESS,
        gen_name=GEN_NAME,
        gen_pass=GEN_PASS,
        length_name=LENGTH_NAME,
        length_pass=LENGTH_PASS,
        rar_extra_options=RAR_EXTRA_OPTIONS,
        rar_no_root_folder=RAR_NO_ROOT_FOLDER,
        obfuscate=OBFUSCATE,
        gen_from=GEN_FROM,
        msg_id_signature=MSG_ID_SIGNATURE,
        from_local_length=FROM_LOCAL_LENGTH,
        yenc_line_length=YENC_LINE_LENGTH,
        yenc_name_min_length=YENC_NAME_MIN_LENGTH,
        yenc_name_max_length=YENC_NAME_MAX_LENGTH,
        history_mode=HISTORY_MODE,
        db_mode=DB_MODE,
    )


# Re-export for ``from pypostx.config import Settings``
__all__ = [
    "COMPRESS",
    "FROM_LOCAL_LENGTH",
    "GEN_FROM",
    "GEN_NAME",
    "GEN_PASS",
    "HISTORY_MODE",
    "DB_MODE",
    "LENGTH_NAME",
    "LENGTH_PASS",
    "MSG_ID_SIGNATURE",
    "OBFUSCATE",
    "RANDOM_ALPHABET",
    "RAR_EXTRA_OPTIONS",
    "RAR_NO_ROOT_FOLDER",
    "SETTINGS",
    "Settings",
    "YENC_LINE_LENGTH",
    "YENC_NAME_MAX_LENGTH",
    "YENC_NAME_MIN_LENGTH",
    "apply_security_lock",
]

SETTINGS = apply_security_lock(Settings())
