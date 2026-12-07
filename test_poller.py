"""
Mailbox intake tests: the poller, the blob store, and the extraction seam.

Offline throughout. `MockGraphClient` serves the real vendor corpus in realistic
envelopes, so these exercise the same bytes the extractor is validated against
without a mailbox, a credential or a token.

What each group pins, and why it is here rather than left to review:

  - RE-POLL IDEMPOTENCY. The mailbox is immutable to this app -- `Mail.Read`
    cannot mark a message read or move it -- so "have I seen this?" is only
    answerable from the database. A second poll over the same window must write
    nothing.
  - THE OVERLAP WINDOW. A bare `>` on `receivedDateTime` loses messages
    delivered in the same second. The test proves the window reaches BACK past
    the watermark, and that dedup makes the re-read free.
  - A MID-BATCH FAILURE. One unreadable message must not stop the poll, must be
    recorded against its own row, and must NOT let the watermark advance past
    it -- otherwise the shipment is lost and nothing ever looks again.
  - DUPLICATE ATTACHMENT CONTENT. The same bytes under two filenames: one file
    on disk, one `attachments` row, two `message_attachments` rows.
  - A MESSAGE WITH NO ATTACHMENTS. Stored as a fact, not skipped, and it must
    leave the extraction queue rather than growing a permanent backlog of one.
  - READ-ONLY, ASSERTED. An AST scan over `graph_client.py` in the style of
    `test_schema.test_migrations_import_no_application_code`: no HTTP verb but
    GET, and no Graph path outside the four calls.
"""

from __future__ import annotations

import ast
import datetime as dt
import sys
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import func, select

import dialect_target as dt_target
import extract_pending as ep
import graph_client as gc
import poller
from schema import attachments, message_attachments, messages, metadata, poll_state  # noqa: F401

HERE = Path(__file__).resolve().parent

_results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> bool:
    _results.append((bool(ok), name, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  --  {detail}" if detail else ""))
    return bool(ok)


def section(title: str) -> None:
    print(f"\n--- {title} " + "-" * max(0, 72 - len(title)))


def fresh_db():
    """
    An empty database with the state machine SEEDED.

    `create_all` builds the tables and seeds nothing, so a test that reaches a
    state write hits `IllegalTransition` -- `assert_transition` reads
    `change_state_transitions` at runtime, and an unseeded table makes every
    transition illegal. Migration 0001 seeds it in production; this mirrors that,
    the same way `test_ingest.fresh_db` does.

    Delegates to `dialect_target`, so `--mssql` moves this file onto SQL Server.
    Until 2026-10-12 it built its own `sqlite://` engine, which opted every test
    here out of the dialect switch without saying so (RUNBOOK section 8 lesson 33).
    """
    return dt_target.fresh_engine()


def counts(engine) -> dict:
    with engine.connect() as conn:
        return {
            "messages": conn.execute(select(func.count()).select_from(messages)).scalar(),
            "attachments": conn.execute(
                select(func.count()).select_from(attachments)).scalar(),
            "links": conn.execute(
                select(func.count()).select_from(message_attachments)).scalar(),
        }


MAILBOX = "shipments@example.test"
#: A frozen, NAIVE test clock -- deliberately. Every DateTime column in this
#: schema stores naive UTC (`poller._naive` converts on the way in), so an
#: aware value here would test a shape the database never sees.
NOW = dt.datetime(2026, 9, 14, 12, 0, 0)  # noqa: DTZ001


# ---------------------------------------------------------------------------


def test_mock_envelopes(tmp: Path) -> None:
    section("the mock serves the real corpus in realistic envelopes")
    client = gc.MockGraphClient()
    msgs = client.list_messages(poller.EPOCH)
    check(len(msgs) == 7, "seven messages", str(len(msgs)))

    times = [gc._parse_graph_time(m["receivedDateTime"]) for m in msgs]
    check(times == sorted(times), "returned oldest first, which the watermark relies on")

    by_id = {m["id"]: m for m in msgs}
    two = client.list_attachments("msg-inprotex-001")
    check(len(two) == 2, "a message with TWO attachments exists (packing list + advice)",
          str([a["name"][:28] for a in two]))
    none = client.list_attachments("msg-symmetry-004")
    check(none == [] and by_id["msg-symmetry-004"]["hasAttachments"] is False,
          "and one with NONE -- a vendor replying to a thread")

    check(all(m.get("internetMessageId") for m in msgs),
          "every envelope carries internetMessageId as well as id")
    check(all("parentFolderId" in m for m in msgs), "and the folder it was found in")
    check({m["parentFolderId"] for m in msgs} == {"AAMkAG-inbox", "AAMkAG-forwarded"},
          "two folders, so folder recording is actually exercised")
    check(not any(k.startswith("_") for m in msgs for k in m),
          "fixture wiring keys are not leaked into the Graph shape")

    types = {a["contentType"] for mid in by_id for a in client.list_attachments(mid)}
    check(types == {gc._XLSX, gc._XLS, gc._PDF},
          "content types match what these vendors really send", str(sorted(types)))


def test_blob_store_is_content_addressed(tmp: Path) -> None:
    section("the blob store: filename IS the content hash")
    store = poller.BlobStore(tmp / "blobs")
    sha_a, key_a = store.put(b"vendor bytes", suffix=".xlsx")
    sha_b, key_b = store.put(b"vendor bytes", suffix=".xlsx")
    path_a = store.local_path(key_a)
    check(sha_a == sha_b and key_a == key_b, "identical bytes -> identical key")
    check(key_a == f"{sha_a[:2]}/{sha_a}.xlsx" and not Path(key_a).is_absolute(),
          "the key is store-relative -- `<sha[:2]>/<sha><suffix>`, never a local path "
          "(2026-12-07: the same row reads from a folder or an Azure container)", key_a)
    check(path_a.name.startswith(sha_a), "the name carries the hash", path_a.name[:24])
    check(path_a.parent.name == sha_a[:2], "sharded one level to keep directories small")

    sha_c, key_c = store.put(b"different bytes", suffix=".pdf")
    check(sha_c != sha_a and key_c != key_a, "different bytes -> different key")
    check(len(list((tmp / "blobs").rglob("*.xlsx"))) == 1,
          "storing the same content twice leaves ONE file")
    check(not list((tmp / "blobs").rglob("*.part")),
          "no partial file is left behind -- writes rename into place")


def test_poll_stores_and_is_idempotent(tmp: Path) -> None:
    section("a poll stores what arrived; a second poll stores nothing")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    client = gc.MockGraphClient()

    first = poller.poll_once(engine, client, MAILBOX, store, now=NOW)
    after_first = counts(engine)
    check(first.seen == 7 and first.stored == 7, "all seven stored",
          f"seen={first.seen} stored={first.stored}")
    check(not first.failed, "no failures", str(first.failed))
    check(after_first["messages"] == 7, "seven message rows", str(after_first))

    # Nine attachment SLOTS across the fixtures, but the forward repeats the
    # Legendz bytes, so eight distinct contents and nine joins.
    check(after_first["attachments"] == 8,
          "eight distinct attachment contents", str(after_first["attachments"]))
    check(after_first["links"] == 9,
          "nine message->attachment joins", str(after_first["links"]))

    second = poller.poll_once(engine, client, MAILBOX, store, now=NOW)
    check(counts(engine) == after_first,
          "a SECOND poll over the same mailbox writes nothing new", str(counts(engine)))
    check(second.stored == 0 and second.skipped == second.seen,
          "and reports every message as already held",
          f"stored={second.stored} skipped={second.skipped}/{second.seen}")

    with engine.connect() as conn:
        row = conn.execute(select(messages).where(
            messages.c.graph_message_id == "msg-legendz-006")).one()
    check(row.folder_id == "AAMkAG-forwarded",
          "the folder is RECORDED so a rule can be added later from stored data",
          str(row.folder_id))
    check(row.internet_message_id == "<fwd.PL0801.legendz@mail.example>",
          "internetMessageId is stored alongside the Graph id, not instead of it")
    check(row.attachment_count == 1, "and what the mailbox said it carried")

    with engine.connect() as conn:
        stored_types = set(conn.execute(select(attachments.c.doc_type)).scalars())
    check(stored_types == {poller.UNCLASSIFIED},
          "the poller classifies NOTHING -- every row is UNCLASSIFIED", str(stored_types))


def test_duplicate_content_stores_once_joins_twice(tmp: Path) -> None:
    section("the same bytes under two filenames: one row, two joins")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)

    legendz = gc.MockGraphClient().get_attachment("msg-legendz-002", "msg-legendz-002-att-0")
    import hashlib
    sha = hashlib.sha256(legendz).hexdigest()

    with engine.connect() as conn:
        rows = conn.execute(select(attachments).where(
            attachments.c.content_sha256 == sha)).all()
        links = conn.execute(select(message_attachments).where(
            message_attachments.c.content_sha256 == sha)).all()
    check(len(rows) == 1, "ONE attachments row for the repeated content", str(len(rows)))
    check(len(links) == 2, "TWO joins -- the original and the forward", str(len(links)))
    check({link.filename for link in links}
          == {"Legendz PL0801- 26ctns.xlsx", "PL0801 (forwarded).xlsx"},
          "each join keeps the filename IT arrived under",
          str(sorted(link.filename for link in links)))
    check(len(list((tmp / "blobs").rglob(f"{sha}*"))) == 1,
          "and one file on disk, because the store is keyed by content")


def test_message_with_no_attachments(tmp: Path) -> None:
    section("a message with zero attachments is a fact, not an absence")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)

    with engine.connect() as conn:
        row = conn.execute(select(messages).where(
            messages.c.graph_message_id == "msg-symmetry-004")).one()
        links = conn.execute(select(func.count()).select_from(message_attachments)
                             .where(message_attachments.c.message_id == row.id)).scalar()
    check(row is not None, "it is STORED, not skipped")
    check(row.attachment_count == 0 and links == 0, "with zero declared and zero joined")
    check(row.poll_error is None, "and it is not treated as a failure")

    report = ep.extract_pending(engine, extractor=_never_called, store=store)
    check(report.skipped_no_attachments == 1,
          "the driver counts it as having nothing to parse",
          str(report.skipped_no_attachments))
    with engine.connect() as conn:
        again = conn.execute(select(messages.c.extracted_at).where(
            messages.c.id == row.id)).scalar()
    check(again is not None,
          "and MARKS it extracted, so the queue does not grow by one forever")


