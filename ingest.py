"""
Persist a parsed shipment into the database (Phase 2, item 4).

The join between two halves that already worked separately: `claude_extractor` /
`document_parsers` on one side, migration 0001 on the other. Nothing here reads
email or writes to NetSuite -- it classifies attachments, parses the packing list,
asks the matcher what changes the slip implies, and writes the result as
`proposed_changes` rows for a human to review.

## Idempotency is the design, not a safety net

Re-ingesting the same document must produce the same rows. Three mechanisms, in
the order they fire:

1. **`messages.graph_message_id`** -- the same message, redelivered. Graph's
   `Mail.Read` cannot mark a message read or move it, so the mailbox cannot hold
   "already processed"; the database has to.
2. **`shipments.primary_attachment_sha`** -- the same *content*, whatever message
   carried it. This is the one that catches Paula forwarding vendor mail, where a
   new message id arrives with an identical attachment. It short-circuits **before
   parsing**, so a re-ingest costs no extractor tokens at all.
3. **`ux_proposed_changes_canonical_key`** -- the backstop. If the first two were
   ever bypassed, a re-parse that renders `NEW  INDIGO` differently still collides
   with the existing row rather than creating a phantom one, because identity is
   the canonical key and never a digest of the row.

## What this deliberately does not do

- **Never creates a PO line.** A vendor line with no NetSuite counterpart becomes
  `NEEDS_ATTENTION`; there is no insert path and no state for one.
- **Never derives a date.** `vendor_etd`/`vendor_eta` are written to `shipments`
  as reference text. No date reaches a `proposed_changes` row: the schema's
  `ck_proposed_changes_date_needs_human` would reject it anyway.
- **Never touches `custcol_sd_fg_excluderepspark`.**
- **Never writes to NetSuite.** Reads only, and the matcher is handed a mock-mode
  client (see `_fetch_po_lines`) which refuses writes structurally.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence, Union

import matcher as mt
import schema as sc
from netsuite_client import (
    NetSuiteClient,
    NetSuiteError,
    POLine,
    PONumberUnresolvable,
    po_number_key,
    po_tranid,
)
from schema import (
    attachments,
    audit_log,
    change_candidates,
    message_attachments,
    messages,
    proposed_changes,
    shipment_pos,
    shipment_sources,
    shipments,
    write_attempts,
)

logger = logging.getLogger(__name__)

#: Extraction confidences that set `proposed_changes.needs_review` on a line.
#: Derived from the line's own confidence rather than invented: the document-level
#: `ParseResult.needs_review` fires on 100% of real documents and so carries no
#: per-line information (RUNBOOK section 7).
REVIEW_CONFIDENCES = ("medium", "low")


@dataclass
class SourceMessage:
    """
    The email a shipment arrived on.

    Supplied by the caller. There is no Graph client yet (Phase 2 item 2), so in
    this task it is either constructed by hand or omitted entirely -- an ingest
    with `message=None` writes no `messages` row and relies on content dedup
    alone.
    """

    graph_message_id: str
    mailbox: str
    received_at: dt.datetime
    subject: str = ""
    from_address: str = ""
    internet_message_id: Optional[str] = None
    forwarded_by: Optional[str] = None
    sent_at: Optional[dt.datetime] = None


@dataclass
class IngestReport:
    """What one ingest did, in enough detail to explain itself without the DB."""

    shipment_id: Optional[str] = None
    created: bool = False
    reason: str = ""
    rows: dict = field(default_factory=dict)
    states: dict = field(default_factory=dict)
    po_resolution: dict = field(default_factory=dict)
    #: How many item records were read for colour names, and what they said.
    colour_reads: int = 0
    colour_names: dict = field(default_factory=dict)
    unpopulated: list = field(default_factory=list)
    parse_warnings: list = field(default_factory=list)
    #: Which source sheet supplied the matched lines, and why -- recorded
    #: rather than left implicit in which rows happened to match. See
    #: matcher.describe_sheet_selection.
    source_sheets: list = field(default_factory=list)
    sheet_selection: str = ""

    def summary(self) -> str:
        rows = ", ".join(f"{k}={v}" for k, v in sorted(self.rows.items()) if v)
        states = ", ".join(f"{k}={v}" for k, v in sorted(self.states.items()))
        return f"{'created' if self.created else 'no-op'}: {rows or 'no rows'}" + (
            f" | states: {states}" if states else ""
        )


class IngestInvariantError(RuntimeError):
    """
    A shipment is about to be persisted in a shape that must never exist.

    RAISED, never warned: the ingest's transaction rolls back and nothing is
    written. Both invariants guard provenance -- a proposed quantity whose source
    document is not recorded cannot be traced back to what the vendor sent, and
    that is the one thing a human reviewing it needs to be able to do.
    """


def sha256_file(path: Union[str, Path]) -> str:
    """Content hash -- the dedup axis that survives a re-forward."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _prompt_version() -> Optional[str]:
    """
    The extractor's prompt version, imported lazily.

    Lazy because `claude_extractor` pulls in the Anthropic SDK, and the persistence
    layer should stay importable without it -- the schema tests, for one, have no
    business needing an API client on the path.
    """
    try:
        from claude_extractor import PROMPT_VERSION

        return PROMPT_VERSION
    except Exception:  # noqa: BLE001 -- a missing extractor must not fail an ingest
        return None


def _utcnow() -> dt.datetime:
    """Timestamps are generated here, never by the database -- see schema.py."""
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)


# ---------------------------------------------------------------------------
# NetSuite reads
# ---------------------------------------------------------------------------


