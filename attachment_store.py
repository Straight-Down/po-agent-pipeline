"""
Where attachment bytes live: a local folder, or an Azure Blob container
(Deployment Plan section 2.3). One interface, the same content-addressed layout.

**The key.** Every attachment is stored under `<sha[:2]>/<sha><suffix>` -- the same
name on disk and in the container -- and `attachments.stored_uri` records that KEY,
store-relative, from 2026-12-07. Rows written before then hold an absolute local
path; `LocalStore` still reads those, so existing run databases keep working.

**Which store.** `PO_AGENT_ATTACHMENT_STORE` names it: an `https://` container URL
with a container-scoped SAS (hosting; a Key Vault reference) builds an
`AzureBlobStore`; anything else is a local folder. `store_from_setting` makes the
choice, and refuses to guess when there is nothing to go on.

**Reading is verified by the caller.** The store hands back bytes; the review app
hashes them against the row's `source_sha256` before serving them, so a swapped or
damaged blob is refused rather than shown (`review_app.data.resolve_source`).
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path, PurePosixPath
from typing import Optional, Protocol, Union

STORE_ENV = "PO_AGENT_ATTACHMENT_STORE"

#: The LOCAL default folder, for commands run by hand: outside the OneDrive-synced
#: project folder, beside the keys. Hosting never uses it -- it names the store
#: explicitly, and `store_from_setting` refuses to fall back.
LOCAL_DEFAULT_ROOT = Path(os.path.expandvars(r"%USERPROFILE%\.po-agent\attachments"))

#: A store key: two hex characters, a slash, the full SHA-256, an optional suffix.
_KEY = re.compile(r"^[0-9a-f]{2}/[0-9a-f]{64}(\.[A-Za-z0-9]{1,16})?$")


class StoreError(Exception):
    """A stored item that cannot be read."""


class OutsideStore(StoreError):
    """A location this store will not touch: outside its folder, or not a key."""


def clean_suffix(suffix: str) -> str:
    """A vendor filename's extension, reduced to what a key may carry: a dot and up
    to 16 ASCII letters or digits, lower case. Anything else -- a space, an accent,
    a stray character -- is dropped; an extension with nothing left is no suffix.
    So every key a store hands out is one it will accept back."""
    body = "".join(ch for ch in (suffix or "").lower() if ch.isascii() and ch.isalnum())[:16]
    return f".{body}" if body else ""


def store_key(sha: str, suffix: str = "") -> str:
    return f"{sha[:2]}/{sha}{clean_suffix(suffix)}"


def is_key(uri: str) -> bool:
    return bool(_KEY.match(uri or ""))


class AttachmentStore(Protocol):
    def put(self, data: bytes, suffix: str = "") -> tuple[str, str]:
        """Store bytes; return (sha256, key). Idempotent: the same bytes, the same key."""

    def get(self, uri: str) -> bytes:
        """The bytes recorded under `uri` (a key, or a legacy local path)."""

    def materialize(self, uri: str, workdir: Path) -> Path:
        """A local file holding the bytes, for parsers that open paths. A local
        store returns its own file; a remote one downloads into `workdir`."""

    def describe(self) -> str:
        """Where it is, with no secret in it -- for logs and refusals."""


class LocalStore:
    """
    A folder. Writes go to a temporary name and are renamed into place, so a reader
    never sees a partial file under a name that claims to be complete; the same
    bytes produce the same name, so a re-poll overwrites nothing.
    """

    def __init__(self, root: Union[str, Path]) -> None:
        self.root = Path(root)

    def path_for(self, sha: str, suffix: str = "") -> Path:
        return self.root / store_key(sha, suffix)

    def put(self, data: bytes, suffix: str = "") -> tuple[str, str]:
        sha = hashlib.sha256(data).hexdigest()
        path = self.path_for(sha, suffix)
        if not (path.exists() and path.stat().st_size == len(data)):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.part")
            tmp.write_bytes(data)
            tmp.replace(path)
        return sha, store_key(sha, suffix)

    def local_path(self, uri: str) -> Path:
        """The file a `stored_uri` names, refused if it falls outside the folder: a
        key is joined to the root; a legacy absolute path is taken as it is."""
        candidate = Path(uri) if Path(uri).is_absolute() else self.root / uri
        resolved, root = candidate.resolve(), self.root.resolve()
        if not resolved.is_relative_to(root):
            raise OutsideStore(f"stored path {resolved} is outside the store {root}")
        return resolved

    def get(self, uri: str) -> bytes:
        path = self.local_path(uri)
        if not path.is_file():
            raise StoreError(f"{path} does not exist")
        return path.read_bytes()

    def materialize(self, uri: str, workdir: Path) -> Path:
        """A file for a parser. A KEY must resolve inside the folder. A LEGACY
        absolute path (rows written before 2026-12-07) is taken wherever it points:
        run databases recorded paths in their own folders (`~/po-agent-runs/...`), and
        extraction read them from there before this module existed. Refusing them
        would strand every earlier run (code review, 2026-12-07). Reading for a
        parser is not serving: `get`, which the review app serves from, stays
        confined to the folder."""
        if Path(uri).is_absolute() and not is_key(uri):
            path = Path(uri)
        else:
            path = self.local_path(uri)
        if not path.is_file():
            raise StoreError(f"{path} does not exist")
        return path

    def describe(self) -> str:
        return f"local folder {self.root}"


class AzureBlobStore:
    """
    An Azure Blob container, reached through a container-scoped SAS URL (no account
    key, no role assignment; Deployment Plan section 3.4). The SAS grants read,
    write and create -- not delete -- so the app can add attachments but not remove
    them. It is NOT the unrecorded-writes record's SAS, which is a separate one
    (add, create, read) on a separate blob: provision two, never one for both. `container` is anything with the `ContainerClient` methods used below,
    which is how the tests run it without Azure.
    """

    def __init__(self, container, *, where: str = "an Azure Blob container") -> None:
        self.container = container
        self._where = where

    @classmethod
    def from_url(cls, container_url: str) -> "AzureBlobStore":
        from azure.storage.blob import ContainerClient

        # Bounded: a review page waits on this, and Azure's defaults retry for long.
        client = ContainerClient.from_container_url(
            container_url, connection_timeout=10, read_timeout=60)
        return cls(client, where=f"Azure Blob container {redact_url(container_url)}")

    def put(self, data: bytes, suffix: str = "") -> tuple[str, str]:
        from azure.core.exceptions import AzureError, ResourceExistsError

        sha = hashlib.sha256(data).hexdigest()
        key = store_key(sha, suffix)
        try:
            # overwrite=False: content-addressed, so an existing blob already holds
            # these bytes. A half-written blob is never committed: an upload either
            # completes or leaves nothing under the name.
            self.container.upload_blob(key, data, overwrite=False)
        except ResourceExistsError:
            pass
        except AzureError as exc:
            # An expired SAS or a dropped link. The poller persists this text in
            # `messages.poll_error`, and Azure's message can quote the URL with its
            # signature, so it leaves here redacted (code review, 2026-12-07).
            raise StoreError(f"{key} could not be written to {self._where}: "
                             f"{type(exc).__name__}: {redact_text(str(exc))}") from exc
        return sha, key

    def _key(self, uri: str) -> str:
        if not is_key(uri):
            # A legacy local path (or anything else) has no meaning in a container,
            # and a key with `..` or a leading slash must never be passed through.
            raise OutsideStore(f"{uri!r} is not an attachment key this store can read")
        return uri

    def get(self, uri: str) -> bytes:
        from azure.core.exceptions import AzureError, ResourceNotFoundError

        key = self._key(uri)
        try:
            return self.container.download_blob(key).readall()
        except ResourceNotFoundError as exc:
            raise StoreError(f"{uri} is not in {self._where}") from exc
        except AzureError as exc:
            # An expired SAS, a refused permission, a timeout: a clean refusal for
            # the caller, never an unhandled 500. Azure's message can quote the URL,
            # so it is reduced to its type and redacted text (code review, 2026-12-07).
            raise StoreError(f"{uri} could not be read from {self._where}: "
                             f"{type(exc).__name__}: {redact_text(str(exc))}") from exc

    def materialize(self, uri: str, workdir: Path) -> Path:
        key = self._key(uri)
        data = self.get(uri)
        # The key IS the hash. A blob whose bytes disagree with its name was not
        # written by this store, and must not reach a parser.
        if hashlib.sha256(data).hexdigest() != PurePosixPath(key).name[:64]:
            raise StoreError(f"{key} in {self._where} does not hold the bytes its "
                             f"name is the hash of")
        target = Path(workdir) / PurePosixPath(key).name
        target.write_bytes(data)
        return target

    def describe(self) -> str:
        return self._where


def redact_url(url: str) -> str:
    """A URL with its query string (the SAS, a secret) removed, for logs."""
    return url.split("?", 1)[0] + ("?<SAS redacted>" if "?" in url else "")


def redact_text(text: str) -> str:
    """Free text -- an exception message can quote a whole URL -- with the query
    string of every URL in it removed, and any stray `sig=` masked: by SHAPE, never
    by value (CLAUDE.md gotchas)."""
    text = re.sub(r"(https?://[^\s?'\"]+)\?[^\s'\"]*", r"\1?<SAS redacted>", str(text))
    return re.sub(r"(?i)(sig(?:=|%3d))[^&\s'\"]+", r"\1<redacted>", text)


def store_from_setting(value: Optional[str] = None, *,
                       default_root: Union[str, Path, None] = None) -> AttachmentStore:
    """
    The store a setting names: `value`, else `PO_AGENT_ATTACHMENT_STORE`. An https
    URL is an Azure container; anything else a folder. With neither, `default_root`
    -- the local default, passed explicitly by a local command -- and with none of
    the three, a refusal: hosting must never fall back to a home-directory default
    (Deployment Plan section 2.3).
    """
    raw = (value if value is not None else os.environ.get(STORE_ENV) or "").strip()
    if raw.lower().startswith("https://"):
        return AzureBlobStore.from_url(raw)
    if raw.lower().startswith("http://"):
        raise StoreError(f"{STORE_ENV} must be https, not {redact_url(raw)}")
    if raw:
        return LocalStore(raw)
    if default_root is not None:
        return LocalStore(default_root)
    raise StoreError(f"{STORE_ENV} is not set, and no local folder was given")