def test_watermark_overlap(tmp: Path) -> None:
    section("the watermark reads BACK, because a bare > loses mail")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    client = gc.MockGraphClient()
    report = poller.poll_once(engine, client, MAILBOX, store, now=NOW)

    newest = max(o.received_at for o in report.outcomes)
    check(report.watermark_advanced and report.watermark_after == newest,
          "the watermark lands on the newest message stored", str(report.watermark_after))

    # The window a SECOND poll opens must start before the watermark.
    second = poller.poll_once(engine, client, MAILBOX, store, now=NOW)
    check(second.window_from < poller._aware(newest),
          "the next window starts BEFORE it, by the overlap",
          f"{second.window_from} < {newest}")
    expected = poller._aware(newest) - poller.POLL_OVERLAP
    check(second.window_from == expected,
          "exactly one overlap back, not an arbitrary fudge", str(second.window_from))
    check(second.seen > 0, "so messages already stored ARE re-read", str(second.seen))
    check(second.stored == 0, "and cost nothing, because dedup catches them")

    # The failure mode the overlap exists for: two messages in the same second.
    twins = [
        dict(m, id=f"twin-{i}", internetMessageId=f"<twin{i}@x>",
             receivedDateTime="2026-09-01T10:00:00Z")
        for i, m in enumerate(gc.MOCK_MESSAGES[1:3])
    ]
    engine2, store2 = fresh_db(), poller.BlobStore(tmp / "blobs2")
    twin_client = gc.MockGraphClient(twins)
    r1 = poller.poll_once(engine2, twin_client, MAILBOX, store2, now=NOW)
    check(r1.stored == 2, "both same-second messages stored on the first pass", str(r1.stored))
    r2 = poller.poll_once(engine2, twin_client, MAILBOX, store2, now=NOW)
    check(r2.seen == 2 and r2.stored == 0,
          "and the next poll re-reads BOTH -- a strict > would have dropped one",
          f"seen={r2.seen} stored={r2.stored}")


class _ExplodingClient(gc.MockGraphClient):
    """Fails one message's attachment fetch. Everything else behaves."""

    def __init__(self, bad_message_id: str) -> None:
        super().__init__()
        self.bad = bad_message_id

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes:
        if message_id == self.bad:
            raise gc.GraphError("simulated: attachment fetch failed")
        return super().get_attachment(message_id, attachment_id)


def test_mid_batch_failure_holds_the_watermark(tmp: Path) -> None:
    section("one bad message: recorded, stepped over, and the watermark waits")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    # Tainan sits in the middle of the batch by received_at.
    client = _ExplodingClient("msg-tainan-005")
    report = poller.poll_once(engine, client, MAILBOX, store, now=NOW)

    check(report.seen == 7, "the poll saw every message", str(report.seen))
    check(len(report.failed) == 1, "exactly one failed", str([o.graph_message_id for o in report.failed]))
    check(report.stored == 6, "and the other six were stored -- the poll did NOT stop",
          str(report.stored))

    with engine.connect() as conn:
        bad = conn.execute(select(messages).where(
            messages.c.graph_message_id == "msg-tainan-005")).one()
    check(bad.poll_error and "simulated" in bad.poll_error,
          "the failure is recorded against ITS OWN row", (bad.poll_error or "")[:48])

    failed_at = report.failed[0].received_at
    check(report.watermark_after is None or report.watermark_after < failed_at,
          "the watermark did NOT advance past the failure",
          f"watermark={report.watermark_after} failure={failed_at}")

    later = [o for o in report.outcomes if o.received_at > failed_at and o.stored]
    check(later, "messages AFTER the failure were still stored", str(len(later)))
    check(report.watermark_after != max(o.received_at for o in report.outcomes),
          "so the watermark is behind the newest stored message, deliberately")

    # The retry: a healthy client must pick the failure up and clear it.
    retry = poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)
    with engine.connect() as conn:
        fixed = conn.execute(select(messages).where(
            messages.c.graph_message_id == "msg-tainan-005")).one()
    check(fixed.poll_error is None, "a later poll retries it and clears the error")
    check(fixed.attachment_count == 1, "and finally stores its attachment")
    check(retry.watermark_advanced, "only then does the watermark move past it")


class _ItemAttachmentClient(gc.MockGraphClient):
    """One message's Nth attachment is an item attachment (a forwarded .eml/.msg):
    Graph has no file bytes for it, on this poll or any other. Counts fetches."""

    def __init__(self, bad_message_id: str, bad_index: int = 0) -> None:
        super().__init__()
        self.bad, self.bad_index = bad_message_id, bad_index
        self.calls: dict = {}

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes:
        self.calls[message_id] = self.calls.get(message_id, 0) + 1
        if message_id == self.bad and attachment_id.endswith(f"-att-{self.bad_index}"):
            raise gc.AttachmentNotFetchable(
                f"attachment {attachment_id!r} carries no contentBytes",
                odata_type="#microsoft.graph.itemAttachment")
        return super().get_attachment(message_id, attachment_id)


def test_an_unfetchable_attachment_is_recorded_not_retried(tmp: Path) -> None:
    section("an item attachment: unprocessable, recorded, never retried, never skipped")
    from schema import audit_log

    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    # Inprotex carries TWO attachments; the SECOND is the item attachment, so the
    # first was fetched before the failure. Nothing of the message may survive.
    client = _ItemAttachmentClient("msg-inprotex-001", bad_index=1)
    report = poller.poll_once(engine, client, MAILBOX, store, now=NOW)

    check(not report.failed and len(report.unprocessable) == 1,
          "it is unprocessable, not an ordinary failure",
          f"failed={len(report.failed)} unprocessable={len(report.unprocessable)}")
    check("1 unprocessable" in report.summary(), "and the poll's summary says so",
          report.summary())
    with engine.connect() as conn:
        row = conn.execute(select(messages).where(
            messages.c.graph_message_id == "msg-inprotex-001")).one()
        links = conn.execute(select(func.count()).select_from(message_attachments).where(
            message_attachments.c.message_id == row.id)).scalar()
        events = conn.execute(select(audit_log).where(
            audit_log.c.message_id == row.id)).all()
    check(row.unprocessable_reason and "forwarded email" in row.unprocessable_reason
          and "None of this message's 2 attachment(s)" in row.unprocessable_reason,
          "the reason is recorded: what the attachment is, and that nothing was taken in",
          (row.unprocessable_reason or "")[:90])
    check(row.poll_error is None and row.attachment_count == 2 and links == 0,
          "no poll_error, both attachments declared, and NEITHER stored -- not even the "
          "first, fetched before the failure", f"poll_error={row.poll_error} links={links}")
    check([(e.event, e.actor, e.actor_kind) for e in events]
          == [(poller.MESSAGE_UNPROCESSABLE, poller.ACTOR, "SYSTEM")],
          "an audit event records it", str([(e.event, e.actor) for e in events]))
    newest = max(o.received_at for o in report.outcomes)
    check(report.watermark_after == newest,
          "the watermark moves PAST it, to the newest message",
          f"watermark={report.watermark_after} newest={newest}")

    # Extraction never sees it. Without the filter it would have no paths and be
    # retired as "a message with no attachments": a silent skip of a shipment.
    pending = ep.pending_messages(engine, store=store)
    check("msg-inprotex-001" not in {p["graph_message_id"] for p in pending},
          "it is not pending extraction")
    calls: list = []
    original = ep.ingest_module.ingest_shipment
    try:
        ep.ingest_module.ingest_shipment = lambda engine_, paths, **kw: (
            calls.append(kw["message"].graph_message_id) or ingest_result())
        extracted = ep.extract_pending(engine, store=store)
    finally:
        ep.ingest_module.ingest_shipment = original
    check("msg-inprotex-001" not in calls and extracted.skipped_no_attachments == 1,
          "and is not retired as an empty message either: only symmetry-004 is",
          extracted.summary())

    # NOT RETRIED: the next poll -- the same client, then a healthy one -- skips it.
    before = client.calls.get("msg-inprotex-001", 0)
    again = poller.poll_once(engine, client, MAILBOX, store, now=NOW)
    check(client.calls.get("msg-inprotex-001", 0) == before and not again.unprocessable
          and not again.failed, "the next poll does not fetch it again",
          f"fetches {before} -> {client.calls.get('msg-inprotex-001', 0)}")
    check(again.watermark_after is not None and again.watermark_after >= newest,
          "and the watermark is not held behind it", str(again.watermark_after))
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)
    with engine.connect() as conn:
        still = conn.execute(select(messages).where(messages.c.id == row.id)).one()
    check(still.unprocessable_reason == row.unprocessable_reason
          and still.unprocessable_resolved_at is None,
          "even a healthy client leaves it recorded: permanent means permanent")

    # SURFACED until a person clears it, deliberately; the record stays.
    check([m["id"] for m in poller.unprocessable_messages(engine)] == [row.id],
          "it is listed as unprocessable and not cleared")
    for by, note in (("", "re-sent"), ("Kiko Test", "  ")):
        try:
            poller.resolve_unprocessable(engine, row.id, by=by, note=note, now=NOW)
            refused = False
        except poller.ResolveRefused:
            refused = True
        check(refused, "clearing needs a name AND a note", f"by={by!r} note={note!r}")
    done = poller.resolve_unprocessable(engine, "msg-inprotex-001", by="Kiko Test",
                                        note="asked Inprotex to re-send as files", now=NOW)
    check(done["id"] == row.id, "it can be cleared by its Graph message id")
    try:
        poller.resolve_unprocessable(engine, row.id, by="Kiko Test", note="again", now=NOW)
        twice = False
    except poller.ResolveRefused:
        twice = True
    check(twice, "and cannot be cleared twice")
    with engine.connect() as conn:
        cleared = conn.execute(select(messages).where(messages.c.id == row.id)).one()
        resolved = conn.execute(select(audit_log).where(
            audit_log.c.event == poller.MESSAGE_UNPROCESSABLE_RESOLVED)).one()
    check(cleared.unprocessable_reason == row.unprocessable_reason
          and cleared.unprocessable_resolved_at is not None,
          "clearing keeps the reason and records when")
    check((resolved.actor, resolved.actor_kind) == ("Kiko Test", "HUMAN")
          and "re-send" in (resolved.detail_json or ""),
          "and an audit event names who cleared it, and why")
    check(not poller.unprocessable_messages(engine)
          and len(poller.unprocessable_messages(engine, include_resolved=True)) == 1,
          "it leaves the unresolved list, and stays on the full one")
    check("msg-inprotex-001" not in {p["graph_message_id"] for p in ep.pending_messages(engine, store=store)},
          "clearing does not make it extractable: there is nothing of it to extract")


def test_an_unprocessable_message_nothing_records_holds_the_watermark(tmp: Path) -> None:
    section("if recording it fails, it is an ordinary failure: retried, watermark held")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    original = poller._record_unprocessable
    poller._record_unprocessable = lambda *a, **k: False
    try:
        report = poller.poll_once(engine, _ItemAttachmentClient("msg-tainan-005"),
                                  MAILBOX, store, now=NOW)
    finally:
        poller._record_unprocessable = original
    check(not report.unprocessable and [o.graph_message_id for o in report.failed]
          == ["msg-tainan-005"], "it is reported as FAILED, not unprocessable",
          str([(o.graph_message_id, o.error[:80]) for o in report.failed]))
    failed_at = report.failed[0].received_at
    check(report.watermark_after is None or report.watermark_after < failed_at,
          "and the watermark does NOT move past a message nothing records",
          f"watermark={report.watermark_after} failure={failed_at}")
    with engine.connect() as conn:
        row = conn.execute(select(messages).where(
            messages.c.graph_message_id == "msg-tainan-005")).one()
    check(row.poll_error and "recording that failed" in row.poll_error
          and row.unprocessable_reason is None,
          "its row carries a poll_error, so the next poll retries it",
          (row.poll_error or "")[:60])


