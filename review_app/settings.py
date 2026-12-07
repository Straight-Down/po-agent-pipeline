"""Configuration for the review app. Everything explicit; nothing defaults to a person."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

REVIEWER_ENV = "PO_AGENT_REVIEWER"
CSRF_KEY_ENV = "PO_AGENT_CSRF_KEY"
ATTACHMENT_STORE_ENV = "PO_AGENT_ATTACHMENT_STORE"
#: A CSRF key shorter than this is refused, not used: it is what stops another
#: site forging her approval.
CSRF_KEY_MIN_CHARS = 32


class SettingsError(RuntimeError):
    """The app was asked to start without something it must not guess."""


@dataclass(frozen=True)
class Settings:
    db_url: str
    #: Where attachment bytes live. A source document is served only if its
    #: stored path resolves INSIDE this directory.
    blob_root: Path
    #: Whose decision a verdict records. Required, no default: with no auth this is
    #: the only attribution the audit trail gets, and a default would put a real
    #: person's name on clicks they did not make.
    reviewer: str
    #: The unrecorded-writes record (`config.unrecorded_writes_path`): a file, or in
    #: hosting an append-blob URL with a SAS -- a secret, so never in a repr, and
    #: shown on the page only through `config.describe_unrecorded_target`. While it
    #: lists a write that reached NetSuite with no record, every page says so. None
    #: shows nothing -- tests pass one explicitly.
    unrecorded_writes: Optional[Union[str, Path]] = field(default=None, repr=False)
    #: Where attachment bytes are read from: a folder, or an https container URL with
    #: a SAS (`attachment_store`; Deployment Plan section 2.3). None means the local
    #: folder `blob_root`. A secret in hosting, so never in a repr.
    attachment_store: Optional[str] = field(default=None, repr=False)
    #: The key the per-user CSRF token is made with (Deployment Plan section 2.2): an
    #: HMAC of the reviewer's identity under it, so the token is the same on every
    #: instance and survives a restart. None means a random key for this process,
    #: which is fine locally (one process) and never in hosting. Never in a repr.
    csrf_key: Optional[bytes] = field(default=None, repr=False)


def reviewer_from_env() -> str:
    name = (os.environ.get(REVIEWER_ENV) or "").strip()
    if not name:
        raise SettingsError(
            f"{REVIEWER_ENV} is not set. The review app records every decision against "
            "this name, and there is no login to supply it, so it will not start without "
            "one. Set it to the person whose decisions are being recorded -- not to "
            "whoever happens to be at the keyboard."
        )
    return name


def csrf_key_from_env() -> Optional[bytes]:
    """`PO_AGENT_CSRF_KEY` (a Key Vault reference in hosting), or None when unset.
    A key too short to be a key is refused, never used."""
    raw = (os.environ.get(CSRF_KEY_ENV) or "").strip()
    if not raw:
        return None
    if len(raw) < CSRF_KEY_MIN_CHARS:
        raise SettingsError(
            f"{CSRF_KEY_ENV} is set but only {len(raw)} characters long. It signs every "
            f"form's token, so it must be at least {CSRF_KEY_MIN_CHARS} random characters "
            "(for example: python -c \"import secrets; print(secrets.token_urlsafe(48))\").")
    return raw.encode("utf-8")


def attachment_store_from_env() -> Optional[str]:
    return (os.environ.get(ATTACHMENT_STORE_ENV) or "").strip() or None

