"""
The routes. Thin: every decision lives in `review_app.data`.

Local-only by design: `__main__` binds 127.0.0.1. There is no login, so two
things stand in for one. Every page and every recorded verdict names the
configured reviewer (`Settings.reviewer`). And every POST carries a per-process
token: without it, any web page open in the same browser could submit an
approval to 127.0.0.1.

**Approve does not wait for NetSuite** (Kiko, 2026-12-07; Deployment Plan section
6.2, the long-Approve decision). It records the verdicts, the write-started marker
and the request's claim in ONE transaction (`data.approve`), hands the request to
the `dispatch` callable it was given, and redirects to the result page at once.
That page polls `/po/{id}/status` until the write's outcome is known. "Send again"
works the same way (`data.request_write`).

**This package imports nothing that can write to NetSuite.** The write runs in
whatever `dispatch` hands the request to, which the composition root supplies
(`test_review_app_never_imports_netsuite_client`). With no dispatcher, Approve and
"send again" refuse before recording anything: a request nothing would ever run
must not be opened.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import logging
import secrets
from pathlib import Path
from typing import Callable, Optional

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from review_app import data, wording
from review_app.settings import Settings, SettingsError

logger = logging.getLogger(__name__)

#: Hands one write request to whatever runs the write, and returns PROMPTLY: it
#: must not perform the write in the caller's request.
#:
#: The request carries NO claim (Kiko, 2026-12-07): the worker it reaches takes
#: one with the conditional UPDATE, so a request handed over twice -- a dispatcher
#: that raised after delivering, the sweeper -- is written once. A raise is only
#: logged; the request stays open and unclaimed, and the sweeper hands it on. The
#: one dispatcher is `write_worker.dispatch` (a thread), wired in `serve_review.py`.
Dispatch = Callable[[data.WriteRequest], None]

NO_DISPATCHER = data.ReviewRefused(
    "Approving is switched off in this copy of the review app: nothing is set up to "
    "send the update to NetSuite, so nothing was saved.", 503,
    title="Approving is switched off",
    detail="create_app was given no write dispatcher: started with `python -m "
           "review_app` (view only) rather than serve_review.py")

TEMPLATES = Path(__file__).resolve().parent / "templates"


def _qty(value) -> str:
    if value is None:
        return "–"
    text = format(value, "f") if not isinstance(value, str) else value
    return text.rstrip("0").rstrip(".") if "." in text else text


def create_app(settings: Settings, engine=None, now=None,
               dispatch: Optional[Dispatch] = None) -> FastAPI:
    import schema as sc

    import config
    from attachment_store import LocalStore, store_from_setting

    engine = engine or sc.connect(settings.db_url)
    clock = now or (lambda: dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0))
    # Attachment bytes: the store Settings names, else EXACTLY `blob_root`. Settings is
    # the only source here -- the entry points read the environment into it. Letting
    # an unset value fall through to the environment silently overrode `blob_root`
    # with whatever PO_AGENT_ATTACHMENT_STORE held (found by the tests, 2026-12-07).
    store = (store_from_setting(settings.attachment_store) if settings.attachment_store
             else LocalStore(settings.blob_root))
    # THE CSRF TOKEN IS PER USER, NOT PER PROCESS (Deployment Plan section 2.2). It is
    # an HMAC of the reviewer's identity under `csrf_key`, so every instance issues
    # and accepts the same token, a restart invalidates nothing, and one person's
    # token is not another's. Without a configured key (local runs) a random key per
    # process: as before, and fine for one process -- never for hosting.
    hosted = (str(settings.attachment_store or "").lower().startswith("https://")
              or str(settings.unrecorded_writes or "").lower().startswith("https://"))
    if hosted and settings.csrf_key is None:
        # An app wired to Azure storage is a hosted app, on several instances: a
        # per-process key there gives intermittent "page expired" on every POST that
        # lands on another instance -- the failure the per-user token exists to end.
        # Refused at start, not discovered by Paula (code review, 2026-12-07).
        raise SettingsError(
            "PO_AGENT_CSRF_KEY is not set, but this app is configured for Azure storage "
            "(hosting). Set it to 32+ random characters, the same on every instance.")
    csrf_key = settings.csrf_key or secrets.token_bytes(32)
    if settings.csrf_key is None:
        logger.info("no PO_AGENT_CSRF_KEY: using a per-process CSRF key (local only)")

    def identity(request: Optional[Request] = None) -> str:
        """Who is acting: the ONE source for every attribution -- the CSRF token,
        `verdict_by`, `started_by`, `finished_by`, the audit actor. Today the
        configured reviewer, there being no sign-in; from Easy Auth's principal once
        it lands (Deployment Plan section 4.3). Changing this one function moves the
        token and the record together, so the two can never name different people."""
        return settings.reviewer

    def csrf_for(user: str) -> str:
        return hmac.new(csrf_key, b"po-agent review csrf v1\x00" + user.encode("utf-8"),
                        hashlib.sha256).hexdigest()

    app = FastAPI(title="PO review", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(TEMPLATES))
    templates.env.filters["qty"] = _qty
    # The fallback sentence for a reason wording.py does not recognise. po.html never
    # states it once for several lines: their raw reasons may differ behind it.
    templates.env.globals["UNRECOGNISED_REASON"] = wording.UNRECOGNISED
    #: The token for the configured reviewer -- what a page shows them, and what
    #: tests post. `csrf_for` makes any user's.
    app.state.csrf = csrf_for(identity())
    app.state.csrf_for = csrf_for

    def unrecorded_landed() -> list:
        """Writes that reached -- or may have reached -- NetSuite with no record: the
        worst outcome there is, so EVERY page says so until the file is reconciled.
        An entry that will not parse counts too: it might be one."""
        return [e for e in config.read_unrecorded_writes(settings.unrecorded_writes)
                if e.get("reached_netsuite") in (True, "unknown") or "unparsed" in e]

    def unreadable_emails() -> tuple[list, bool]:
        """Emails recorded as unprocessable and not yet cleared, for EVERY page, like
        the unrecorded writes above. If the database cannot be asked, the page says
        so rather than showing nothing: an empty list would read as "none"."""
        try:
            with engine.connect() as conn:
                return data.unprocessable_messages(conn), False
        except Exception:  # noqa: BLE001 -- the banner must not take the page down
            logger.exception("could not read unprocessable messages for the banner")
            return [], True

    def page(request: Request, name: str, status: int = 200, **context) -> HTMLResponse:
        unreadable, unreadable_unknown = unreadable_emails()
        context.update(request=request, reviewer=identity(request),
                       csrf=csrf_for(identity(request)),
                       unrecorded=unrecorded_landed(),
                       # Without its SAS: in hosting this is a blob URL, a secret.
                       unrecorded_file=config.describe_unrecorded_target(
                           settings.unrecorded_writes),
                       unreadable=unreadable, unreadable_unknown=unreadable_unknown)
        return templates.TemplateResponse(request, name, context, status_code=status)

    def refuse(request: Request, exc: data.ReviewRefused) -> HTMLResponse:
        return page(request, "message.html", status=exc.status, title=exc.title,
                    message=str(exc), detail=exc.detail)

    def check_csrf(token: Optional[str], request: Optional[Request] = None) -> None:
        # Bytes, not str: compare_digest raises TypeError on a non-ASCII str, which
        # turned a forged token with an accent in it into a 500 (code review).
        expected = csrf_for(identity(request)).encode("ascii")
        if not token or not secrets.compare_digest(token.encode("utf-8"), expected):
            raise data.ReviewRefused(
                "This page has expired, so nothing was saved. Reload it and try again.", 403,
                detail="form token missing, or not this reviewer's under this key")

    @app.get("/", response_class=HTMLResponse)
    def queue(request: Request):
        with engine.connect() as conn:
            entries = data.list_queue(conn)
        # A PO with no open line at processing time was never actionable: it is
        # left out entirely, and nothing in the interface links to where it went.
        main = [e for e in entries if not e.view.no_action_possible]
        return page(request, "queue.html", entries=main, heading="Purchase orders to review")

    @app.get("/no-action", response_class=HTMLResponse)
    def no_action(request: Request):
        with engine.connect() as conn:
            everything = data.list_queue(conn)
        entries = [e for e in everything if e.view.no_action_possible]
        # Already received with every figure agreeing: on ANY PO, including ones still
        # in the queue for their other lines. The reviewer never sees these lines.
        no_action_lines = [(e.view, ln) for e in everything for ln in e.view.no_action_lines]
        # DIAGNOSTIC ONLY: reachable by URL, linked from nowhere.
        return page(request, "queue.html", entries=entries, no_action_view=True,
                    no_action_lines=no_action_lines,
                    heading="Diagnostic: nothing for the reviewer to do "
                            "(not shown to the reviewer)")

    @app.get("/po/{shipment_po_id}", response_class=HTMLResponse)
    def po(request: Request, shipment_po_id: str):
        with engine.connect() as conn:
            view = data.load_po(conn, shipment_po_id)
        if view is None:
            return refuse(request, data.ReviewRefused(
                "This PO isn't in your review list.", 404, title="Not found",
                detail=f"no shipment_pos row {shipment_po_id!r}"))
        with engine.connect() as conn:
            has_results = data.has_write_results(conn, shipment_po_id)
        return page(request, "po.html", view=view, has_results=has_results)

    def hand_over(write: Optional[data.WriteRequest]) -> None:
        """Dispatch a committed request. If the dispatcher fails, the request stays
        open and UNCLAIMED: the page reads "starting" until the dispatch threshold,
        then "not started", and the sweeper hands it on (the po_writes rules). Nothing
        to undo here -- Approve holds no claim. Logged at ERROR."""
        if write is None:
            return
        try:
            dispatch(write)
        except Exception:  # noqa: BLE001 -- the sweeper recovers it; logged
            logger.exception("could not dispatch write request %s for shipment_po %s; the "
                             "sweeper will hand it on", write.id, write.shipment_po_id)

    def result_page(shipment_po_id: str) -> RedirectResponse:
        return RedirectResponse(f"/po/{shipment_po_id}/result", status_code=303)

    @app.post("/po/{shipment_po_id}/approve")
    def approve(request: Request, shipment_po_id: str, csrf_token: str = Form(""),
                fingerprint: str = Form("")):
        try:
            check_csrf(csrf_token, request)
            if dispatch is None:
                raise NO_DISPATCHER
        except data.ReviewRefused as exc:
            return refuse(request, exc)
        # A repeated Approve -- its first response was lost, or the button was pressed
        # again -- leads back to the result page, never to a second approval or to the
        # "something changed" refusal, whose wording would confuse here.
        with engine.connect() as conn:
            if data.open_write_request(conn, shipment_po_id) is not None:
                return result_page(shipment_po_id)
        try:
            counts = data.approve(engine, shipment_po_id, reviewer=identity(request),
                                  fingerprint=fingerprint, now=clock())
        except data.ReviewRefused as exc:
            with engine.connect() as conn:
                view = data.load_po(conn, shipment_po_id)
                already = (view is not None and not view.awaiting
                           and data.has_write_request(conn, shipment_po_id))
            if already:  # decided and sent already: this was the same click again
                return result_page(shipment_po_id)
            return refuse(request, exc)
        hand_over(counts["write"])
        return result_page(shipment_po_id)

    @app.post("/po/{shipment_po_id}/write")
    def write_again(request: Request, shipment_po_id: str, csrf_token: str = Form("")):
        """Send the approved lines that aren't written yet. Per-line retry, no
        re-approval (partial-failure ruling, Paula 2026-09-16). Like Approve, it
        opens a request and does not wait for the write."""
        try:
            check_csrf(csrf_token, request)
            if dispatch is None:
                raise NO_DISPATCHER
            write = data.request_write(engine, shipment_po_id, reviewer=identity(request))
        except data.ReviewRefused as exc:
            return refuse(request, exc)
        hand_over(write)
        return result_page(shipment_po_id)

    @app.get("/po/{shipment_po_id}/status")
    def status(shipment_po_id: str):
        """Where the PO's write stands, for the result page to poll. Read-only, and
        rebuilt from the records on every call, so a lost poll costs nothing."""
        with engine.connect() as conn:
            if data.load_po(conn, shipment_po_id) is None:
                return JSONResponse({"state": "unknown", "message": "no such PO"},
                                    status_code=404)
            current = data.write_status(conn, shipment_po_id)
        return JSONResponse(current.as_json(), headers={"Cache-Control": "no-store"})

    @app.post("/po/{shipment_po_id}/give-up")
    def give_up(request: Request, shipment_po_id: str, csrf_token: str = Form("")):
        """Leave the unwritten lines as they are in NetSuite: the reviewer's decision."""
        try:
            check_csrf(csrf_token, request)
            data.give_up(engine, shipment_po_id, reviewer=identity(request), now=clock())
        except data.ReviewRefused as exc:
            return refuse(request, exc)
        return RedirectResponse(f"/po/{shipment_po_id}/result", status_code=303)

    @app.get("/po/{shipment_po_id}/result", response_class=HTMLResponse)
    def result(request: Request, shipment_po_id: str):
        with engine.connect() as conn:
            view = data.load_po(conn, shipment_po_id)
            if view is None:
                return refuse(request, data.ReviewRefused(
                    "This PO isn't in your review list.", 404, title="Not found",
                    detail=f"no shipment_pos row {shipment_po_id!r}"))
            current = data.write_status(conn, shipment_po_id)
            results = data.write_results(conn, shipment_po_id)
            # Nothing to send again, and nothing to give up, while a write runs:
            # "send again" during a write is the double write (section 6.2). A lost
            # dispatch (NOT_STARTED) still polls, for the sweeper, but she may send it.
            running = current.state == data.IN_PROGRESS
            retry = 0 if running else data.retryable_count(conn, shipment_po_id)
            unwritten = 0 if running else data.unwritten_count(conn, shipment_po_id)
        groups = [(key, heading, [r for r in results if r.group == key])
                  for key, heading in data.RESULT_GROUPS]
        return page(request, "result.html", view=view, retry=retry, unwritten=unwritten,
                    groups=[g for g in groups if g[2]], write=current,
                    poll_limit_s=int(data.POLL_LIMIT.total_seconds()))

    @app.post("/po/{shipment_po_id}/reject")
    def reject(request: Request, shipment_po_id: str, csrf_token: str = Form(""),
               fingerprint: str = Form(""), reason: str = Form(""),
               confirmed: str = Form("")):
        """Per PO, in two steps (Kiko, 2026-11-09): the first POST records nothing
        and shows what the Reject covers; only `confirmed=yes` goes through."""
        try:
            check_csrf(csrf_token, request)
            if confirmed != "yes":
                with engine.connect() as conn:
                    view, sentence, cleaned = data.reject_preview(
                        conn, shipment_po_id, reason=reason, fingerprint=fingerprint)
                return page(request, "reject_confirm.html", view=view, sentence=sentence,
                            reason=cleaned, fingerprint=fingerprint)
            data.reject(engine, shipment_po_id, reviewer=identity(request), reason=reason,
                        fingerprint=fingerprint, now=clock())
        except data.ReviewRefused as exc:
            return refuse(request, exc)
        return RedirectResponse(f"/po/{shipment_po_id}", status_code=303)

    @app.get("/source/{change_id}")
    def source(request: Request, change_id: str):
        try:
            with engine.connect() as conn:
                content, name = data.resolve_source(conn, change_id, store)
        except data.ReviewRefused as exc:
            return refuse(request, exc)
        # The bytes just verified against the proposal's SHA-256, never a second read.
        return Response(content, media_type="application/octet-stream", headers={
            "Content-Disposition": data.content_disposition(name),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        })

    return app