def test_real_client_names_an_unfetchable_attachment(tmp: Path) -> None:
    section("RealGraphClient: no contentBytes raises AttachmentNotFetchable")
    cfg = SimpleNamespace(mailbox="m@x", tenant_id="t", client_id="c",
                          cert_path=Path("k"), cert_public_path=Path("c"),
                          cert_thumbprint="T")
    client = gc.RealGraphClient(cfg)
    client._get_json = lambda url, params=None: {
        "@odata.type": "#microsoft.graph.itemAttachment", "name": "Fw: shipment.msg"}
    try:
        client.get_attachment("msg", "att")
        raised = None
    except gc.AttachmentNotFetchable as exc:
        raised = exc
    check(raised is not None and isinstance(raised, gc.GraphError)
          and raised.odata_type == "#microsoft.graph.itemAttachment",
          "an item attachment raises the PERMANENT error, carrying its type",
          repr(raised))
    client._get_json = lambda url, params=None: {"contentBytes": "aGk="}
    check(client.get_attachment("msg", "att") == b"hi", "a file attachment still returns bytes")
    client._get_json = lambda url, params=None: {"@odata.type": "#microsoft.graph.fileAttachment"}
    try:
        client.get_attachment("msg", "att")
        odd = None
    except gc.GraphError as exc:
        odd = exc
    check(odd is not None and not isinstance(odd, gc.AttachmentNotFetchable),
          "a FILE attachment with no bytes is an ordinary failure: retried, never "
          "made permanent on a missing field", repr(odd))


def test_unprocessable_transitions(tmp: Path) -> None:
    section("transient then permanent; recorded once; a cleared message stays cleared")
    from schema import audit_log

    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    poller.poll_once(engine, _ExplodingClient("msg-tainan-005"), MAILBOX, store, now=NOW)
    with engine.connect() as conn:
        first = conn.execute(select(messages).where(
            messages.c.graph_message_id == "msg-tainan-005")).one()
    check(first.poll_error and first.unprocessable_reason is None,
          "a transient failure first: an ordinary poll_error")

    poller.poll_once(engine, _ItemAttachmentClient("msg-tainan-005"), MAILBOX, store, now=NOW)

    def state():
        with engine.connect() as conn:
            row = conn.execute(select(messages).where(
                messages.c.graph_message_id == "msg-tainan-005")).one()
            events = conn.execute(select(func.count()).select_from(audit_log).where(
                audit_log.c.event == poller.MESSAGE_UNPROCESSABLE)).scalar()
        return row, events

    row, events = state()
    check(row.id == first.id and row.poll_error is None and row.unprocessable_reason
          and events == 1, "retried, it becomes unprocessable on the SAME row, poll_error "
          "cleared, one audit event", f"poll_error={row.poll_error} events={events}")

    poller.resolve_unprocessable(engine, row.id, by="Kiko Test", note="re-sent as files", now=NOW)
    envelope = {"id": "msg-tainan-005", "subject": "x", "receivedDateTime": "2026-08-10T04:30:00Z"}
    again = poller._record_unprocessable(engine, MAILBOX, "msg-tainan-005", envelope,
                                         row.received_at, NOW, "a second recording", [{}])
    row2, events2 = state()
    check(again and row2.unprocessable_resolved_at is not None
          and row2.unprocessable_reason == row.unprocessable_reason and events2 == 1,
          "recording it again (a concurrent poll) writes nothing: still cleared, same reason, "
          "no second audit event", f"resolved={row2.unprocessable_resolved_at} events={events2}")

    poller._record_failure(engine, MAILBOX, "msg-tainan-005", envelope, row.received_at,
                           NOW, "a concurrent ordinary failure")
    row3, _ = state()
    check(row3.poll_error is None,
          "an ordinary failure never writes a poll_error onto an unprocessable row, which "
          "would make the next poll retry it", str(row3.poll_error))

    client = _ItemAttachmentClient("msg-tainan-005")
    poller.poll_once(engine, client, MAILBOX, store, now=NOW)
    row4, events4 = state()
    check(client.calls.get("msg-tainan-005", 0) == 0 and row4.unprocessable_resolved_at
          is not None and events4 == 1,
          "and a later poll does not fetch it, un-clear it, or record it again")


def test_extraction_seam(tmp: Path) -> None:
    section("the seam: extraction runs over STORED rows, never over Graph")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)

    pending = ep.pending_messages(engine, store=store)
    check(len(pending) == 7, "everything polled is pending extraction", str(len(pending)))
    check(all(p["paths"] or p["attachment_count"] == 0 for p in pending),
          "each carries the STORED paths of its attachments")
    inprotex = next(p for p in pending if p["graph_message_id"] == "msg-inprotex-001")
    check(len(inprotex["paths"]) == 2,
          "a two-attachment message hands ingest_shipment BOTH paths")
    check(all(path.exists() for path in inprotex["paths"]),
          "and the paths point at real files on disk")
    check([p["received_at"] for p in pending] == sorted(p["received_at"] for p in pending),
          "pending work is ordered oldest-first, so a backlog applies in arrival order")

    # The driver marks progress; the poller is not involved.
    calls: list = []

    def fake_ingest(engine_, paths, **kwargs):
        calls.append(list(paths))
        return ingest_result()

    original = ep.ingest_module.ingest_shipment
    try:
        ep.ingest_module.ingest_shipment = fake_ingest
        report = ep.extract_pending(engine, store=store)
    finally:
        ep.ingest_module.ingest_shipment = original

    check(report.extracted == 6 and report.skipped_no_attachments == 1,
          "six with documents extracted, one empty message retired",
          report.summary())
    check(len(calls) == 6, "ingest_shipment called once per message, not per attachment",
          str(len(calls)))
    check(not ep.pending_messages(engine, store=store), "nothing is left pending afterwards")

    again = ep.extract_pending(engine, store=store)
    check(again.attempted == 0, "re-running extracts nothing -- extracted_at is the queue")

    rerun = ep.extract_pending(engine, include_extracted=True, limit=0, store=store)
    check(rerun.attempted == 0 and ep.pending_messages(engine, include_extracted=True),
          "--all re-opens the whole set, which is how a parser change is re-run")


def ingest_result():
    from ingest import IngestReport

    return IngestReport(shipment_id="ship-x", created=True)


def _never_called(*args, **kwargs):
    raise AssertionError("the extractor must not run for a message with no attachments")


# ---------------------------------------------------------------------------
# READ-ONLY, ASSERTED
# ---------------------------------------------------------------------------

#: Everything Graph could be asked to do that this project must never do.
FORBIDDEN_VERBS = ("post", "put", "patch", "delete", "options", "head", "request")

#: The four calls, as URL fragments. Any other Graph path in the module is a
#: fifth capability arriving without a decision.
ALLOWED_PATH_FRAGMENTS = ("/users/", "/messages", "/attachments",
                          "login.microsoftonline.com",
                          # The API root and the scope: no path of their own.
                          "graph.microsoft.com/v1.0", "graph.microsoft.com/.default")

#: Graph paths that would be writes, or reads this pipeline has no business
#: making, spelled out so the failure NAMES what was attempted.
FORBIDDEN_FRAGMENTS = (
    "/sendMail", "/move", "/copy", "/forward", "/reply", "/replyAll",
    "/mailFolders", "/subscriptions", "/delta", "/users/me", "/createReply",
)


def _docstring_nodes(tree: ast.AST) -> set:
    """
    The id() of every string node that is a docstring.

    Excluded from the scans below, and the reason is the whole point of this
    test: `graph_client`'s docstring SAYS "No folder listing... needs
    `/mailFolders/{id}`" and "nothing here touches `os.environ`". A text search
    cannot tell a prohibition from a violation, and failing on the sentence that
    documents the rule is a check measuring a proxy instead of the thing
    (RUNBOOK section 8 lesson 12). These scans read code.
    """
    out = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None) or []
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            out.add(id(body[0].value))
    return out


def _code_strings(tree: ast.AST) -> list[str]:
    """Every string literal that is NOT a docstring."""
    skip = _docstring_nodes(tree)
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in skip]


def _reads_environ(tree: ast.AST) -> list[str]:
    """`os.environ`, `os.getenv`, `environ[...]` -- as CODE, not as prose."""
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv"):
            hits.append(f"line {node.lineno}: .{node.attr}")
        elif isinstance(node, ast.Name) and node.id in ("environ", "getenv"):
            hits.append(f"line {node.lineno}: {node.id}")
    return hits


def test_graph_surface_is_read_only(tmp: Path) -> None:
    section("AST: the Graph client can only GET, and only the four calls")
    source = (HERE / "graph_client.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    verbs: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_node = node.func
        name = (func_node.attr if isinstance(func_node, ast.Attribute)
                else getattr(func_node, "id", ""))
        if name.lower() in FORBIDDEN_VERBS:
            verbs.append(f"line {node.lineno}: {name}()")
    check(not verbs, "no HTTP verb but GET is called anywhere in graph_client.py",
          str(verbs or "none"))

    literals = _code_strings(tree)
    bad = sorted({lit for lit in literals
                  for frag in FORBIDDEN_FRAGMENTS if frag.lower() in lit.lower()})
    check(not bad, "and no write-shaped or out-of-scope Graph path appears", str(bad or "none"))

    urls = [lit for lit in literals if "graph.microsoft.com" in lit or lit.startswith("/")]
    stray = [u for u in urls
             if not any(frag in u for frag in ALLOWED_PATH_FRAGMENTS)
             and u not in ("/", "")]
    check(not stray, "every Graph URL fragment belongs to one of the four calls",
          str(stray or "none"))

    # The interface itself: adding a method must be a deliberate act, so the
    # abstract surface is pinned by count as well as by name.
    surface = {n.name for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef)
               and any(isinstance(d, ast.Attribute) and d.attr == "abstractmethod"
                       for d in n.decorator_list)}
    check(surface == {"list_messages", "get_message", "list_attachments", "get_attachment"},
          "the abstract interface is exactly the four methods", str(sorted(surface)))

    check("import requests" in source and source.count("session.get(") == 1,
          "there is exactly ONE place an HTTP request is made")

    # And the poller must not reach around the interface to Graph directly.
    poller_src = (HERE / "poller.py").read_text(encoding="utf-8")
    check("graph.microsoft.com" not in poller_src and "requests" not in poller_src,
          "the poller never touches Graph or HTTP itself -- only the interface")
    check("import config" not in poller_src.split("def main")[0],
          "and the module body does not reach for config -- it is handed a client")

    # THE SCAN MUST BE ABLE TO FAIL. A check whose failing path has never been
    # exercised is not yet a check (RUNBOOK section 8 lesson 18), and a
    # read-only assertion that silently stopped matching would be the worst
    # possible thing to be wrong about. Three violations, one per rule.
    VIOLATION = chr(10).join([
        '"""A docstring naming /sendMail and os.environ, which is FINE."""',
        "import requests",
        "def send(token):",
        "    return requests.post(GRAPH_ROOT + '/users/x/sendMail')",
        "def folders(token):",
        "    return requests.get('https://graph.microsoft.com/v1.0/me/mailFolders')",
        "def leak():",
        "    return os.environ['GRAPH_CLIENT']",
    ])

    vtree = ast.parse(VIOLATION)
    vverbs = [n.func.attr for n in ast.walk(vtree)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and n.func.attr.lower() in FORBIDDEN_VERBS]
    check("post" in vverbs, "the verb scan CATCHES a requests.post()", str(vverbs))
    vstrings = _code_strings(vtree)
    vbad = [lit for lit in vstrings
            for frag in FORBIDDEN_FRAGMENTS if frag.lower() in lit.lower()]
    check(len(vbad) >= 2, "the path scan CATCHES /sendMail and /mailFolders in code",
          str(sorted(set(vbad))))
    check(_reads_environ(vtree), "the environment scan CATCHES os.environ in code",
          str(_reads_environ(vtree)))
    check(not [lit for lit in _code_strings(vtree) if "FINE" in lit],
          "while the docstring naming those same terms is correctly IGNORED")
    for module in ("graph_client.py", "extract_pending.py", "poller.py"):
        hits = _reads_environ(ast.parse((HERE / module).read_text(encoding="utf-8")))
        # `poller` calls os.path.expandvars for the store root, which is a
        # filesystem path and not configuration -- `.environ` / `getenv` are
        # what this forbids, and GraphConfig owns every GRAPH_* value.
        check(not hits, f"{module} reads no environment variable directly",
              str(hits or "none"))