def _fetch_po_lines(
    client: Optional[NetSuiteClient],
    po_keys: Sequence[str],
) -> tuple[dict, dict]:
    """
    Resolve each printed PO number to its tranId, then read its lines.

    Returns `(lines_by_printed_key, resolution)`. Resolution failure is per PO and
    never fatal: one unresolvable PO on a six-PO slip must not cost the other five
    (`shipment_pos.resolution_status` exists for exactly this).

    The transformation lives in `netsuite_client.po_tranid` and is applied by
    `resolve_po_internal_id`, so there is no injectable resolver here any more. The
    padding rule used to be a report-script concern precisely because it was
    unvalidated; it is now checked against all 1,659 PO tranIds in the account.

    The lines come back keyed by the number **as printed**, because that is what
    the extracted lines carry and what the matcher will look up.
    """
    lines_by_key: dict[str, list[POLine]] = {}
    resolution: dict[str, dict] = {}

    for key in po_keys:
        record: dict = {
            "status": "UNRESOLVED",
            "ns_tranid": None,
            "ns_internal_id": None,
            "strategy": None,
            "detail": "",
        }
        if client is None or client.is_mock:
            # Stub mode: no NetSuite read happened at all. Recorded as UNRESOLVED
            # rather than NOT_FOUND -- "we did not look" and "we looked and it is
            # not there" are different facts and the review screen should not
            # conflate them.
            record["detail"] = "no live NetSuite client supplied"
            if client is not None and client.is_mock:
                lines_by_key[key] = client.get_purchase_order(key)
                if lines_by_key[key]:
                    record.update(status="RESOLVED", ns_tranid=key, strategy="mock")
            resolution[key] = record
            continue

        # One derived tranId, one lookup. A miss is reported, never retried in
        # another shape -- see po_tranid on why a second format guess is wrong.
        try:
            tranid = po_tranid(key)
        except PONumberUnresolvable as exc:
            record.update(status="NOT_FOUND", detail=str(exc).splitlines()[0][:200])
            resolution[key] = record
            continue

        record["ns_tranid"] = tranid
        try:
            internal_id = client.resolve_po_internal_id(tranid)
            lines_by_key[key] = client.get_purchase_order(tranid)
        except PONumberUnresolvable as exc:
            # Derived correctly, but no such PO. Both strings are kept: printed
            # value and attempted tranId.
            record.update(status="NOT_FOUND", detail=str(exc).splitlines()[0][:200])
        except NetSuiteError as exc:
            record.update(status="NOT_FOUND", detail=str(exc).splitlines()[0][:200])
        else:
            record.update(
                status="RESOLVED",
                ns_internal_id=internal_id,
                strategy=client.last_lookup_strategy,
                detail="",
            )
        resolution[key] = record

    return lines_by_key, resolution


# ---------------------------------------------------------------------------
# row builders
# ---------------------------------------------------------------------------


def _upsert_attachment(conn, path: Path, classification, now: dt.datetime) -> str:
    """
    One row per distinct CONTENT. Re-forwarded bytes reuse the existing row.

    **The classification verdict is written even when the row already exists.**
    It used to be set only on INSERT, which was correct while ingest created
    every row -- and silently wrong once the poller started inserting them first
    with `doc_type='UNCLASSIFIED'`. The verdict was computed, the row was found,
    and the verdict was dropped on the floor: seven attachments stayed
    `UNCLASSIFIED` through a run that demonstrably classified and excluded three
    of them. Storing a decision where it is MADE rather than where the row
    happens to be created is the general form.

    `UNCLASSIFIED` is never written back over a real verdict, so a later re-ingest
    that somehow lost its classifier cannot erase one.
    """
    sha = sha256_file(path)
    existing = conn.execute(
        attachments.select().with_only_columns(
            attachments.c.content_sha256, attachments.c.classifier_prompt_hash)
        .where(attachments.c.content_sha256 == sha)
    ).first()
    has_verdict = bool(getattr(classification, "verdict_source", None))
    if existing:
        verdict = _doc_type_value(classification)
        # A stored model verdict is never overwritten by a classification that
        # carries none (a filename-banned or unreadable reading of the same
        # bytes): the row's doc_type would then contradict the verdict columns
        # beside it, and the next reuse would replay a doc_type the model never
        # gave. A classification WITH a verdict -- fresh, or the stored one
        # replayed -- always writes, and replaying writes the same values.
        keep_stored = existing.classifier_prompt_hash is not None and not has_verdict
        if classification is not None and verdict != "UNCLASSIFIED" and not keep_stored:
            conn.execute(
                attachments.update()
                .where(attachments.c.content_sha256 == sha)
                .values(
                    doc_type=verdict,
                    doc_type_reason=(classification.reason or "")[:1000],
                    open_failure_reason=classification.unreadable_reason,
                    banned_as_data_source=bool(
                        classification.doc_type.value == "inspection_report"),
                    **_verdict_columns(classification),
                )
            )
        return sha
    conn.execute(attachments.insert(), {
        "content_sha256": sha,
        "byte_size": path.stat().st_size,
        "doc_type": _doc_type_value(classification),
        "doc_type_reason": (classification.reason or "")[:1000] if classification else None,
        "open_failure_reason": (
            classification.unreadable_reason if classification else None
        ),
        "banned_as_data_source": bool(
            classification is not None
            and classification.doc_type.value == "inspection_report"
        ),
        **_verdict_columns(classification),
        # Reached only for bytes the poller never stored: a direct ingest of local
        # files (the corpus, a hand-run). A polled attachment already has its row,
        # holding a STORE KEY (`attachment_store.store_key`), and the branch above
        # never rewrites `stored_uri` -- so a file `extract_pending` downloaded
        # into a temporary folder is never recorded as where the bytes live. This
        # absolute path is the legacy form `attachment_store` still reads:
        # `materialize` anywhere (re-extraction), `get` only inside the store's
        # root (the review app serves those bytes to a browser).
        "stored_uri": str(path.resolve()),
        "first_seen_at": now,
    })
    return sha


def _verdict_columns(classification) -> dict:
    """
    The stored-verdict columns for one attachment (migration 0011).

    All four are written only when a MODEL verdict was applied. Otherwise all
    four are NULL, which is what marks the row as not reusable -- a filename-ban,
    an unreadable file or a failed call is not a verdict about the content.
    """
    if not getattr(classification, "verdict_source", None):
        return {"has_size_breakdown": None, "classifier_rationale": None,
                "classifier_model": None, "classifier_prompt_hash": None}
    return {
        "has_size_breakdown": bool(classification.has_size_breakdown),
        "classifier_rationale": (classification.content_rationale or "")[:1000],
        "classifier_model": (classification.classifier_model or None),
        "classifier_prompt_hash": classification.classifier_prompt_hash,
    }


