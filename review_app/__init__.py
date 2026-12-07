"""
The Phase 3 review UI, v1: a local FastAPI app for Paula to approve or reject
proposed PO changes, one PO at a time.

**Approve does not wait for NetSuite** (since 2026-12-07; Deployment Plan section
6.2). It records the verdicts, the write-started marker and the request's claim in
one transaction, hands the request to a dispatcher, and shows the result page at
once; the page polls `/po/{id}/status` for the outcome. The write itself
(`write_path.write_po_batch`) runs wherever the dispatcher sends it. So this
package takes NOTHING from the write side:
`test_review_app.test_review_app_never_imports_netsuite_client` fails on any route
to `netsuite_client`, `matcher`, `ingest` or `write_path` -- `write_po_batch`
included, which this package was permitted until 2026-12-07.

**The dispatcher is `write_worker.dispatch`** (step 3, 2026-12-07): a thread started
before the response, never FastAPI's `BackgroundTasks` (Deployment Plan section
10, CHECK item 12). `serve_review.py` wires it in, with the sweeper, from outside
this package. `python -m review_app` starts with none: pages only, and Approve and
"send again" refuse before recording anything.

Requirements are `PO-Update-Automation-Phase3-Requirements.md`; each section of
the per-PO page cites the entry it implements. To review WITH writes:

    set PO_AGENT_REVIEWER=<the person whose decision this records>
    .venv\\Scripts\\python serve_review.py --db sqlite:///<database> ^
        --blob-root %USERPROFILE%\\.po-agent\\attachments
"""