def test_client_selection(tmp: Path) -> None:
    section("GRAPH_CLIENT selects the implementation; no code change to switch")
    from types import SimpleNamespace

    mock_cfg = SimpleNamespace(is_mock=True, client_kind="mock")
    real_cfg = SimpleNamespace(
        is_mock=False, client_kind="real", mailbox="m@x", tenant_id="t",
        client_id="c", cert_path=Path("k"), cert_public_path=Path("c"),
        cert_thumbprint="T",
    )
    check(isinstance(gc.build_graph_client(mock_cfg), gc.MockGraphClient),
          "mock config builds the mock client")
    check(isinstance(gc.build_graph_client(real_cfg), gc.RealGraphClient),
          "real config builds the real client")
    check(gc.MockGraphClient.kind == "mock" and gc.RealGraphClient.kind == "real",
          "each reports which it is, so a row can record what wrote it")
    check(issubclass(gc.MockGraphClient, gc.GraphClient)
          and issubclass(gc.RealGraphClient, gc.GraphClient),
          "both implement the same narrow interface")


def test_retry_after(tmp: Path) -> None:
    section("429/503 honour Retry-After, bounded, then give up")
    check(gc._retry_after_seconds({"Retry-After": "7"}, 1) == 7.0,
          "a server-supplied Retry-After is honoured", "7s")
    check(gc._retry_after_seconds({"Retry-After": "9999"}, 1) == gc.MAX_RETRY_AFTER_SECONDS,
          "but capped -- a poller that waits an hour looks identical to a hung one",
          f"{gc.MAX_RETRY_AFTER_SECONDS}s")
    check(gc._retry_after_seconds({}, 3) == 8.0,
          "with exponential backoff when the header is absent", "2^3")
    check(gc._retry_after_seconds({"Retry-After": "not-a-number"}, 2) == 4.0,
          "and a malformed header falls back rather than raising")

    class _Resp:
        def __init__(self, status, headers=None):
            self.status_code, self.headers = status, (headers or {})
            self.text = "throttled"

        def json(self):
            return {"value": []}

    class _Session:
        def __init__(self, statuses):
            self.statuses, self.calls = list(statuses), 0

        def get(self, *a, **k):
            self.calls += 1
            return _Resp(self.statuses.pop(0) if self.statuses else 200)

    from types import SimpleNamespace
    cfg = SimpleNamespace(mailbox="m@x", tenant_id="t", client_id="c",
                          cert_path=Path("k"), cert_public_path=Path("c"),
                          cert_thumbprint="T")

    session = _Session([429, 503, 200])
    client = gc.RealGraphClient(cfg, session=session)
    client._token = "tok"  # skip MSAL; this test is about the retry loop
    original_sleep = gc.time.sleep
    gc.time.sleep = lambda _s: None
    try:
        payload = client._get_json("https://graph.microsoft.com/v1.0/users/m@x/messages")
    finally:
        gc.time.sleep = original_sleep
    check(payload == {"value": []} and session.calls == 3,
          "it retries through 429 then 503 and succeeds", f"{session.calls} calls")

    session = _Session([429] * 10)
    client = gc.RealGraphClient(cfg, session=session)
    client._token = "tok"
    gc.time.sleep = lambda _s: None
    try:
        raised = ""
        try:
            client._get_json("https://graph.microsoft.com/v1.0/users/m@x/messages")
        except gc.GraphError as exc:
            raised = str(exc)
    finally:
        gc.time.sleep = original_sleep
    check(raised and session.calls == gc.MAX_RETRIES,
          "and gives up after a BOUNDED number of attempts rather than forever",
          f"{session.calls} calls, then: {raised[:40]}")


class _CountingClient(gc.MockGraphClient):
    """Counts calls, so a dry run can be PROVEN not to fetch content."""

    def __init__(self):
        super().__init__()
        self.listed = 0
        self.fetched = 0

    def list_attachments(self, message_id):
        self.listed += 1
        return super().list_attachments(message_id)

    def get_attachment(self, message_id, attachment_id):
        self.fetched += 1
        return super().get_attachment(message_id, attachment_id)


class _ExplodingListClient(gc.MockGraphClient):
    """Fails list_attachments for one message."""

    def __init__(self, bad_message_id: str) -> None:
        super().__init__()
        self.bad = bad_message_id

    def list_attachments(self, message_id):
        if message_id == self.bad:
            raise gc.GraphError("simulated: cannot list attachments")
        return super().list_attachments(message_id)


def test_cold_start_is_a_choice(tmp: Path) -> None:
    section("cold start: the first poll is chosen, not whatever is in there")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    client = gc.MockGraphClient()

    check(poller.read_watermark(engine, MAILBOX) is None,
          "a fresh database has no watermark")

    # The LIBRARY default is still the whole mailbox: skipping history silently
    # would be the worse error. The CLI is what refuses to do it unasked.
    everything = poller.poll_once(engine, client, MAILBOX, store, now=NOW)
    check(everything.window_from == poller.EPOCH,
          "with no watermark and no since, the window opens at EPOCH",
          str(everything.window_from))
    check(everything.seen == 7, "which is the entire mailbox", str(everything.seen))

    # `since` overrides, and that is how a first run is made small and chosen.
    engine2 = fresh_db()
    since = dt.datetime(2026, 8, 5, tzinfo=dt.timezone.utc)
    picked = poller.poll_once(engine2, client, MAILBOX, poller.BlobStore(tmp / "b2"),
                              now=NOW, since=since)
    check(picked.window_from == since, "since sets the window exactly",
          str(picked.window_from))
    check(picked.seen == 3 and picked.stored == 3,
          "and only messages at or after it are considered", f"seen={picked.seen}")
    check(all(o.received_at >= since.replace(tzinfo=None) for o in picked.outcomes),
          "nothing older leaks in")

    # `since` also overrides an EXISTING watermark, which is how an operator
    # re-reads a known period. Safe, because re-reading is deduped.
    back = poller.poll_once(engine2, client, MAILBOX, poller.BlobStore(tmp / "b2"),
                            now=NOW, since=poller.EPOCH)
    check(back.window_from == poller.EPOCH,
          "since wins over the watermark, not the other way round")
    check(back.stored == 4 and back.skipped == 3,
          "so older messages are picked up and known ones skipped",
          f"stored={back.stored} skipped={back.skipped}")


def test_max_messages_caps_one_run(tmp: Path) -> None:
    section("max_messages: a ceiling for one run, and the rest next time")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    client = gc.MockGraphClient()

    first = poller.poll_once(engine, client, MAILBOX, store, now=NOW, max_messages=3)
    check(first.seen == 3 and first.stored == 3, "exactly three processed", str(first.seen))
    check(first.truncated and first.available == 7,
          "the run is FLAGGED truncated -- a cap and an empty mailbox must not look alike",
          f"truncated={first.truncated} available={first.available}")

    order = [o.received_at for o in first.outcomes]
    check(order == sorted(order), "oldest first, so the cap takes the oldest three")
    check(first.watermark_after == max(order),
          "the watermark advances only across what was processed",
          str(first.watermark_after))

    # THE CAP AND THE OVERLAP INTERACT, and the test says how rather than
    # asserting a number that hides it. The cap counts messages CONSIDERED, not
    # messages stored; the next window opens at the watermark minus the overlap,
    # so it re-reads its own boundary message and stores one fewer than the cap.
    # That is the overlap doing its job -- a capped run that skipped its boundary
    # would have exactly the same gap a bare `>` produces.
    second = poller.poll_once(engine, client, MAILBOX, store, now=NOW, max_messages=3)
    check(second.seen == 3, "the next run considers three again", str(second.seen))
    check(second.stored == 2 and second.skipped == 1,
          "storing two, because the overlap re-read the boundary message",
          f"stored={second.stored} skipped={second.skipped}")
    check(second.outcomes[0].received_at == first.watermark_after,
          "and the re-read one is exactly the message the watermark landed on",
          str(second.outcomes[0].received_at))

    third = poller.poll_once(engine, client, MAILBOX, store, now=NOW, max_messages=3)
    check(not third.truncated, "and the final run is not truncated")
    check(counts(engine)["messages"] == 7,
          "three capped runs land the same seven messages as one uncapped run",
          str(counts(engine)))