def _stored_verdicts(engine, paths: Sequence[Path]) -> dict:
    """
    Content verdicts already on record for these attachments, keyed by SHA-256.

    Only rows carrying a prompt hash count: that is the mark of a model verdict
    written since 0011. A row with a doc_type but no hash -- the poller's
    UNCLASSIFIED, a filename ban, or anything classified under the old
    two-call ingest -- is not a verdict and is classified afresh.
    """
    from sqlalchemy import select

    from attachment_classifier import StoredVerdict

    shas = {sha256_file(p) for p in paths if Path(p).exists()}
    if not shas:
        return {}
    with engine.connect() as conn:
        rows = conn.execute(
            select(attachments.c.content_sha256, attachments.c.doc_type,
                   attachments.c.has_size_breakdown, attachments.c.classifier_rationale,
                   attachments.c.classifier_model, attachments.c.classifier_prompt_hash)
            .where(attachments.c.content_sha256.in_(sorted(shas)))
            .where(attachments.c.classifier_prompt_hash.is_not(None))
        ).all()
    return {
        row.content_sha256: StoredVerdict(
            # The column holds `_doc_type_value`'s upper-case mapping, which is the
            # classifier's own value upper-cased for every type a verdict can be.
            doc_type=str(row.doc_type).lower(),
            has_size_breakdown=bool(row.has_size_breakdown),
            rationale=row.classifier_rationale or "",
            model=row.classifier_model,
            prompt_hash=row.classifier_prompt_hash,
        )
        for row in rows
    }


def _stored_sheet_verdicts(engine, shas):
    """Per-sheet verdicts on record for these attachments (migration 0012)."""
    from sqlalchemy import select

    from attachment_classifier import SheetVerdicts, StoredSheetVerdict

    shas = sorted(set(shas))
    if not shas:
        return SheetVerdicts()
    with engine.connect() as conn:
        rows = conn.execute(
            select(attachments.c.content_sha256, attachments.c.sheet_verdicts_json)
            .where(attachments.c.content_sha256.in_(shas))
            .where(attachments.c.sheet_verdicts_json.is_not(None))
        ).all()
    return SheetVerdicts({
        row.content_sha256: [StoredSheetVerdict.from_json(item)
                             for item in json.loads(row.sheet_verdicts_json)]
        for row in rows
    })


def _save_sheet_verdicts(engine, sheet_verdicts) -> None:
    """
    Persist the per-sheet verdicts this ingest asked for, merged into the row.

    A verdict with the same (sheet, model, prompt hash) replaces the stored one;
    any other key already on the row is kept, so switching model and back does
    not lose the first model's answers.
    """
    from sqlalchemy import select

    from attachment_classifier import StoredSheetVerdict, merge_sheet_verdicts

    if not sheet_verdicts.fresh:
        return
    with engine.begin() as conn:
        for sha, fresh in sheet_verdicts.fresh.items():
            current = conn.execute(
                select(attachments.c.sheet_verdicts_json)
                .where(attachments.c.content_sha256 == sha)
            ).scalar()
            existing = [StoredSheetVerdict.from_json(item)
                        for item in json.loads(current or "[]")]
            merged = merge_sheet_verdicts(existing, fresh)
            conn.execute(
                attachments.update().where(attachments.c.content_sha256 == sha)
                .values(sheet_verdicts_json=json.dumps([v.to_json() for v in merged]))
            )


def _assert_primary_recorded(conn, shipment_id: str, message_id: Optional[str]) -> None:
    """
    Invariant: a shipment with proposals has its primary attachment recorded.

    "Recorded" is exactly one `shipment_sources` row with role PRIMARY and, for a
    VENDOR_EMAIL shipment, `shipments.primary_attachment_sha` set too.
    PAULA_DIRECTED rows keep that column NULL by the `provenance` CHECK, so for
    them the sources row is the record. Read back from the database, not from
    Python state, so it checks what was actually written.
    """
    from sqlalchemy import func, select

    primaries = conn.execute(
        select(func.count()).select_from(shipment_sources)
        .where(shipment_sources.c.shipment_id == shipment_id)
        .where(shipment_sources.c.role == "PRIMARY")
    ).scalar()
    primary_sha = conn.execute(
        select(shipments.c.primary_attachment_sha).where(shipments.c.id == shipment_id)
    ).scalar()
    if primaries != 1 or (message_id is not None and primary_sha is None):
        raise IngestInvariantError(
            f"shipment {shipment_id} has proposed changes but its primary attachment is "
            f"not recorded ({primaries} PRIMARY source row(s), "
            f"primary_attachment_sha={primary_sha!r}). Refusing to persist lines whose "
            "source document cannot be traced."
        )


def _shipment_tokens(parsed, key: str) -> int:
    """
    What the shipment ACTUALLY cost -- not the sum of its documents.

    `ParseResult.total_usage` is measured around the whole parse, so it includes
    the calls that belong to no single document: the classification pass, and the
    shipping-info extraction. The per-document rows are ATTRIBUTABLE spend and
    normally sum to LESS than this. That gap is real, and reporting the smaller
    number as the shipment's cost would be a plausible understatement -- the
    exact failure mode this accounting was added to remove.

    Falls back to the per-document sum, then to the primary's own figure, for
    callers whose extractor exposes no usage at all (offline stubs).
    """
    total = (parsed.total_usage or {}).get(key)
    if total:
        return int(total)
    per_source = parsed.source_usage or {}
    if per_source:
        return sum(int((u or {}).get(key, 0) or 0) for u in per_source.values())
    return int((parsed.usage or {}).get(key, 0) or 0)


def _doc_usage(parsed, role: str, path: Path) -> dict:
    """
    Per-document token spend, from the parse's own per-source measurement.

    THREE states, and keeping them apart is the whole point:

      MEASURED  -- `ParseResult.source_usage` has this path. True for the primary
                   and, since cross-check deltas landed, for every cross-check
                   too. A cross-check costs a FULL extraction whose lines are then
                   discarded; that figure is the one worth seeing.
      ZERO      -- an EXCLUDED document, never opened for data. Known, not absent.
      NULL      -- parsed by a path that does not account, or a row written before
                   the columns existed. Unknown, and must not read as free.
    """
    measured = (parsed.source_usage or {}).get(str(Path(path).resolve()))
    if measured is not None:
        return {"input_tokens": int(measured.get("input_tokens", 0) or 0),
                "output_tokens": int(measured.get("output_tokens", 0) or 0)}
    if role == "PRIMARY":
        usage = parsed.usage or {}
        return {"input_tokens": int(usage.get("input_tokens", 0) or 0),
                "output_tokens": int(usage.get("output_tokens", 0) or 0)}
    if role == "EXCLUDED":
        return {"input_tokens": 0, "output_tokens": 0}
    return {"input_tokens": None, "output_tokens": None}


