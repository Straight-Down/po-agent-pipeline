"""
The attachment store (`attachment_store`): a local folder or an Azure Blob
container, one content-addressed layout. Offline: the container is an in-memory
stand-in raising the Azure SDK's own exceptions, so the store's handling of them
is what is tested.

    python -m pytest test_attachment_store.py -q
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError

import attachment_store as ast_

_results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> bool:
    _results.append((bool(ok), name, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  --  {detail}" if detail else ""))
    return bool(ok)


def section(title: str) -> None:
    print()
    print(f"--- {title} " + "-" * max(0, 70 - len(title)))


class FakeContainer:
    """The three `ContainerClient` calls the store makes, held in a dict."""

    def __init__(self):
        self.blobs: dict[str, bytes] = {}
        self.uploads = 0

    def upload_blob(self, name, data, overwrite=False):
        self.uploads += 1
        if name in self.blobs and not overwrite:
            raise ResourceExistsError("The specified blob already exists.")
        self.blobs[name] = bytes(data)

    def download_blob(self, name):
        if name not in self.blobs:
            raise ResourceNotFoundError("The specified blob does not exist.")
        data = self.blobs[name]

        class _Downloader:
            def readall(self_inner):
                return data
        return _Downloader()


def test_the_key_is_content_addressed_and_store_relative() -> None:
    section("the key: <sha[:2]>/<sha><suffix>, store-relative, suffix cleaned")
    sha = hashlib.sha256(b"x").hexdigest()
    check(ast_.store_key(sha, ".XLSX") == f"{sha[:2]}/{sha}.xlsx", "lower-cased extension")
    check(ast_.clean_suffix(".pdf ") == ".pdf" and ast_.clean_suffix(".péf") == ".pf"
          and ast_.clean_suffix(".") == "" and ast_.clean_suffix("") == "",
          "a vendor's stray characters are dropped from the suffix, and nothing left "
          "is no suffix")
    check(ast_.is_key(ast_.store_key(sha, ".pdf")) and not ast_.is_key("../" + sha)
          and not ast_.is_key(f"C:\\store\\{sha[:2]}\\{sha}.pdf"),
          "a key is recognised; a traversal or a local path is not")


def test_a_local_store() -> None:
    section("LocalStore: writes once, reads keys and legacy paths, refuses outside its root")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "blobs"
        store = ast_.LocalStore(root)
        sha, key = store.put(b"vendor bytes", ".xlsx")
        sha2, key2 = store.put(b"vendor bytes", ".xlsx")
        check(sha == sha2 == hashlib.sha256(b"vendor bytes").hexdigest() and key == key2,
              "the same bytes, the same key")
        check(store.get(key) == b"vendor bytes", "read back by key")
        legacy = str(store.local_path(key))
        check(Path(legacy).is_absolute() and store.get(legacy) == b"vendor bytes",
              "a row from before 2026-12-07 (an absolute path inside the store) still reads")
        outside = Path(td) / "elsewhere.txt"
        outside.write_bytes(b"not an attachment")
        for label, uri in (("an absolute path outside", str(outside)),
                           ("a traversal", "../elsewhere.txt")):
            try:
                store.get(uri)
                refused = False
            except ast_.StoreError:
                refused = True
            check(refused, f"{label} the store is refused")
        with tempfile.TemporaryDirectory() as work:
            check(store.materialize(key, Path(work)) == store.local_path(key)
                  and not list(Path(work).iterdir()),
                  "materialize lends the store's own file; nothing is copied")
            # A run database from before 2026-12-07 stored absolute paths, wherever
            # its store happened to be. Extraction re-reads them; the review app's
            # `get` (which serves bytes to a browser) still refuses them.
            check(store.materialize(str(outside), Path(work)) == outside,
                  "materialize accepts a legacy absolute path outside the root, for "
                  "re-extracting an old run database")


def test_an_azure_container_store() -> None:
    section("AzureBlobStore: the same layout in a container; legacy paths refused")
    container = FakeContainer()
    store = ast_.AzureBlobStore(container, where="test container")
    sha, key = store.put(b"pdf bytes", ".pdf")
    _, again = store.put(b"pdf bytes", ".pdf")
    check(key == again == ast_.store_key(sha, ".pdf") and list(container.blobs) == [key]
          and container.uploads == 2,
          "a second put of the same bytes is a no-op: 'already exists' is not an error")
    check(store.get(key) == b"pdf bytes", "read back by key")
    with tempfile.TemporaryDirectory() as work:
        path = store.materialize(key, Path(work))
        check(path.parent == Path(work) and path.read_bytes() == b"pdf bytes",
              "materialize downloads into the work folder, for parsers that open files")
    for label, uri in (("a legacy local path", f"C:\\store\\{key}"),
                       ("a traversal", "../" + key), ("a missing blob", ast_.store_key("0" * 64))):
        try:
            store.get(uri)
            refused = False
        except ast_.StoreError:
            refused = True
        check(refused, f"{label} is a StoreError, never passed through or a crash")


def test_an_azure_failure_is_a_store_error_without_its_signature() -> None:
    section("AzureBlobStore: any other Azure failure is a StoreError, SAS redacted")
    from azure.core.exceptions import HttpResponseError

    class Refusing(FakeContainer):
        def download_blob(self, name):
            raise HttpResponseError(
                "403 AuthorizationFailure GET https://acct.blob.core.windows.net/c/"
                f"{name}?sv=2024-01-01&sp=r&sig=SECRETSIGNATURE")

    store = ast_.AzureBlobStore(Refusing(), where="test container")
    key = ast_.store_key("1" * 64, ".pdf")
    try:
        store.get(key)
        message, kind = "", None
    except ast_.StoreError as exc:
        message, kind = str(exc), type(exc)
    except Exception as exc:  # noqa: BLE001 -- the failure being tested for
        message, kind = str(exc), type(exc)
    check(kind is ast_.StoreError, "a 403 from the container is a StoreError",
          f"got {kind.__name__ if kind else 'no error'}")
    check("SECRETSIGNATURE" not in message and "AuthorizationFailure" in message,
          "the message keeps the cause and loses the signature")

    class RefusingUploads(FakeContainer):
        def upload_blob(self, name, data, overwrite=False):
            raise HttpResponseError(
                "Max retries exceeded with url: /c/"
                f"{name}?sv=2024-01-01&sp=cw&sig=SECRETSIGNATURE")

    try:
        ast_.AzureBlobStore(RefusingUploads()).put(b"bytes", ".pdf")
        message, kind = "", None
    except Exception as exc:  # noqa: BLE001 -- the type is what is checked
        message, kind = str(exc), type(exc)
    check(kind is ast_.StoreError and "SECRETSIGNATURE" not in message,
          "a failed upload is a StoreError with its signature masked: the poller persists "
          "this text in messages.poll_error", message[:100])


def test_a_blob_whose_bytes_disagree_with_its_key_never_reaches_a_parser() -> None:
    section("AzureBlobStore.materialize: the key is the hash, and it is checked")
    container = FakeContainer()
    store = ast_.AzureBlobStore(container)
    _, key = store.put(b"the real bytes", ".xlsx")
    container.blobs[key] = b"something else"
    with tempfile.TemporaryDirectory() as work:
        try:
            store.materialize(key, Path(work))
            refused = False
        except ast_.StoreError:
            refused = True
        check(refused and not list(Path(work).iterdir()),
              "refused, and nothing written to the work folder")


def test_the_setting_chooses_the_store() -> None:
    section("store_from_setting: https is a container; a folder is a folder; no guessing")
    sas = ("https://account.blob.core.windows.net/attachments"
           "?sv=2024-01-01&sp=rcw&sig=NOT-A-REAL-SIGNATURE")
    store = ast_.store_from_setting(sas)
    check(isinstance(store, ast_.AzureBlobStore), "an https URL is an Azure container")
    check("NOT-A-REAL-SIGNATURE" not in store.describe() and "<SAS redacted>"
          in store.describe(), "and its description never carries the SAS", store.describe())
    with tempfile.TemporaryDirectory() as td:
        check(isinstance(ast_.store_from_setting(td), ast_.LocalStore), "a folder is local")
        check(ast_.store_from_setting("", default_root=td).root == Path(td),
              "blank, with a local default given: that folder")
    for label, value in (("plain http", "http://account.blob.core.windows.net/x"),):
        try:
            ast_.store_from_setting(value)
            refused = False
        except ast_.StoreError:
            refused = True
        check(refused, f"{label} is refused")
    import os

    saved = os.environ.pop(ast_.STORE_ENV, None)
    try:
        try:
            ast_.store_from_setting(None)
            refused = False
        except ast_.StoreError:
            refused = True
        check(refused, "nothing set and no local default: refused, never a home-directory guess")
    finally:
        if saved is not None:
            os.environ[ast_.STORE_ENV] = saved