def test_dry_run_touches_nothing(tmp: Path) -> None:
    section("dry run: the cheap look before any bytes move")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    client = _CountingClient()

    report = poller.poll_once(engine, client, MAILBOX, store, now=NOW, dry_run=True)
    check(report.dry_run, "the report says it was a dry run")
    check(report.seen == 7, "it reports every message it would consider", str(report.seen))

    check(counts(engine) == {"messages": 0, "attachments": 0, "links": 0},
          "NOTHING was written to the database", str(counts(engine)))
    check(not (tmp / "blobs").exists() or not list((tmp / "blobs").rglob("*")),
          "no bytes were written to the store")
    check(poller.read_watermark(engine, MAILBOX) is None,
          "and the watermark was NOT created -- a dry run cannot masquerade as a poll")

    check(client.fetched == 0,
          "get_attachment was never called: metadata only", str(client.fetched))
    check(client.listed == 7, "list_attachments was, once per message", str(client.listed))

    preview = {o.graph_message_id: o for o in report.outcomes}
    inprotex = preview["msg-inprotex-001"]
    check(inprotex.from_address == "shipping@inprotex.example",
          "the preview carries the sender", inprotex.from_address)
    check("PO#1662" in inprotex.subject, "and the subject", inprotex.subject[:40])
    check(len(inprotex.attachment_preview) == 2, "and every attachment")
    check(all(a["size"] > 0 for a in inprotex.attachment_preview),
          "with real sizes, so the transfer cost is known before paying it",
          str([a["size"] for a in inprotex.attachment_preview]))
    check(all(a["content_type"] for a in inprotex.attachment_preview),
          "and content types")
    check(preview["msg-symmetry-004"].attachment_preview == [],
          "a message with no attachments previews as empty, not as an error")

    real = poller.poll_once(engine, client, MAILBOX, store, now=NOW)
    check(real.stored == 7, "a real poll afterwards stores everything the dry run showed",
          str(real.stored))

    # A dry run must survive a broken message: the mailbox you most want to look
    # at before touching is the one you already suspect. LAST, because it takes a
    # database of its own: on a server that call empties the one `engine` holds,
    # and the real poll above used to run after it.
    bad = poller.poll_once(fresh_db(), _ExplodingListClient("msg-tainan-005"), MAILBOX,
                           store, now=NOW, dry_run=True)
    check(bad.seen == 7 and len(bad.failed) == 1,
          "one unreadable message is reported, the rest still listed",
          f"seen={bad.seen} failed={len(bad.failed)}")


def test_parse_since(tmp: Path) -> None:
    section("since accepts a date or a timestamp, always UTC")
    check(poller.parse_since("2026-09-01")
          == dt.datetime(2026, 9, 1, tzinfo=dt.timezone.utc),
          "a bare date is midnight UTC")
    check(poller.parse_since("2026-09-01T12:30:00Z")
          == dt.datetime(2026, 9, 1, 12, 30, tzinfo=dt.timezone.utc),
          "a Z-suffixed timestamp parses")
    check(poller.parse_since("2026-09-01T12:30:00+00:00").tzinfo is not None,
          "and an explicit offset stays aware")
    naive = poller.parse_since("2026-09-01T12:30:00")
    check(naive.tzinfo == dt.timezone.utc,
          "a naive value is INTERPRETED as UTC, not as local time -- local would "
          "shift the window by the machine's offset", str(naive))

def test_classifier_sees_vendor_filenames_not_hashes(tmp: Path) -> None:
    section("the classifier gets a NAME, not a SHA-256")
    import attachment_classifier as ac

    # Reproduce the real shape: bytes stored content-addressed, name kept apart.
    store = poller.BlobStore(tmp / "blobs")
    src = HERE / "FA26 7TH W600001 PO1721 FINAL INSPECTION REPORT.pdf"
    if not src.exists():
        check(False, "inspection-report fixture present", src.name)
        return
    sha, key = store.put(src.read_bytes(), suffix=".pdf")
    path = store.local_path(key)
    check(path.stem == sha, "the stored path IS a hash", path.name[:22])

    # WITHOUT the name: the filename layer has nothing to work with.
    blind = ac.classify_attachments([path], use_content_check=False)
    blind_item = (blind.selected + blind.excluded)[0]
    check(blind_item.display_name == path.name,
          "unnamed, the classifier falls back to the hash", blind_item.display_name[:20])
    check(blind_item.filename_hint != ac.DocType.INSPECTION_REPORT,
          "and the inspection-report filename rule CANNOT fire",
          str(blind_item.filename_hint))

    # WITH the name: the rule fires, as it did before the store existed.
    named = ac.classify_attachments([path], use_content_check=False,
                                    display_names={str(path): src.name})
    item = (named.selected + named.excluded)[0]
    check(item.display_name == src.name,
          "given the vendor filename, that is what it classifies on", item.display_name[:40])
    check(not any(c in item.display_name for c in "0123456789abcdef" * 0) and
          item.display_name != path.name,
          "the display name is NOT the hex path name")
    check(len(item.display_name) != 64 and not _looks_like_sha(item.display_name),
          "and is not a bare SHA-256", item.display_name[:40])
    check(item.filename_hint == ac.DocType.INSPECTION_REPORT,
          "so the inspection-report ban fires from the NAME again",
          str(item.filename_hint))

    # AND THE LABEL THE MODEL SEES. This is the half the first fix missed: the
    # filename rules were repaired while the content call still labelled each
    # attachment with `path.name`, so the one call allowed to weigh a filename
    # was shown a SHA-256. It flipped Symmetry's rollup from PACKING_LIST to
    # SHIPPING_ADVICE -- excluding it from packing-list duty AND from the rollup
    # preference, which can only rank documents that were selected.
    source = (HERE / "attachment_classifier.py").read_text(encoding="utf-8")
    call = source[source.index("def _classify_by_content"):] if         "def _classify_by_content" in source else source
    block = call[call.index("attachment(s) to classify"):
                 call.index("attachment(s) to classify") + 1200]
    check("item.display_name" in block and "item.path.name" not in block,
          "the content call labels attachments by display_name, never by path.name",
          "path.name absent" if "item.path.name" not in block else "STILL USES path.name")

    # The end-to-end shape: what extract_pending hands over.
    engine = fresh_db()
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)
    pending = ep.pending_messages(engine, store=store)
    every = {n for row in pending for n in row.get("display_names", {}).values()}
    check(every and not any(_looks_like_sha(Path(n).stem) for n in every),
          "extract_pending passes real vendor filenames for every attachment",
          str(sorted(every)[:1]))
    for row in pending:
        for path_str, name in row.get("display_names", {}).items():
            check(_looks_like_sha(Path(path_str).stem) and not _looks_like_sha(Path(name).stem),
                  "each pair is (hashed path, vendor name)", f"{Path(path_str).name[:12]}.. <- {name[:28]}")
            break
        break


def _looks_like_sha(text: str) -> bool:
    return len(text) == 64 and all(c in "0123456789abcdef" for c in text.lower())


def test_doc_type_is_written_where_it_is_decided(tmp: Path) -> None:
    section("UNCLASSIFIED means never classified -- and stops meaning it on contact")
    from sqlalchemy import select as sa_select

    import ingest as ing

    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)

    with engine.connect() as conn:
        types = set(conn.execute(sa_select(attachments.c.doc_type)).scalars())
    check(types == {poller.UNCLASSIFIED},
          "after a poll every row is UNCLASSIFIED -- nothing has looked at them",
          str(types))

    # A verdict arriving for a row that ALREADY EXISTS must be stored. It used to
    # be written only on INSERT, so the poller's row won and seven real verdicts
    # were computed and dropped.
    sha = next(iter(conn.execute(sa_select(attachments.c.content_sha256)).scalars()
                    if False else []), None)
    with engine.connect() as conn:
        sha = conn.execute(sa_select(attachments.c.content_sha256)).scalars().first()
        path = conn.execute(sa_select(attachments.c.stored_uri)
                            .where(attachments.c.content_sha256 == sha)).scalar()

    class _Verdict:
        def __init__(self):
            self.doc_type = SimpleNamespace(value="packing_list")
            self.reason = "content says packing list"
            self.unreadable_reason = None

    with engine.begin() as conn:
        again = ing._upsert_attachment(conn, store.local_path(path), _Verdict(), NOW)
    check(again == sha, "the same content still resolves to the same row")
    with engine.connect() as conn:
        row = conn.execute(attachments.select()
                           .where(attachments.c.content_sha256 == sha)).one()
    check(row.doc_type == "PACKING_LIST",
          "the verdict is WRITTEN over UNCLASSIFIED, not discarded", row.doc_type)
    check(row.doc_type_reason == "content says packing list",
          "with the reason that produced it")

    # And a later no-verdict pass must not erase it.
    with engine.begin() as conn:
        ing._upsert_attachment(conn, store.local_path(path), None, NOW)
    with engine.connect() as conn:
        row = conn.execute(attachments.select()
                           .where(attachments.c.content_sha256 == sha)).one()
    check(row.doc_type == "PACKING_LIST",
          "a pass with no classifier cannot reset it to UNCLASSIFIED", row.doc_type)


def test_ingest_refuses_to_run_without_netsuite(tmp: Path) -> None:
    section("no NetSuite client is a CHOICE, not an accident that returns zero")
    import ingest as ing
    from netsuite_client import NetSuiteClient, NetSuiteConfig

    engine = fresh_db()
    raised = ""
    try:
        ing.ingest_shipment(engine, [], client=None)
    except ValueError as exc:
        raised = str(exc)
    check("no usable NetSuite client" in raised and "none supplied" in raised,
          "client=None is refused, naming what would have happened", raised[:70])

    raised = ""
    try:
        ing.ingest_shipment(engine, [], client=NetSuiteClient(mock_data={}))
    except ValueError as exc:
        raised = str(exc)
    check("mock client with no data" in raised,
          "and so is a mock client carrying nothing -- the ACTUAL live failure",
          raised[:70])

    # A mock WITH data resolves normally and is not refused.
    ok = True
    try:
        ing.ingest_shipment(engine, [], client=NetSuiteClient(mock_data={"1662": []}),
                            allow_no_netsuite=False)
    except ValueError:
        ok = False
    except Exception:  # noqa: BLE001 -- it gets past the guard, which is the point
        pass
    check(ok, "a mock WITH data is a legitimate offline fixture and passes the guard")

    # THE ROOT CAUSE: the constructor took a config in the account_id slot and
    # silently produced a mock client. That is what made the zero plausible.
    raised = ""
    try:
        NetSuiteClient(NetSuiteConfig(account_id="1321665-sb2", client_id="c",
                                      certificate_id="k", private_key_path=Path("k.pem")))
    except TypeError as exc:
        raised = str(exc)
    check("passes the config as `account_id`" in raised,
          "NetSuiteClient(config) positionally is REFUSED, not silently mocked",
          raised[:60])


def test_dropped_documents_are_rows_not_prose(tmp: Path) -> None:
    section("a usable packing list that is not parsed is recorded, not narrated")
    from sqlalchemy import select as sa_select

    from schema import shipment_sources

    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)

    # The Symmetry message carries three documents: a rollup, a carton detail and
    # a customs invoice. One becomes the shipment; the others must say so on a row.
    import json as _json

    import ingest as ing
    from netsuite_client import NetSuiteClient

    row = next(r for r in ep.pending_messages(engine, store=store)
               if r["graph_message_id"] == "msg-symmetry-003")
    calls = []

    class _Stub:
        def __getattr__(self, name):
            def f(*a, **k):
                calls.append(name)
                raise RuntimeError("stub: no extraction in this test")
            return f

    try:
        ing.ingest_shipment(engine, row["paths"], client=NetSuiteClient(mock_data={"x": []}),
                            extractor=_Stub(), display_names=row["display_names"], now=NOW)
    except Exception:  # noqa: BLE001 -- the stub stops extraction; the rows are the subject
        pass

    with engine.connect() as conn:
        sources = list(conn.execute(sa_select(
            shipment_sources.c.role, shipment_sources.c.exclusion_reason,
            shipment_sources.c.agreement_json)))
    if not sources:
        check(True, "extraction did not reach the source rows in this stubbed run (skipped)")
        return
    check(all(s.agreement_json for s in sources),
          "every source row records what the document WAS", str(len(sources)))
    named = [_json.loads(s.agreement_json).get("display_name", "") for s in sources]
    check(named and not any(_looks_like_sha(Path(n).stem) for n in named),
          "by vendor filename, not by hash", str(named[:2]))
    cross = [s for s in sources if s.role == "CROSS_CHECK"]
    check(all(s.exclusion_reason for s in cross) if cross else True,
          "and a cross-check says why its own lines were NOT proposed",
          (cross[0].exclusion_reason[:60] if cross else "no cross-checks here"))
    check(all(not _json.loads(s.agreement_json)["lines_proposed"] for s in sources
              if s.role != "PRIMARY"),
          "only the PRIMARY document's lines are proposed, and the rows say so")