def _doc_type_value(classification) -> str:
    """Map the classifier's DocType onto the schema's CHECK-constrained set."""
    if classification is None:
        return "OTHER"
    if classification.unreadable_reason:
        return "UNREADABLE"
    mapping = {
        "packing_list": "PACKING_LIST",
        "commercial_invoice": "COMMERCIAL_INVOICE",
        "shipping_advice": "SHIPPING_ADVICE",
        "shipping_schedule": "SHIPPING_SCHEDULE",
        "payment_request": "PAYMENT_REQUEST",
        "inspection_report": "INSPECTION_REPORT",
    }
    return mapping.get(classification.doc_type.value, "OTHER")


def _upsert_message(conn, message: SourceMessage, now: dt.datetime) -> tuple[str, bool]:
    """Dedup axis 1. Returns `(message_id, created)`."""
    existing = conn.execute(
        messages.select().with_only_columns(messages.c.id)
        .where(messages.c.graph_message_id == message.graph_message_id)
    ).scalar()
    if existing:
        return existing, False
    message_id = sc.new_id()
    conn.execute(messages.insert(), {
        "id": message_id,
        "graph_message_id": message.graph_message_id,
        "internet_message_id": message.internet_message_id,
        "mailbox": message.mailbox,
        "subject": message.subject or None,
        "from_address": message.from_address or None,
        "forwarded_by": message.forwarded_by,
        "sent_at": message.sent_at,
        "received_at": message.received_at,
        "ingested_at": now,
    })
    return message_id, True


def _link_attachment(conn, message_id: str, sha: str, filename: str) -> bool:
    already = conn.execute(
        message_attachments.select().with_only_columns(message_attachments.c.id)
        .where(message_attachments.c.message_id == message_id)
        .where(message_attachments.c.content_sha256 == sha)
    ).scalar()
    if already:
        return False
    conn.execute(message_attachments.insert(), {
        "id": sc.new_id(), "message_id": message_id,
        "content_sha256": sha, "filename": filename[:500],
    })
    return True


def _audit(conn, *, workflow, actor, actor_kind, event, now, **refs) -> None:
    """Append-only. Nothing in this module ever updates or deletes these rows."""
    conn.execute(audit_log.insert(), {
        "id": sc.new_id(),
        "occurred_at": now,
        "workflow": workflow,
        "actor": actor,
        "actor_kind": actor_kind,
        "event": event,
        "message_id": refs.get("message_id"),
        "shipment_id": refs.get("shipment_id"),
        "change_id": refs.get("change_id"),
        "from_state": refs.get("from_state"),
        "to_state": refs.get("to_state"),
        "detail_json": json.dumps(refs["detail"]) if refs.get("detail") else None,
    })


def _change_row(change: mt.ProposedChange, line: dict, shipment_id, po_id, sha, now) -> dict:
    """
    One `proposed_changes` row from one matcher output plus its source line.

    Canonical key columns come from `canonical.py` via the matcher's own key
    functions, so the row is keyed exactly the way the match was made -- and the
    verbatim `src_*` columns keep what the vendor printed, untouched. Those two
    facts are the whole point of the pair of column groups.
    """
    balance = change.line_balance or {}
    return {
        "id": sc.new_id(),
        "shipment_id": shipment_id,
        "shipment_po_id": po_id,
        "state": change.status,
        # canonical -- casefolded, '' where the document said nothing
        "key_style": mt.canonical(change.style_number),
        "key_color": mt.canonical(change.color),
        "key_size": mt._size_key(change.size),
        # The transport-mode recap row, canonical and never NULL -- '' for the
        # single-recap documents. Part of the canonical key, so it must be
        # written on EVERY row, not just the split ones.
        "key_recap_label": mt.canonical(change.recap_label),
        # verbatim -- never compared, only displayed and audited
        "src_style_text": change.style_number,
        "src_color_text": change.color,
        "src_size_text": change.size,
        "src_recap_label": (change.recap_label or None),
        "src_quantity_text": (
            None if line.get("quantity") is None else str(line["quantity"])
        ),
        "source_hint": (line.get("source_hint") or None),
        "source_sha256": sha,
        # the five review figures (change 6); outstanding is derived by v_review_lines
        "ns_line_id": change.line_id,
        "ns_item_internal_id": change.ns_item_internal_id,
        "current_quantity": balance.get("line_quantity"),
        "current_quantity_received": balance.get("quantity_received"),
        "proposed_quantity": change.proposed_quantity,
        # How that total was arrived at. Written because `proposed_quantity` is
        # now a TOTAL and does not say what it is a total of -- 228 on a row whose
        # slip printed 100 is unreadable without the base.
        "accumulation_basis": (change.accumulation or {}).get("basis"),
        "accumulation_base_quantity": (change.accumulation or {}).get("base_quantity"),
        "confidence_discharge": (change.confidence_discharge[:2000]
                                 if change.confidence_discharge else None),
        # NetSuite's date state at proposal time, for display beside the references
        "current_expected_receipt_date": _as_date(change.current_expected_receipt_date),
        "current_updated_receipt_date": _as_date(change.current_updated_receipt_date),
        "current_override_flag": change.current_override_flag,
        "ns_line_is_open": change.ns_line_is_open,
        "ns_line_closed": change.line_closed,
        # calibration: the tool's claim. The human half stays NULL until the
        # review UI fills it in -- that is the Phase 3 acceptance criterion.
        "extraction_confidence": change.extraction_confidence,
        "extraction_note": (change.extraction_note or None),
        "needs_review": change.extraction_confidence in REVIEW_CONFIDENCES,
        "attention_reason": (change.attention_reason or None),
        # How the colour was resolved. Written now because it cannot be
        # reconstructed later -- see schema.py on why.
        "colour_resolution_method": (change.colour_provenance or {}).get("method"),
        "colour_printed_key": (change.colour_provenance or {}).get("printed"),
        "colour_resolved_code": (change.colour_provenance or {}).get("code"),
        "colour_resolved_name": (change.colour_provenance or {}).get("name"),
        "colour_name_source_item_id": (
            (change.colour_provenance or {}).get("name_source_item_id")
        ),
        # How the size was composed, when it was. NULL on single-axis documents.
        # Written for the same reason as the colour columns: the pairing of a
        # column header with a row-block label is the whole inference and the
        # size string does not carry it.
        "size_composition_method": (change.size_composition or {}).get("method"),
        "src_size_axis_primary": (change.size_composition or {}).get("primary"),
        "src_size_axis_secondary": (change.size_composition or {}).get("secondary"),
        "created_at": now,
        "updated_at": now,
    }


def _as_date(value: Optional[str]) -> Optional[dt.date]:
    return dt.date.fromisoformat(value) if value else None