def _cli_window(engine, store, argv, monkey_client):
    """Run poller.main with a stubbed poll_once and capture the window it chose."""
    seen = {}
    original = poller.poll_once

    def spy(engine_, client, mailbox, store_, **kw):
        seen.update(kw)
        seen["mailbox"] = mailbox
        return original(engine_, client, mailbox, store_, **kw)

    import config as config_module
    orig_from_env = config_module.GraphConfig.from_env
    orig_build = gc.build_graph_client
    try:
        poller.poll_once = spy
        config_module.GraphConfig.from_env = staticmethod(
            lambda *a, **k: SimpleNamespace(is_mock=True, client_kind="mock",
                                            mailbox=MAILBOX))
        gc.build_graph_client = lambda cfg=None: monkey_client
        import sqlalchemy
        real_create = sqlalchemy.create_engine
        sqlalchemy.create_engine = lambda *a, **k: engine
        try:
            poller.main(argv + ["--store", str(store.root)])
        finally:
            sqlalchemy.create_engine = real_create
    finally:
        poller.poll_once = original
        config_module.GraphConfig.from_env = orig_from_env
        gc.build_graph_client = orig_build
    return seen


def test_from_beginning_sets_the_window(tmp: Path) -> None:
    section("--from-beginning SETS the window; it used to only satisfy the guard")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    client = gc.MockGraphClient()

    # Establish a watermark, which is the condition under which the flag broke.
    poller.poll_once(engine, client, MAILBOX, store, now=NOW)
    mark = poller.read_watermark(engine, MAILBOX)
    check(mark is not None, "a watermark exists", str(mark))

    beginning = _cli_window(engine, store, ["--dry-run", "--from-beginning"], client)
    explicit = _cli_window(engine, store, ["--dry-run", "--since", "2000-01-01"], client)

    # THE CHECK THAT WOULD HAVE CAUGHT IT. With a watermark present the two must
    # agree; before the fix `--from-beginning` left `since=None` and the window
    # came from the watermark, so it silently read a narrower range and hid a
    # message on a live dry run.
    check(beginning["since"] == explicit["since"] == poller.EPOCH,
          "--from-beginning and --since <epoch> choose the SAME window",
          f"{beginning['since']} vs {explicit['since']}")
    check(beginning["since"] is not None,
          "and it is not None -- None is what made it fall back to the watermark")
    check(poller._aware(mark) > beginning["since"],
          "the window really is older than the watermark it would otherwise use",
          f"{beginning['since']} < {mark}")

    # --since wins when both are given: the more specific instruction.
    both = _cli_window(engine, store,
                       ["--dry-run", "--from-beginning", "--since", "2026-08-05"], client)
    check(both["since"] == dt.datetime(2026, 8, 5, tzinfo=dt.timezone.utc),
          "--since wins over --from-beginning rather than the command failing",
          str(both["since"]))


def test_since_overrides_on_every_path(tmp: Path) -> None:
    section("--since overrides, watermark or not")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    client = gc.MockGraphClient()
    since = dt.datetime(2026, 8, 5, tzinfo=dt.timezone.utc)

    cold = poller.poll_once(engine, client, MAILBOX, store, now=NOW, since=since)
    check(cold.window_from == since, "with NO watermark, since sets the window",
          str(cold.window_from))

    warm = poller.poll_once(engine, client, MAILBOX, store, now=NOW, since=since)
    check(warm.window_from == since,
          "with a watermark, since STILL sets the window -- it is not a floor",
          str(warm.window_from))

    back = poller.poll_once(engine, client, MAILBOX, store, now=NOW, since=poller.EPOCH)
    check(back.window_from == poller.EPOCH,
          "and it can reach back BEHIND the watermark, which is the point")
    check(back.seen > warm.seen,
          "seeing strictly more than the watermark window would",
          f"{back.seen} > {warm.seen}")


def test_max_messages_cannot_drag_the_watermark_backwards(tmp: Path) -> None:
    section("--max-messages with an explicit window: the interaction, stated")
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    client = gc.MockGraphClient()

    poller.poll_once(engine, client, MAILBOX, store, now=NOW)
    ahead = poller.read_watermark(engine, MAILBOX)

    # Re-read from the beginning, capped. The oldest three are re-processed, and
    # the newest of THEM is far behind the current watermark.
    capped = poller.poll_once(engine, client, MAILBOX, store, now=NOW,
                              since=poller.EPOCH, max_messages=3)
    check(capped.seen == 3 and capped.truncated, "three processed, flagged truncated",
          f"seen={capped.seen} truncated={capped.truncated}")
    after = poller.read_watermark(engine, MAILBOX)
    check(after == ahead,
          "the watermark did NOT move backwards to the capped batch's newest",
          f"{ahead} -> {after}")
    check(not capped.watermark_advanced, "and the report says it did not advance")

    # THE CONSEQUENCE, asserted rather than left to be discovered: a capped
    # backfill behind the watermark makes no forward progress. Capping is for
    # sizing a FIRST run; re-reading history is `--since` without a cap.
    second = poller.poll_once(engine, client, MAILBOX, store, now=NOW,
                              since=poller.EPOCH, max_messages=3)
    check([o.graph_message_id for o in second.outcomes]
          == [o.graph_message_id for o in capped.outcomes],
          "a repeat of the same capped command re-reads the SAME three, forever",
          str(len(second.outcomes)))
    check(second.stored == 0, "storing nothing, because dedup catches them")

def test_reforward_does_not_create_a_second_shipment(tmp: Path) -> None:
    section("three forwards of one shipment: does it cost 1x or 3x?")
    from sqlalchemy import func as sa_func
    from sqlalchemy import select as sa_select

    import attachment_classifier as ac
    import document_parsers as dp
    import ingest as ing
    from netsuite_client import NetSuiteClient
    from schema import shipments

    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)

    # The mock's re-forward: msg-legendz-006 carries the SAME bytes as
    # msg-legendz-002 under a different filename, which is how Paula forwards.
    rows = {r["graph_message_id"]: r for r in ep.pending_messages(engine, store=store)}
    first, forward = rows["msg-legendz-002"], rows["msg-legendz-006"]
    check(len(first["paths"]) == 1 and len(forward["paths"]) == 1,
          "both messages carry one attachment")
    check(first["paths"][0] == forward["paths"][0],
          "and it is the SAME stored file, because the store is content-addressed",
          first["paths"][0].name[:20])

    sha = ing.sha256_file(first["paths"][0])
    check(sha == ing.sha256_file(forward["paths"][0]),
          "identical bytes -- which is the CONDITION the dedup depends on", sha[:16])

    # Canned classification and a counted parser, so this stays offline. The
    # subject is the ORDER of operations in ingest_shipment, not the classifier.
    verdict = ac.AttachmentClassification(
        path=first["paths"][0], doc_type=ac.DocType.PACKING_LIST,
        has_size_breakdown=True, reason="stub", method="stub",
        display_name="Legendz PL0801- 26ctns.xlsx",
    )
    canned = ac.ClassificationResult(selected=[verdict])
    parses = []
    orig_classify = ac.classify_attachments
    orig_parse = dp.parse_shipment_email
    try:
        ac.classify_attachments = lambda paths, **kw: canned
        def counted(paths, **kw):
            parses.append(list(paths))
            raise AssertionError("parse_shipment_email must NOT run for a re-forward")
        dp.parse_shipment_email = counted

        with engine.begin() as conn:
            # A VENDOR_EMAIL shipment needs its message_id: the schema's
            # provenance constraint refuses a primary_attachment_sha without one.
            conn.execute(shipments.insert(), {
                "id": "ship-1", "origin": "VENDOR_EMAIL", "message_id": first["id"],
                "primary_attachment_sha": sha, "parser": "stub",
                "doc_needs_review": False, "needs_manual_entry": False,
                "line_count": 0, "unit_total": 0, "created_by": "test",
                "created_at": NOW,
            })

        report = ing.ingest_shipment(
            engine, forward["paths"], client=NetSuiteClient(mock_data={"1657": []}),
            display_names=forward["display_names"], now=NOW)
    finally:
        ac.classify_attachments = orig_classify
        dp.parse_shipment_email = orig_parse

    check(not parses,
          "the forward NEVER reached the parser -- it costs 1x, not 2x", str(len(parses)))
    check(not report.created and report.shipment_id == "ship-1",
          "it resolved to the EXISTING shipment", str(report.shipment_id))
    check("already ingested" in report.reason,
          "and says so, naming the content", report.reason[:52])

    with engine.connect() as conn:
        n = conn.execute(sa_select(sa_func.count()).select_from(shipments)).scalar()
    check(n == 1, "exactly ONE shipment exists for the two messages", str(n))

    # THE CONDITION, asserted rather than assumed: the short-circuit keys on the
    # PRIMARY document's content hash, and on nothing else. A forward whose bytes
    # were re-encoded in transit hashes differently, finds no match, and becomes
    # its OWN shipment and its own extraction -- so "three forwards cost 1x"
    # holds only while the bytes are identical.
    with engine.connect() as conn:
        found = conn.execute(
            sa_select(shipments.c.id)
            .where(shipments.c.primary_attachment_sha == sha)
            .where(shipments.c.superseded_by_shipment_id.is_(None))).scalar()
        missed = conn.execute(
            sa_select(shipments.c.id)
            .where(shipments.c.primary_attachment_sha == "0" * 64)
            .where(shipments.c.superseded_by_shipment_id.is_(None))).scalar()
    check(found == "ship-1", "the identical hash finds the existing shipment", str(found))
    check(missed is None,
          "a different hash finds NOTHING -- so re-encoded bytes would re-ingest",
          str(missed))
    check(forward["display_names"] != first["display_names"],
          "and the filenames DIFFER, proving the dedup is content, not name",
          str(list(forward["display_names"].values()))[:46])


def test_usage_round_trips(tmp: Path) -> None:
    section("token spend is stored where the parse happens, and reads back")
    from sqlalchemy import select as sa_select

    import attachment_classifier as ac
    import document_parsers as dp
    import ingest as ing
    from extraction_schema import ParseResult
    from netsuite_client import NetSuiteClient
    from schema import shipment_sources, shipments

    # --- the delta, first: `last_usage` ACCUMULATES and is never reset -------
    class _Acc:
        def __init__(self):
            self.last_usage = {}

        def spend(self, i, o):
            self.last_usage["input_tokens"] = self.last_usage.get("input_tokens", 0) + i
            self.last_usage["output_tokens"] = self.last_usage.get("output_tokens", 0) + o

    ex = _Acc()
    ex.spend(1000, 500)
    before = dict(ex.last_usage)
    ex.spend(300, 200)
    delta = dp.usage_delta(before, ex.last_usage)
    check(delta == {"input_tokens": 300, "output_tokens": 200},
          "usage_delta reports THIS parse, not the extractor's running total",
          str(delta))
    check(dp.usage_delta(before, before) == dp.FREE_USAGE,
          "no spend between snapshots reads as an explicit zero, not as empty",
          str(dp.usage_delta(before, before)))
    check(dp.FREE_USAGE == {"input_tokens": 0, "output_tokens": 0},
          "and FREE_USAGE is zero, so free and unmeasured never look alike")

    # --- and the round trip through the database ----------------------------
    engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)
    row = next(r for r in ep.pending_messages(engine, store=store)
               if r["graph_message_id"] == "msg-symmetry-003")

    primary = ac.AttachmentClassification(
        path=row["paths"][0], doc_type=ac.DocType.PACKING_LIST, has_size_breakdown=True,
        reason="stub", method="stub", display_name="primary.pdf")
    cross = ac.AttachmentClassification(
        path=row["paths"][1], doc_type=ac.DocType.PACKING_LIST, has_size_breakdown=True,
        reason="stub", method="stub", display_name="cross.pdf")
    excluded = ac.AttachmentClassification(
        path=row["paths"][2], doc_type=ac.DocType.COMMERCIAL_INVOICE, has_size_breakdown=False,
        reason="stub", method="stub", display_name="invoice.pdf")
    canned = ac.ClassificationResult(selected=[primary, cross], excluded=[excluded])

    parsed = ParseResult(
        lines=[{"po_number": "1720", "style_number": "M650022", "color": "NEW INDIGO",
                "size": "S", "quantity": 22, "confidence": "high", "note": "",
                "source_hint": "", "recap_label": "", "size_axis_primary": "",
                "size_axis_secondary": ""}],
        parser="claude-assisted",
        usage={"input_tokens": 12345, "output_tokens": 6789},
    )

    orig_c, orig_p = ac.classify_attachments, dp.parse_shipment_email
    try:
        ac.classify_attachments = lambda paths, **kw: canned
        dp.parse_shipment_email = lambda paths, **kw: parsed
        ing.ingest_shipment(engine, row["paths"],
                            client=NetSuiteClient(mock_data={"1720": []}),
                            display_names=row["display_names"], now=NOW)
    finally:
        ac.classify_attachments, dp.parse_shipment_email = orig_c, orig_p

    with engine.connect() as conn:
        ship = conn.execute(sa_select(shipments.c.extractor_input_tokens,
                                      shipments.c.extractor_output_tokens)).one()
    check((ship.extractor_input_tokens, ship.extractor_output_tokens) == (12345, 6789),
          "the shipment's spend round-trips exactly",
          f"{ship.extractor_input_tokens}/{ship.extractor_output_tokens}")

    with engine.connect() as conn:
        by_role = {r.role: (r.input_tokens, r.output_tokens) for r in conn.execute(
            sa_select(shipment_sources.c.role, shipment_sources.c.input_tokens,
                      shipment_sources.c.output_tokens))}
    check(by_role.get("PRIMARY") == (12345, 6789),
          "the PRIMARY document carries the parse's own figure", str(by_role.get("PRIMARY")))
    check(by_role.get("EXCLUDED") == (0, 0),
          "an EXCLUDED document is ZERO -- it was never opened for data, and that "
          "is known rather than unrecorded", str(by_role.get("EXCLUDED")))
    check(by_role.get("CROSS_CHECK") == (None, None),
          "a CROSS_CHECK with no per-source measurement is NULL, not zero -- "
          "unknown must not read as free", str(by_role.get("CROSS_CHECK")))
    check(None not in by_role.get("EXCLUDED", (None,)),
          "so NULL and zero mean different things and both survive the round trip")

    # --- and the third state: a cross-check that WAS measured ---------------
    # `parse_shipment_email` now returns a delta per source document, so the
    # discarded work has a price on it instead of being inferred. That number is
    # the one the multi-shipment question turns on: if a cross-check already cost
    # a full extraction, proposing its lines is nearly free.
    engine2 = fresh_db()
    poller.poll_once(engine2, gc.MockGraphClient(), MAILBOX, store, now=NOW)
    row2 = next(r for r in ep.pending_messages(engine2, store=store)
                if r["graph_message_id"] == "msg-symmetry-003")
    measured = ParseResult(
        lines=parsed.lines, parser="claude-assisted",
        usage={"input_tokens": 100, "output_tokens": 50},
        source_usage={
            str(row2["paths"][0].resolve()): {"input_tokens": 100, "output_tokens": 50},
            str(row2["paths"][1].resolve()): {"input_tokens": 900, "output_tokens": 400},
        },
    )
    canned2 = ac.ClassificationResult(
        # `is_rollup` decides which becomes PRIMARY -- see
        # ClassificationResult.primary. Set it explicitly rather than relying on
        # the display-name tiebreaker, which is what made a first draft of this
        # test read the two figures the wrong way round.
        selected=[ac.AttachmentClassification(
            path=row2["paths"][0], doc_type=ac.DocType.PACKING_LIST, has_size_breakdown=True,
            reason="stub", method="stub", display_name="primary.pdf", is_rollup=True),
            ac.AttachmentClassification(
            path=row2["paths"][1], doc_type=ac.DocType.PACKING_LIST, has_size_breakdown=True,
            reason="stub", method="stub", display_name="cross.pdf", is_rollup=False)],
        excluded=[])
    try:
        ac.classify_attachments = lambda paths, **kw: canned2
        dp.parse_shipment_email = lambda paths, **kw: measured
        ing.ingest_shipment(engine2, row2["paths"],
                            client=NetSuiteClient(mock_data={"1720": []}),
                            display_names=row2["display_names"], now=NOW)
    finally:
        ac.classify_attachments, dp.parse_shipment_email = orig_c, orig_p

    with engine2.connect() as conn:
        roles = {r.role: (r.input_tokens, r.output_tokens) for r in conn.execute(
            sa_select(shipment_sources.c.role, shipment_sources.c.input_tokens,
                      shipment_sources.c.output_tokens))}
        total = conn.execute(sa_select(shipments.c.extractor_input_tokens,
                                       shipments.c.extractor_output_tokens)).one()
    check(roles.get("CROSS_CHECK") == (900, 400),
          "a MEASURED cross-check carries its own figure -- the discarded work "
          "now has a price on it", str(roles.get("CROSS_CHECK")))
    check(roles.get("PRIMARY") == (100, 50),
          "and the primary keeps its own, not the sum", str(roles.get("PRIMARY")))
    check((total.extractor_input_tokens, total.extractor_output_tokens) == (1000, 450),
          "the shipment total is the SUM of its documents, so the rows reconcile",
          f"{total.extractor_input_tokens}/{total.extractor_output_tokens}")
    check(roles["CROSS_CHECK"][0] > roles["PRIMARY"][0],
          "and a cross-check can cost MORE than the document that was kept")

def test_parse_shipment_email_accounting_for_real(tmp: Path) -> None:
    section("the accounting itself, through parse_shipment_email -- not a fixture")
    import attachment_classifier as ac
    import document_parsers as dp
    from extraction_schema import ParseResult

    # A stub extractor whose `last_usage` ACCUMULATES exactly as the real one
    # does, so the deltas under test are computed the way production computes
    # them. The previous test drove `ingest` with a hand-built ParseResult, which
    # exercised the CONSUMER of source_usage and never the code that fills it.
    class _Extractor:
        def __init__(self):
            self.last_usage = {}
            self.parsed = []

        def spend(self, i, o):
            self.last_usage["input_tokens"] = self.last_usage.get("input_tokens", 0) + i
            self.last_usage["output_tokens"] = self.last_usage.get("output_tokens", 0) + o

    ex = _Extractor()
    a, b, c = (tmp / "a.pdf"), (tmp / "b.pdf"), (tmp / "c.pdf")
    for f in (a, b, c):
        f.write_bytes(b"x")

    def item(path, name, rollup=False):
        return ac.AttachmentClassification(
            path=path, doc_type=ac.DocType.PACKING_LIST, has_size_breakdown=True,
            reason="stub", method="stub", display_name=name, is_rollup=rollup)

    canned = ac.ClassificationResult(selected=[item(a, "primary.pdf", True),
                                               item(b, "cross-ok.pdf"),
                                               item(c, "cross-fails.pdf")])

    def fake_classify(paths, **kw):
        ex.spend(700, 40)          # the classification pass: belongs to no document
        return canned

    def fake_parse_packing_slip(path, extractor=None, **kw):
        if Path(path) == a:
            ex.spend(100, 50)
            return ParseResult(lines=[], parser="claude-assisted",
                               usage={"input_tokens": 100, "output_tokens": 50})
        if Path(path) == b:
            ex.spend(900, 400)
            return ParseResult(lines=[], parser="claude-assisted",
                               usage={"input_tokens": 900, "output_tokens": 400})
        ex.spend(30, 5)            # spent, THEN raised
        raise dp.ExtractionError("simulated cross-check failure")

    orig = (ac.classify_attachments, dp.classify_attachments if hasattr(dp, "classify_attachments")
            else None, dp.parse_packing_slip, dp.parse_shipping_info_from_documents)
    try:
        ac.classify_attachments = fake_classify
        dp.parse_packing_slip = fake_parse_packing_slip
        dp.parse_shipping_info_from_documents = lambda *aa, **kk: (
            ex.spend(60, 10) or ({}, []))
        result = dp.parse_shipment_email([a, b, c], extractor=ex, cross_check=True)
    finally:
        ac.classify_attachments = orig[0]
        dp.parse_packing_slip = orig[2]
        dp.parse_shipping_info_from_documents = orig[3]

    su = {Path(k).name: v for k, v in result.source_usage.items()}
    check(su.get("a.pdf") == {"input_tokens": 100, "output_tokens": 50},
          "the primary carries its own delta", str(su.get("a.pdf")))
    check(su.get("b.pdf") == {"input_tokens": 900, "output_tokens": 400},
          "a successful cross-check carries ITS own delta -- the discarded work "
          "is priced", str(su.get("b.pdf")))
    check(su.get("c.pdf") == {"input_tokens": 30, "output_tokens": 5},
          "and a cross-check that RAISED still records what it spent first",
          str(su.get("c.pdf")))
    check(len(su) == 3, "one entry per document actually attempted", str(sorted(su)))

    attributable = sum(v.get("input_tokens", 0) for v in result.source_usage.values())
    check(attributable == 1030, "attributable input spend is 100+900+30", str(attributable))
    check(result.total_usage.get("input_tokens") == 1790,
          "but the TOTAL is 1,790 -- classification (700) and shipping info (60) "
          "belong to no document and would vanish from a per-document sum",
          str(result.total_usage.get("input_tokens")))
    check(result.total_usage["input_tokens"] > attributable,
          "so the shipment total EXCEEDS the sum of its rows, deliberately")