def _line_history(engine, po_keys: Sequence[str]) -> dict:
    """
    What this tool's OWN record says about every line on these POs.

    Returns `{(po_number_key, ns_line_id): matcher.LineHistory}`, which
    `build_proposed_changes` uses as the base for accumulation (Paula, 2026-09-16:
    a second slip adds to the first rather than replacing it).

    **Read from this database, deliberately, and never from NetSuite.** The
    obvious base for "previous total plus this shipment" is the line's current
    NetSuite quantity, and it is wrong: that is a field this tool writes, so using
    it would let the tool's own past output decide its next output, compounding
    any error instead of correcting it (RUNBOOK section 8 lesson 13). The full
    argument is in `matcher._accumulated_quantity`; this function is the half that
    supplies the uncontaminated number.

    Two queries because they answer two different questions:

    - **What did we WRITE?** A `proposed_changes` row with
      `quantity_write_status = 'WRITTEN'` *and* a QUANTITY `write_attempts` row
      settling it: SUCCESS, or ALREADY_PRESENT (migration 0015 -- the line was
      found holding exactly what an earlier, unconfirmed attempt of the same
      proposal sent; settled, though the tool cannot prove it made the change),
      or CONFIRMED (migration 0016 -- the line already held the approved figure,
      so nothing was sent; the approved figure is still the line's settled value,
      so the next slip accumulates onto it). Both are required: the status column is the intent and
      the attempt row is the evidence, and a row claiming one without the other is
      not something to do arithmetic on. This is also what excludes a proposal
      that was rejected, discarded, or approved but never written -- none of them
      moved the line, so none of them may move the base.
    - **What did we last SEE?** Any row carrying a `current_quantity`, written or
      not. Not a base -- an unwritten proposal changed nothing -- but the yardstick
      for "has this line been edited since we last looked".

    The latest of each wins, ordered by when the write actually landed rather than
    when it was approved, since that is the moment the line's value changed.

    **The ordering assumption, named because it is load-bearing:** "latest" is
    `write_attempts.attempted_at`, so this trusts that timestamp to track the order
    writes really reached NetSuite. Two overlapping runs against one line could in
    principle attempt writes out of the order their timestamps imply, and the wrong
    total would be picked as the base. That risk is inherent to any audit-trail
    base and is far smaller than the read-back-from-NetSuite failure it replaces --
    which compounds silently and forever, where this needs concurrent writes to the
    same line to bite at all. If the write path ever runs concurrently per line,
    order on a monotonic sequence rather than a clock.
    """
    # Local import: `schema` is this module's data layer and everything else here
    # goes through it. This is the one place needing a query builder directly.
    from sqlalchemy import select

    keys = [k for k in po_keys if k]
    if not keys:
        return {}

    pc, sp, wa = proposed_changes, shipment_pos, write_attempts
    observed: dict = {}
    written: dict = {}

    with engine.connect() as conn:
        for row in conn.execute(
            select(sp.c.po_number_key, pc.c.ns_line_id, pc.c.current_quantity, pc.c.created_at)
            .select_from(pc.join(sp, pc.c.shipment_po_id == sp.c.id))
            .where(sp.c.po_number_key.in_(keys))
            .where(pc.c.ns_line_id.is_not(None))
            .where(pc.c.current_quantity.is_not(None))
            .order_by(pc.c.created_at)
        ):
            # Ascending, so the last row for a key is the most recent observation.
            observed[(row.po_number_key, str(row.ns_line_id))] = (
                float(row.current_quantity), row.created_at,
            )

        for row in conn.execute(
            select(sp.c.po_number_key, pc.c.ns_line_id, pc.c.approved_quantity,
                   pc.c.id.label("change_id"), wa.c.attempted_at)
            .select_from(
                pc.join(sp, pc.c.shipment_po_id == sp.c.id)
                  .join(wa, wa.c.change_id == pc.c.id)
            )
            .where(sp.c.po_number_key.in_(keys))
            .where(pc.c.ns_line_id.is_not(None))
            .where(pc.c.quantity_write_status == "WRITTEN")
            .where(pc.c.approved_quantity.is_not(None))
            .where(wa.c.scope == "QUANTITY")
            .where(wa.c.outcome.in_(("SUCCESS", "ALREADY_PRESENT", "CONFIRMED")))
            .order_by(wa.c.attempted_at)
        ):
            key = (row.po_number_key, str(row.ns_line_id))
            prior = written.get(key)
            # Count DISTINCT changes, not attempt rows: one change retried after a
            # failure still wrote once.
            seen = set(prior[3]) if prior else set()
            seen.add(row.change_id)
            written[key] = (
                float(row.approved_quantity), row.attempted_at, row.change_id, seen,
            )

    history: dict = {}
    for key in set(observed) | set(written):
        obs = observed.get(key)
        wrt = written.get(key)
        history[key] = mt.LineHistory(
            po_number=key[0],
            line_id=key[1],
            written_quantity=wrt[0] if wrt else None,
            written_at=wrt[1].isoformat() if wrt and wrt[1] else None,
            written_change_id=wrt[2] if wrt else None,
            write_count=len(wrt[3]) if wrt else 0,
            observed_quantity=obs[0] if obs else None,
            observed_at=obs[1].isoformat() if obs and obs[1] else None,
        )
    return history


# ---------------------------------------------------------------------------
# the entry point
# ---------------------------------------------------------------------------