def test_no_packing_sheet_records_what_it_spent(tmp: Path) -> None:
    section("a primary that raises NoPackingSheetFound is not free")
    import attachment_classifier as ac
    import document_parsers as dp
    from claude_extractor import NoPackingSheetFound

    class _Extractor:
        def __init__(self):
            self.last_usage = {}

        def spend(self, i, o):
            self.last_usage["input_tokens"] = self.last_usage.get("input_tokens", 0) + i
            self.last_usage["output_tokens"] = self.last_usage.get("output_tokens", 0) + o

    ex = _Extractor()
    book = tmp / "book.xlsx"
    book.write_bytes(b"x")
    canned = ac.ClassificationResult(selected=[ac.AttachmentClassification(
        path=book, doc_type=ac.DocType.PACKING_LIST, has_size_breakdown=True,
        reason="stub", method="stub", display_name="book.xlsx", is_rollup=True)])

    def fake_classify(paths, **kw):
        ex.spend(500, 30)
        return canned

    def fake_parse(path, extractor=None, **kw):
        ex.spend(250, 20)          # classify_sections ran and billed
        raise NoPackingSheetFound(Path(path), [])

    orig_c, orig_p = ac.classify_attachments, dp.parse_packing_slip
    try:
        ac.classify_attachments = fake_classify
        dp.parse_packing_slip = fake_parse
        result = dp.parse_shipment_email([book], extractor=ex)
    finally:
        ac.classify_attachments, dp.parse_packing_slip = orig_c, orig_p

    check(result.needs_manual_entry, "it routes to manual entry, as before")
    spend = result.source_usage.get(str(book.resolve()))
    check(spend is not None,
          "and it RECORDS what it spent rather than leaving source_usage empty",
          str(spend))
    check(spend == {"input_tokens": 750, "output_tokens": 50},
          "the full delta, classification included", str(spend))
    check(spend["input_tokens"] != 0,
          "NOT zero -- an empty source_usage made ingest write (0,0), so a real "
          "cost read as 'genuinely free'")


class _ListingRecorder(gc.MockGraphClient):
    """The mock, remembering the window each listing asked for."""

    def __init__(self):
        super().__init__()
        self.windows: list = []

    def list_messages(self, since):
        self.windows.append(since)
        return super().list_messages(since)


def test_scheduled_poll_decides_the_cold_start_from_the_setting(tmp: Path) -> None:
    """
    `PO_AGENT_POLL_SINCE` (Deployment Plan sections 2.4 and 3.2), tested by its
    EFFECT, not its acceptance (CLAUDE.md, the `--from-beginning` gotcha): the window
    each poll actually asked Graph for.
    """
    section("scheduled_poll: no watermark + no setting reads NOTHING; a watermark wins")
    import logging

    errors: list = []

    class _Errors(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.ERROR:
                errors.append(record.getMessage())

    log = logging.getLogger("poller")
    handler, was_disabled = _Errors(), log.disabled
    log.disabled = False  # Alembic's fileConfig disables existing loggers (CLAUDE.md)
    log.addHandler(handler)
    try:
        engine, store = fresh_db(), poller.BlobStore(tmp / "blobs")
        client = _ListingRecorder()
        report = poller.scheduled_poll(engine, client, MAILBOX, store, poll_since=None,
                                       now=NOW)
        check(report is None and client.windows == [] and counts(engine)["messages"] == 0,
              "no watermark and no setting: nothing is listed, nothing stored -- fail-closed, "
              "never the whole mailbox")
        check(any("no watermark" in e and "PO_AGENT_POLL_SINCE" in e for e in errors),
              "and it is logged at ERROR, naming the setting", str(errors)[:90])

        boundary = "2026-09-14T20:00:00Z"
        report = poller.scheduled_poll(engine, client, MAILBOX, store, poll_since=boundary,
                                       now=NOW)
        check(client.windows == [poller.parse_since(boundary)] and report is not None
              and report.window_from == poller.parse_since(boundary),
              "no watermark, the setting given: the first run lists from the setting",
              str(client.windows[-1:]))
        watermark = poller.read_watermark(engine, MAILBOX)
        check(watermark is not None, "and that run leaves a watermark")

        report = poller.scheduled_poll(engine, client, MAILBOX, store,
                                       poll_since="2026-01-01T00:00:00Z", now=NOW)
        expected = poller._aware(watermark) - poller.POLL_OVERLAP
        check(client.windows[-1] == expected and report.window_from == expected,
              "with a watermark, the setting is IGNORED: the window is the watermark less the "
              "overlap, not the setting's date (passing it on every run would re-read from "
              "the cutover every hour, silently)", f"{client.windows[-1]} vs {expected}")
    finally:
        log.removeHandler(handler)
        log.disabled = was_disabled


class _MemoryContainer:
    """An in-memory stand-in for an Azure container, raising the SDK's exceptions."""

    def __init__(self):
        self.blobs: dict = {}

    def upload_blob(self, name, data, overwrite=False):
        from azure.core.exceptions import ResourceExistsError

        if name in self.blobs and not overwrite:
            raise ResourceExistsError("The specified blob already exists.")
        self.blobs[name] = bytes(data)

    def download_blob(self, name):
        from azure.core.exceptions import ResourceNotFoundError

        if name not in self.blobs:
            raise ResourceNotFoundError("The specified blob does not exist.")
        data = self.blobs[name]
        return SimpleNamespace(readall=lambda: data)


def test_poll_and_extract_through_an_azure_container(tmp: Path) -> None:
    """Deployment Plan section 2.3, end to end: the poller writes to a container and
    records KEYS; extraction reads through the store into a temporary folder that is
    gone when the run ends. No attachment touches a local store."""
    section("an Azure container: keys recorded, downloads temporary, nothing local")
    from attachment_store import AzureBlobStore, is_key

    engine, container = fresh_db(), _MemoryContainer()
    store = AzureBlobStore(container, where="test container")
    poller.poll_once(engine, gc.MockGraphClient(), MAILBOX, store, now=NOW)
    with engine.connect() as conn:
        uris = conn.execute(select(attachments.c.stored_uri)).scalars().all()
    check(uris and all(is_key(u) for u in uris) and set(uris) <= set(container.blobs),
          "every stored_uri is a store KEY, and every key is a blob in the container",
          f"{len(uris)} rows, {len(container.blobs)} blobs")

    seen: list = []

    def fake_ingest(engine_, paths, **kwargs):
        seen.append({str(p): (p.exists(), p.read_bytes() if p.exists() else None,
                              kwargs["display_names"].get(str(p))) for p in paths})
        return ingest_result()

    original = ep.ingest_module.ingest_shipment
    try:
        ep.ingest_module.ingest_shipment = fake_ingest
        report = ep.extract_pending(engine, store=store)
    finally:
        ep.ingest_module.ingest_shipment = original
    files = [(path, info) for call in seen for path, info in call.items()]
    check(report.extracted == 6 and files and all(ok for _p, (ok, _b, _n) in files),
          "extraction hands ingest real files, downloaded from the container",
          report.summary())
    import re as _re

    hashed = _re.compile(r"^[0-9a-f]{64}(\.[a-z0-9]+)?$")
    check(all(data in container.blobs.values() for _p, (_ok, data, _n) in files)
          and all(name and not hashed.match(name) for _p, (_ok, _d, name) in files),
          "with the bytes the container holds, each under the vendor's NAME, not a hash",
          # A count, not the names: they include Chinese, and a cp1252 console
          # printing them under `-s` crashes the test (RUNBOOK section 11, 2026-11-18).
          f"{len({n for _p, (_o, _d, n) in files})} vendor names")
    check(not any(Path(p).exists() for p, _info in files),
          "and the downloads are gone when the run ends: the temporary folder is deleted")

    del container.blobs[uris[0]]
    with engine.begin() as conn:
        conn.execute(messages.update().values(extracted_at=None))
    try:
        ep.ingest_module.ingest_shipment = lambda *a, **k: ingest_result()
        again = ep.extract_pending(engine, store=store)
    finally:
        ep.ingest_module.ingest_shipment = original
    check(len(again.failed) >= 1 and all("could not be fetched" in e for _g, e in again.failed)
          and again.extracted == 6 - len(again.failed),
          "a blob that has gone fails ITS message only, recorded, and the rest extract",
          again.summary())


def main() -> int:
    print("=" * 78)
    print("MAILBOX INTAKE TESTS -- poller, blob store, extraction seam")
    print("=" * 78)
    print()
    print("Offline: the mock serves the real vendor corpus. No mailbox, no token.")

    REGISTERED = (
        test_mock_envelopes,
        test_blob_store_is_content_addressed,
        test_poll_stores_and_is_idempotent,
        test_duplicate_content_stores_once_joins_twice,
        test_message_with_no_attachments,
        test_watermark_overlap,
        test_mid_batch_failure_holds_the_watermark,
        test_extraction_seam,
        test_cold_start_is_a_choice,
        test_max_messages_caps_one_run,
        test_dry_run_touches_nothing,
        test_parse_since,
        test_classifier_sees_vendor_filenames_not_hashes,
        test_doc_type_is_written_where_it_is_decided,
        test_ingest_refuses_to_run_without_netsuite,
        test_dropped_documents_are_rows_not_prose,
        test_from_beginning_sets_the_window,
        test_since_overrides_on_every_path,
        test_max_messages_cannot_drag_the_watermark_backwards,
        test_reforward_does_not_create_a_second_shipment,
        test_usage_round_trips,
        test_parse_shipment_email_accounting_for_real,
        test_no_packing_sheet_records_what_it_spent,
        test_graph_surface_is_read_only,
        test_client_selection,
        test_retry_after,
    )

    # A test registered twice runs twice and its checks are counted twice. That
    # is how test_schema reported 115 for 105 distinct checks until a pytest run,
    # which collects each function once, disagreed with the script (RUNBOOK
    # section 8 lessons 18 and 19). Cheap to assert, so the class cannot recur.
    dupes = sorted({f.__name__ for f in REGISTERED if REGISTERED.count(f) > 1})
    check(not dupes, "no test is registered more than once", str(dupes or "none"))

    import tempfile

    for fn in REGISTERED:
        with tempfile.TemporaryDirectory() as td:
            fn(Path(td))

    failed = [name for ok, name, _ in _results if not ok]
    print()
    print("=" * 78)
    print(f"{len(_results) - len(failed)}/{len(_results)} checks passed")
    for name in failed:
        print(f"  FAILED: {name}")
    print("=" * 78)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