def ingest_shipment(
    engine,
    attachment_paths: Sequence[Union[str, Path]],
    *,
    message: Optional[SourceMessage] = None,
    client: Optional[NetSuiteClient] = None,
    extractor=None,
    actor: str = "system",
    cross_check: bool = True,
    now: Optional[dt.datetime] = None,
    display_names: Optional[dict] = None,
    allow_no_netsuite: bool = False,
) -> IngestReport:
    """
    Classify, parse, match and persist one shipment. Returns what it did.

    Idempotent: called twice on the same documents, the second call parses nothing
    and writes nothing but returns the first shipment's id with `created=False`.

    **Refuses to run without a live NetSuite client unless told to.** Without one
    every PO is `UNRESOLVED`, every line is `NEEDS_ATTENTION`, and nothing
    resolves -- a result that looks like a finished run and is really a run that
    never looked. A live run produced exactly that: "resolved to a NetSuite line:
    0 of 25", which read as a matching failure and was a missing client. Pass
    `allow_no_netsuite=True` to choose that mode deliberately; the point is that
    it has to be chosen.

    `display_names` maps stored paths to the filenames a human would recognise,
    for callers whose bytes are content-addressed. See `classify_attachments`.
    """
    # Unusable means "cannot resolve anything": no client, or a mock carrying no
    # data. A mock WITH data is a deliberate offline fixture that resolves
    # normally, so it is not degraded and is not refused.
    unusable = client is None or (
        getattr(client, "is_mock", False) and not getattr(client, "_mock_data", None)
    )
    if unusable and not allow_no_netsuite:
        raise ValueError(
            "ingest_shipment has no usable NetSuite client "
            f"({'none supplied' if client is None else 'mock client with no data'}), "
            "so every PO would be UNRESOLVED and every line NEEDS_ATTENTION -- a "
            "plausible-looking zero rather than a finding. Pass a live client, or "
            "allow_no_netsuite=True to choose this mode deliberately."
        )
    from attachment_classifier import classify_attachments
    from document_parsers import parse_shipment_email, removal_escalation

    now = now or _utcnow()
    paths = [Path(p) for p in attachment_paths]
    report = IngestReport()

    # THE classification for this ingest -- the only one. It decides what is
    # recorded AND, passed into `parse_shipment_email` below, what is parsed.
    # Bytes that already carry a stored verdict are not re-asked: the verdict on
    # record is replayed, so a re-extraction reaches the same gate decision.
    classification = classify_attachments(paths, extractor=extractor,
                                          display_names=display_names,
                                          stored_verdicts=_stored_verdicts(engine, paths))
    primary = classification.primary
    by_path = {c.path.resolve(): c for c in classification.selected + classification.excluded}

    with engine.begin() as conn:
        shas = {}
        for path in paths:
            shas[path.resolve()] = _upsert_attachment(
                conn, path, by_path.get(path.resolve()), now
            )
        message_id = None
        if message is not None:
            message_id, _created = _upsert_message(conn, message, now)
            for path in paths:
                _link_attachment(conn, message_id, shas[path.resolve()], path.name)

        primary_sha = shas.get(primary.path.resolve()) if primary else None

        # Dedup axis 2, and the reason it is checked HERE: before the extractor
        # runs. A re-ingest of forwarded mail costs no tokens.
        if primary_sha:
            existing = conn.execute(
                shipments.select().with_only_columns(shipments.c.id)
                .where(shipments.c.primary_attachment_sha == primary_sha)
                .where(shipments.c.superseded_by_shipment_id.is_(None))
            ).scalar()
            if existing:
                report.shipment_id = existing
                report.created = False
                report.reason = (
                    f"already ingested: content {primary_sha[:12]}... is the primary "
                    f"document of shipment {existing}. Nothing parsed, nothing written."
                )
                _audit(conn, workflow="PACKING_SLIP", actor=actor, actor_kind="SYSTEM",
                       event="INGEST_SKIPPED_DUPLICATE", now=now,
                       message_id=message_id, shipment_id=existing,
                       detail={"primary_attachment_sha": primary_sha})
                report.rows = {"audit_log": 1}
                return report

    # Parsing happens outside the transaction: it makes network calls to the
    # Anthropic API and can take tens of seconds, and holding a write transaction
    # open across that is a bad habit even on SQLite.
    #
    # Per-SHEET verdicts on record are replayed the same way as the file-level
    # ones above; any new ones are saved even if the parse then fails, so a retry
    # of this message reaches the same sheet selection rather than re-rolling it.
    sheet_verdicts = _stored_sheet_verdicts(engine, shas.values())
    try:
        parsed = parse_shipment_email(paths, extractor=extractor, cross_check=cross_check,
                                      display_names=display_names,
                                      classification=classification,
                                      sheet_verdicts=sheet_verdicts)
    finally:
        _save_sheet_verdicts(engine, sheet_verdicts)
    report.parse_warnings = list(parsed.warnings)

    # ONE canonical key per PO, however the extractor rendered it on each line.
    # Ungrouped raw strings made the same document ingest differently run to run --
    # see netsuite_client.po_number_key.
    po_keys = sorted({po_number_key(ln.get("po_number")) for ln in parsed.lines
                      if str(ln.get("po_number") or "").strip()})
    lines_by_key, resolution = _fetch_po_lines(client, po_keys)
    report.po_resolution = resolution

    # Per-PO colour vocabularies, built with the LIVE client because the matcher is
    # handed a mock one. Cached by item id for the whole ingest, then discarded.
    #
    # Built LAZILY, per PO: only if some colour on the slip does not already match a
    # code on that PO. A code-printing vendor therefore costs ZERO item reads, which
    # is the point -- eager construction would charge every shipment for a lookup
    # most of them never consult.
    colour_cache: dict = {}
    colour_lookups = {}
    if client is not None and not client.is_mock:
        for key, lines in lines_by_key.items():
            printed = {
                mt.canonical(ln.get("color"))
                for ln in parsed.lines
                if po_number_key(ln.get("po_number")) == key
            }
            codes = {mt.canonical(line.color) for line in lines}
            if not printed - codes:
                continue
            colour_lookups[key] = mt.build_colour_lookup(client, lines, cache=colour_cache)
        report.colour_reads = len(colour_cache)
        report.colour_names = {
            key: dict(sorted(lookup.display.items()))
            for key, lookup in colour_lookups.items()
        }
        missing = sorted({
            code for lookup in colour_lookups.values() for code in lookup.missing_names
        })
        if missing:
            report.unpopulated.append(
                "colour codes on these POs whose item carries no colour name, so a "
                f"printed NAME cannot resolve to them (code matching still works): {missing}"
            )

    # The matcher is handed a MOCK client holding exactly the lines already read.
    # Two reasons: it cannot make a surprise network call mid-diff, and an
    # unresolvable PO arrives as an empty line list (-> NEEDS_ATTENTION) instead of
    # an exception that would abort the whole shipment.
    changes = mt.build_proposed_changes(
        parsed.lines,
        NetSuiteClient(mock_data=lines_by_key),
        eta=parsed.ship_info.get("eta"),
        etd=parsed.ship_info.get("etd"),
        shipment_needs_manual_entry=parsed.needs_manual_entry,
        colour_lookups=colour_lookups,
        # What we previously wrote to these lines, from our own audit trail. This
        # is what makes a second slip ADD to the first (Paula, 2026-09-16) without
        # reading back a field we write -- see `_line_history`.
        line_history=_line_history(engine, po_keys),
    )

    # WHICH sheet supplied the matched lines. A multi-sheet workbook can hold
    # two documents describing one shipment -- Tainan sends a packing record and
    # an 8%-target plan in one file -- and the plan losing on a style code the PO
    # does not carry is the right outcome by coincidence, not by decision. This
    # records the choice so a change in that coincidence is visible.
    report.source_sheets = mt.source_sheet_summary(changes, parsed.lines)
    report.sheet_selection = mt.describe_sheet_selection(report.source_sheets)
    if report.sheet_selection:
        report.parse_warnings.append(report.sheet_selection)

    # Lines that will not persist because they carry no PO number: nothing to hang
    # them on. Named ON THE SHIPMENT here, before it is written -- the report-only
    # note below it was the one removal path that never reached the record.
    for line in parsed.lines:
        if not str(line.get("po_number") or "").strip():
            # Reason text is keyed in `document_parsers._REMOVAL_WORDING`.
            parsed.removed_lines.append({"line": line, "reason": "no PO number"})
            lost = (f"LINE NOT PERSISTED -- {line.get('style_number')}/{line.get('color')}/"
                    f"{line.get('size')}={line.get('quantity')} (source "
                    f"{line.get('source_hint')!r}) has no PO number, so there is no PO on "
                    "this shipment to attach it to.")
            parsed.warnings.append(lost)
            report.parse_warnings.append(lost)
    escalation = removal_escalation(parsed.extracted_line_count, parsed.removed_lines)
    if escalation:
        # FIRST, so it heads the shipment's warnings rather than trailing them.
        parsed.warnings.insert(0, escalation)
        report.parse_warnings.insert(0, escalation)
        logger.warning("%s", escalation)

    counts = {k: 0 for k in ("shipments", "shipment_sources", "shipment_pos",
                             "proposed_changes", "change_candidates", "audit_log")}
    counts["attachments"] = len(shas)
    counts["messages"] = 1 if message_id else 0
    counts["message_attachments"] = len(shas) if message_id else 0
    states: dict[str, int] = {}

    with engine.begin() as conn:
        shipment_id = sc.new_id()
        conn.execute(shipments.insert(), {
            "id": shipment_id,
            "origin": "VENDOR_EMAIL" if message_id else "PAULA_DIRECTED",
            "message_id": message_id,
            "primary_attachment_sha": primary_sha if message_id else None,
            "source_set_hash": hashlib.sha256(
                "".join(sorted(shas.values())).encode()
            ).hexdigest(),
            "vendor_name": parsed.vendor_name or None,
            # Reference only. Never promoted to a receipt date, and no column on
            # proposed_changes could hold one if it were.
            #
            # Stored EXACTLY as the vendor printed it -- "2026/6/27 19:40", not
            # "2026-06-27". The matcher normalises to ISO for display, and the
            # review screen can do the same; but normalising on the way in would
            # discard the printed time, which is real source text. Same rule as the
            # src_* columns on a line: keep what the document said, derive the rest.
            "vendor_etd": parsed.ship_info.get("etd"),
            "vendor_eta": parsed.ship_info.get("eta"),
            "parser": parsed.parser or None,
            "extractor_model": getattr(extractor, "model", None),
            # Calibration slices by this: a false-negative rate is meaningless if
            # the corpus mixes prompt revisions under one label.
            "extractor_prompt_version": _prompt_version(),
            "doc_needs_review": bool(parsed.needs_review),
            "needs_manual_entry": bool(parsed.needs_manual_entry),
            "parse_warnings_json": json.dumps(parsed.warnings) if parsed.warnings else None,
            "parse_notes_json": json.dumps(parsed.notes) if parsed.notes else None,
            "line_count": len(parsed.lines),
            "unit_total": sum(ln.get("quantity") or 0 for ln in parsed.lines),
            # What this shipment cost, primary plus every cross-check. Written
            # here because here is where the parse happened -- storing a figure
            # anywhere else means recomputing or guessing it later.
            # EVERY document this shipment paid for, primary and cross-checks.
            # `parsed.usage` is the primary's alone; summing `source_usage` is
            # what makes the shipment total agree with the sum of its rows.
            "extractor_input_tokens": _shipment_tokens(parsed, "input_tokens"),
            "extractor_output_tokens": _shipment_tokens(parsed, "output_tokens"),
            "created_by": actor,
            "created_at": now,
        })
        counts["shipments"] = 1

        for item in classification.selected + classification.excluded:
            sha = shas.get(item.path.resolve())
            if sha is None:
                continue
            role = ("PRIMARY" if primary is not None and item.path == primary.path
                    else "CROSS_CHECK" if item in classification.selected
                    else "EXCLUDED")
            # WHY THIS DOCUMENT DID NOT BECOME THE SHIPMENT, on the row rather
            # than in a warning string. A usable packing list that is not parsed
            # is a DROP -- its lines are not proposed and nobody is told -- and
            # until now the only trace was prose in `parse_warnings_json` naming
            # a SHA-256. One live run dropped two vendors' documents that way.
            #
            # This does not make an email carry several shipments; that is a
            # design question for real vendor mail. It makes the drop queryable.
            if role == "EXCLUDED":
                reason = getattr(item, "excluded_reason", None)
            elif role == "CROSS_CHECK":
                reason = (
                    f"usable packing list, NOT the shipment: "
                    f"{primary.display_name if primary else '(none)'} was selected as "
                    f"primary and this was read only to corroborate it. Its own lines "
                    f"were NOT proposed."
                )
            else:
                reason = None
            conn.execute(shipment_sources.insert(), {
                "id": sc.new_id(), "shipment_id": shipment_id, "content_sha256": sha,
                "role": role,
                "exclusion_reason": reason,
                "agreement_json": json.dumps({
                    "display_name": getattr(item, "display_name", "") or item.path.name,
                    "doc_type": _doc_type_value(item),
                    "lines_proposed": role == "PRIMARY",
                }),
                # Per document. NULL for one nothing read -- an EXCLUDED file was
                # never opened for data, which is different from opening it and
                # spending nothing. See migration 0006.
                **(_doc_usage(parsed, role, item.path)),
            })
            counts["shipment_sources"] += 1

        po_ids = {}
        for key in po_keys:
            info = resolution.get(key, {})
            # EVERY distinct rendering the vendor used for this PO, sorted.
            # Taking the first line's rendering looked fine and was not
            # deterministic: when one document says both `1624` and `PO0001624`,
            # which one came first varied between extractions, so this column
            # changed run to run even after the key stopped doing so. Showing both
            # is also the more truthful answer -- the column exists so a reviewer
            # sees what the vendor actually wrote, and the vendor wrote two things.
            renderings = sorted({
                str(ln.get("po_number")).strip()
                for ln in parsed.lines
                if po_number_key(ln.get("po_number")) == key
                and str(ln.get("po_number") or "").strip()
            })
            printed = " / ".join(renderings) if renderings else key
            po_id = sc.new_id()
            conn.execute(shipment_pos.insert(), {
                "id": po_id, "shipment_id": shipment_id,
                "po_number_printed": printed[:120], "po_number_key": key[:40],
                "ns_tranid": info.get("ns_tranid"),
                "ns_internal_id": info.get("ns_internal_id"),
                "resolution_status": info.get("status", "UNRESOLVED"),
                "resolution_strategy": info.get("strategy"),
                "resolved_at": now if info.get("status") == "RESOLVED" else None,
            })
            po_ids[key] = po_id
            counts["shipment_pos"] += 1

        for change, line in zip(changes, parsed.lines):
            key = po_number_key(line.get("po_number"))
            po_id = po_ids.get(key)
            if po_id is None:
                # A line with no PO number at all. The matcher already flags it;
                # there is no shipment_pos row to hang it on, so it cannot be
                # persisted as a change. Surfaced rather than dropped silently.
                report.unpopulated.append(
                    f"line {line.get('style_number')}/{line.get('color')}/"
                    f"{line.get('size')} has no PO number, so it has no shipment_pos "
                    "parent and was NOT persisted"
                )
                continue
            # The seeded transition table is the authority for this, including the
            # initial insert -- see schema.assert_transition.
            sc.assert_transition(conn, sc.STATE_INSERT, change.status)
            row = _change_row(change, line, shipment_id, po_id, shas.get(
                primary.path.resolve()) if primary else None, now)
            if row["source_sha256"] is None:
                # Invariant 1. Every proposed quantity names the document it came
                # from; a NULL here is how 44 PO 1624 lines were persisted with no
                # traceable source. Raising rolls the whole shipment back.
                raise IngestInvariantError(
                    f"proposed change {line.get('style_number')}/{line.get('color')}/"
                    f"{line.get('size')} on PO {key} has no source_sha256: no primary "
                    "attachment was selected for a shipment that produced lines. "
                    "Refusing to persist an untraceable proposal."
                )
            conn.execute(proposed_changes.insert(), row)
            counts["proposed_changes"] += 1
            states[change.status] = states.get(change.status, 0) + 1

            # Candidates come from a NEEDS_RESOLUTION (pick one of several) or a
            # NEEDS_ASSIGNMENT (pair N rows to N lines). Both need the same rows
            # in `change_candidates` -- that table already carries exactly the
            # fields a human compares -- so the two cases share the write rather
            # than growing a second table.
            for candidate in (
                change.candidate_lines
                or (change.assignment or {}).get("candidate_lines")
                or []
            ):
                conn.execute(change_candidates.insert(), {
                    "id": sc.new_id(), "change_id": row["id"],
                    "ns_line_id": str(candidate["line_id"]),
                    "quantity": candidate.get("quantity"),
                    "quantity_received": candidate.get("quantity_received"),
                    "quantity_billed": candidate.get("quantity_billed"),
                    "expected_receipt_date": _as_date(candidate.get("expected_receipt_date")),
                    "updated_receipt_date": _as_date(candidate.get("updated_receipt_date")),
                    "override_expected_receipt": candidate.get("override_expected_receipt"),
                    "rate": candidate.get("rate"),
                    "is_open": bool(candidate.get("is_open")),
                    "selected": False,
                })
                counts["change_candidates"] += 1

        if counts["proposed_changes"]:
            # Invariant 2, checked against what was WRITTEN, inside the same
            # transaction so a failure leaves nothing behind.
            _assert_primary_recorded(conn, shipment_id, message_id)

        _audit(conn, workflow="PACKING_SLIP", actor=actor, actor_kind="SYSTEM",
               event="SHIPMENT_INGESTED", now=now, message_id=message_id,
               shipment_id=shipment_id,
               detail={"parser": parsed.parser, "lines": len(parsed.lines),
                       "states": states, "po_keys": po_keys,
                       "source_sheets": report.source_sheets,
                       "sheet_selection": report.sheet_selection or None,
                       "lines_extracted": parsed.extracted_line_count,
                       "lines_removed": len(parsed.removed_lines)})
        counts["audit_log"] = 1
        if escalation:
            # A queryable event, not only prose: "which shipments lost over a
            # third of their lines" is one filter on `event`.
            _audit(conn, workflow="PACKING_SLIP", actor=actor, actor_kind="SYSTEM",
                   event="SHIPMENT_ROWS_LOST", now=now, message_id=message_id,
                   shipment_id=shipment_id,
                   detail={"lines_extracted": parsed.extracted_line_count,
                           "lines_removed": len(parsed.removed_lines),
                           "removed": [
                               {"reason": item["reason"],
                                "source_hint": item["line"].get("source_hint"),
                                "key": f"{item['line'].get('style_number')}/"
                                       f"{item['line'].get('color')}/{item['line'].get('size')}",
                                "quantity": item["line"].get("quantity")}
                               for item in parsed.removed_lines]})
            counts["audit_log"] += 1

    report.shipment_id = shipment_id
    report.created = True
    report.rows = counts
    report.states = states
    report.unpopulated.extend(_unpopulated_columns(client))
    return report


def _unpopulated_columns(client: Optional[NetSuiteClient]) -> list[str]:
    """
    Schema columns this pipeline cannot fill yet, and why.

    Reported rather than defaulted. A plausible-looking default in one of these
    would be indistinguishable from a real value later, which is the failure mode
    worth avoiding -- an empty column is a question, a wrong one is not.
    """
    gaps = [
        "shipment_sources.agreement_json -- the cross-check result is currently a "
        "warning string on ParseResult, not structured data",
        "messages.* -- no Graph client yet (Phase 2 item 2); the caller supplies a "
        "SourceMessage or omits it",
        "proposed_changes.human_verdict / verdict_by / verdict_at -- filled by the "
        "review UI (Phase 3 acceptance criterion), by design",
        "proposed_changes.approved_* / confirmed_receipt_date / *_write_status -- "
        "filled at approval and write-back (Phase 3), by design",
    ]
    if client is None or client.is_mock:
        gaps.append(
            "NetSuite snapshot columns (ns_line_id, current_quantity, "
            "current_quantity_received, current_*_date, current_override_flag, "
            "ns_line_closed) -- no live NetSuite client was supplied, so nothing "
            "was read and these stay NULL"
        )
    return gaps
