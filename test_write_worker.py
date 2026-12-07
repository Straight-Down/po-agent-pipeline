"""
Step 3 of the Approve rework: the write worker, its claim, and the sweeper.
Offline: NetSuite is `test_write_path`'s fake behind the REAL client.

The database goes through `dialect_target`, so `--mssql` runs every test here on
SQL Server -- which matters more here than anywhere: every "now" is the
DATABASE's clock, compiled per engine (`write_requests.utc_now`), and a clock
expression that works on one engine proves nothing about the other.

    python -m pytest test_write_worker.py -q
    python -m pytest test_write_worker.py -q --mssql
"""

from __future__ import annotations

import datetime as dt
import logging
import tempfile
import threading
import time
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.dialects import mssql, postgresql, sqlite
from sqlalchemy.exc import CompileError

import schema as sc
import write_requests as wr
import write_worker
from schema import po_writes, write_attempts
from test_schema import mk_po, mk_shipment
from test_write_path import client_for, guarded, po_world

_results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> bool:
    _results.append((bool(ok), name, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  --  {detail}" if detail else ""))
    return bool(ok)


def section(title: str) -> None:
    print()
    print(f"--- {title} " + "-" * max(0, 70 - len(title)))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _Captured(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.records: list = []

    def emit(self, record):
        self.records.append(record)


def capture_errors():
    """Collect the worker's ERROR records. The logger is re-enabled for the capture:
    Alembic's `env.py` calls `logging.config.fileConfig`, which DISABLES every logger
    that already exists, so after any migration test in the same run the worker's
    records would otherwise vanish and these checks fail for a reason that is not
    the worker's."""
    logger = logging.getLogger("write_worker")
    handler = _Captured()
    handler.was_disabled = logger.disabled
    logger.disabled = False
    logger.addHandler(handler)
    return handler


def release_capture(handler):
    logger = logging.getLogger("write_worker")
    logger.removeHandler(handler)
    logger.disabled = handler.was_disabled


def open_request(engine, shipment_po_id) -> str:
    request_id = sc.new_id()
    with engine.begin() as conn:
        conn.execute(wr.open_request(request_id, shipment_po_id, "Paula <p@example.test>"))
    return request_id


def row(engine, request_id) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(po_writes, *wr.flags())
                                 .where(po_writes.c.id == request_id)).mappings().one())


def age(engine, request_id, *, started=None, claimed=None, expires=None, **values):
    """Set timestamps to the DATABASE's now plus an offset in seconds -- never an
    application time -- so a test moves time on the clock the claims read."""
    for column, offset in (("started_at", started), ("claimed_at", claimed),
                           ("claim_expires_at", expires)):
        if offset is not None:
            values[column] = wr.utc_now(offset)
    with engine.begin() as conn:
        conn.execute(update(po_writes).where(po_writes.c.id == request_id).values(**values))


def patched_write(replacement):
    """Swap the write the worker calls; returns the restore function."""
    real = write_worker.write_po_batch
    write_worker.write_po_batch = replacement

    def restore():
        write_worker.write_po_batch = real
    return restore


# ---------------------------------------------------------------------------
# The database's clock
# ---------------------------------------------------------------------------


def test_no_statement_carries_an_application_timestamp() -> None:
    """
    Every claim statement takes "now" from the DATABASE, inside the statement
    (Kiko, 2026-12-07). Compiled for both engines, none may carry a datetime
    parameter -- which is what an application timestamp would be -- and each must
    call the server's own UTC function. An engine with no compiler is refused.
    """
    section("every claim statement's 'now' is the database's clock, on both engines")
    statements = {
        "claim": wr.claim("r", "t"), "renew": wr.renew("r", "t"), "finish": wr.finish("r", "t"),
        "release after a crash": wr.release_after_crash("r", "t"),
        "fail at the cap": wr.fail_at_cap("r"), "give up": wr.give_up("r", "Paula"),
        "open a request": wr.open_request("r", "po", "Paula"),
        "what the sweeper re-dispatches": wr.sweepable(), "what is at the cap": wr.capped(),
        "the status flags": select(po_writes.c.id, *wr.flags()),
    }
    for engine_name, dialect, marker in (("SQL Server", mssql.dialect(), "SYSUTCDATETIME()"),
                                         ("SQLite", sqlite.dialect(), "datetime('now'")):
        bad = []
        for label, stmt in statements.items():
            compiled = stmt.compile(dialect=dialect)
            stamps = [k for k, v in compiled.params.items()
                      if isinstance(v, (dt.datetime, dt.date))]
            if stamps or marker not in str(compiled):
                bad.append(f"{label}: {stamps or 'no ' + marker}")
        check(not bad, f"{engine_name}: all {len(statements)} statements call {marker} and "
              "send no timestamp", "; ".join(bad) or "")
    try:
        wr.claim("r", "t").compile(dialect=postgresql.dialect())
        refused = False
    except CompileError:
        refused = True
    check(refused, "an engine with no clock compiler is refused, never given a guess")


def test_the_stored_times_are_the_databases() -> None:
    section("started_at, claimed_at and the expiry are written by the database's clock")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, po, _changes, _ns = po_world(sqlite_file=Path(td) / "clock-test.db")
        try:
            request_id = open_request(engine, po)
            token = write_worker.claim(engine, request_id)
            r = row(engine, request_id)
            check(token is not None and r["claim_count"] == 1 and r["live"] == 1,
                  "the worker claims the unclaimed request")
            started_gap = abs((r["db_now"] - r["started_at"]).total_seconds())
            ttl = (r["claim_expires_at"] - r["claimed_at"]).total_seconds()
            check(started_gap < 60 and abs(ttl - wr.CLAIM_TTL_SECONDS) <= 1,
                  "started_at is the database's now, and the claim runs for its TTL from the "
                  "database's now", f"started {started_gap:.1f}s before db now; ttl {ttl:.0f}s")
        finally:
            engine.dispose()


# ---------------------------------------------------------------------------
# One request
# ---------------------------------------------------------------------------


def test_a_worker_claims_writes_and_finishes() -> None:
    section("the worker: claim, write under the claim, finish COMPLETED")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, po, _changes, ns = po_world(sqlite_file=Path(td) / "worker-test.db")
        try:
            request_id = open_request(engine, po)
            outcome = guarded(write_worker.run_request, engine, request_id,
                              client=client_for(ns))
            r = row(engine, request_id)
            check(outcome == "completed" and r["finish_reason"] == "COMPLETED"
                  and r["claim_count"] == 1 and r["finished_at"] is not None,
                  "it completes: one claim, finished COMPLETED", outcome)
            check(len(ns.patches()) == 1, "one batch PATCH reached NetSuite",
                  str(len(ns.patches())))
            with engine.connect() as conn:
                linked = conn.execute(select(write_attempts.c.po_write_id)).scalars().all()
            check(linked and set(linked) == {request_id},
                  "every attempt names the request it ran under", str(set(linked)))
            check(guarded(write_worker.run_request, engine, request_id,
                          client=client_for(ns)) == "not claimed" and len(ns.patches()) == 1,
                  "a second run of a finished request claims nothing and sends nothing")
        finally:
            engine.dispose()


def test_a_held_claim_stops_a_second_worker() -> None:
    section("two workers, one request: the second finds the claim held")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, po, _changes, ns = po_world(sqlite_file=Path(td) / "held-test.db")
        try:
            request_id = open_request(engine, po)
            first = write_worker.claim(engine, request_id)
            check(first is not None and write_worker.claim(engine, request_id) is None,
                  "a live claim cannot be taken (a redelivery, a sweeper racing a worker)")
            check(write_worker.run_request(engine, request_id, client=client_for(ns))
                  == "not claimed" and ns.patches() == [],
                  "so the second worker writes nothing")
            age(engine, request_id, claimed=-120, expires=-60)
            second = write_worker.claim(engine, request_id)
            check(second not in (None, first) and row(engine, request_id)["claim_count"] == 2,
                  "once expired by the database's clock, a new worker takes it over (claim 2)")
            age(engine, request_id, claimed=-120, expires=-60)
            check(write_worker.claim(engine, request_id) is not None
                  and row(engine, request_id)["claim_count"] == wr.MAX_CLAIMS,
                  "a third claim is the last")
            age(engine, request_id, claimed=-120, expires=-60)
            check(write_worker.claim(engine, request_id) is None,
                  "and a fourth is refused, expired or not: three claims in all")
        finally:
            engine.dispose()


def test_two_workers_racing_for_one_claim_get_one() -> None:
    """
    The claim is the only lock between two workers -- a redelivery and a sweeper, a
    sweeper and a slow worker. Several workers released at once by a barrier race
    for one request's claim; exactly one must get it, on SQLite (the write lock)
    and on SQL Server (the row lock, and the predicate re-evaluated after it, which
    holds under READ_COMMITTED_SNAPSHOT too). Repeated, so one lucky ordering
    cannot pass it. A worker that hits a link error RAISES it, never records it as
    a lost race (CLAUDE.md: only a raised connection-class error is re-run).
    """
    section("several workers race for one request's claim: exactly one gets it")
    racers, rounds = 4, 3
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, po, _changes, _ns = po_world(sqlite_file=Path(td) / "claim-race-test.db")
        try:
            for n in range(rounds):
                request_id = open_request(engine, po)
                barrier, tokens, errors = threading.Barrier(racers), [], []

                def race():
                    try:
                        barrier.wait(timeout=30)
                        tokens.append(write_worker.claim(engine, request_id))
                    except Exception as exc:  # noqa: BLE001 -- re-raised below
                        errors.append(exc)
                threads = [threading.Thread(target=race) for _ in range(racers)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=60)
                if errors:
                    raise errors[0]
                won = [t for t in tokens if t is not None]
                r = row(engine, request_id)
                check(len(tokens) == racers and len(won) == 1 and r["claim_count"] == 1
                      and r["claim_token"] == won[0],
                      f"round {n + 1}: {racers} workers, exactly one claim taken",
                      f"{len(won)} won, claim_count {r['claim_count']}")
                with engine.begin() as conn:  # free the PO for the next round
                    conn.execute(update(po_writes).where(po_writes.c.id == request_id)
                                 .values(finished_at=wr.utc_now(), finish_reason="COMPLETED"))
        finally:
            engine.dispose()


def test_the_claim_is_renewed_while_the_write_runs() -> None:
    section("a long write keeps its claim: renewed while it runs")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, po, _changes, ns = po_world(sqlite_file=Path(td) / "renew-test.db")
        seen: list = []
        real = write_worker.write_po_batch

        def slow(engine_, shipment_po_id, **kw):
            seen.append(row(engine, request_id)["claim_expires_at"])
            time.sleep(2.5)
            seen.append(row(engine, request_id)["claim_expires_at"])
            return real(engine_, shipment_po_id, **kw)

        restore = patched_write(slow)
        try:
            request_id = open_request(engine, po)
            outcome = guarded(write_worker.run_request, engine, request_id,
                              client=client_for(ns), renew_every=1.0)
            check(outcome == "completed" and len(seen) == 2 and seen[1] > seen[0],
                  "the expiry moved forward while the write ran, by the database's clock",
                  f"{seen[0]} -> {seen[1]}" if len(seen) == 2 else str(seen))
        finally:
            restore()
            engine.dispose()


def test_a_write_that_raises_lets_the_claim_go() -> None:
    section("a write that RAISES: logged at ERROR, and its claim let go for the sweeper")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, po, _changes, _ns = po_world(sqlite_file=Path(td) / "raise-test.db")

        def boom(*_a, **_k):
            raise RuntimeError("a bug in the write path")

        restore, errors = patched_write(boom), capture_errors()
        try:
            request_id = open_request(engine, po)
            outcome = write_worker.run_request(engine, request_id)
            time.sleep(2.1)  # the claim was set to lapse one second after "now"
            r = row(engine, request_id)
            check(outcome == "raised" and r["finished_at"] is None and r["expired"] == 1,
                  "not finished, and the claim has lapsed: the sweeper takes it on now, not "
                  "after the full TTL", f"{outcome} expired={r['expired']}")
            check(any("RAISED" in rec.getMessage() and rec.exc_info for rec in errors.records),
                  "and it is logged at ERROR with its traceback")
            with engine.connect() as conn:
                due = conn.execute(wr.sweepable()).scalars().all()
            check(request_id in due, "the sweeper sees it as due")
        finally:
            restore()
            release_capture(errors)
            engine.dispose()


def test_a_worker_whose_claim_was_taken_cannot_finish() -> None:
    section("a worker whose claim was taken over cannot stamp the request COMPLETED")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, po, _changes, ns = po_world(sqlite_file=Path(td) / "fence-test.db")
        real = write_worker.write_po_batch

        def taken_over(engine_, shipment_po_id, **kw):
            result = real(engine_, shipment_po_id, **kw)
            with engine.begin() as conn:  # meanwhile, a successor took the claim
                conn.execute(update(po_writes).where(po_writes.c.id == request_id)
                             .values(claim_token="the-successor"))
            return result

        restore, errors = patched_write(taken_over), capture_errors()
        try:
            request_id = open_request(engine, po)
            outcome = guarded(write_worker.run_request, engine, request_id,
                              client=client_for(ns))
            r = row(engine, request_id)
            check(outcome == "finish refused" and r["finished_at"] is None
                  and r["claim_token"] == "the-successor",
                  "its finish touches nothing: the request stays its successor's", outcome)
            check(any("taken over" in rec.getMessage() for rec in errors.records),
                  "and it says so at ERROR")
        finally:
            restore()
            release_capture(errors)
            engine.dispose()


def test_dispatch_returns_at_once_and_the_thread_writes() -> None:
    section("dispatch: a thread, started and returned from at once; the write lands after")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, po, _changes, ns = po_world(sqlite_file=Path(td) / "thread-test.db")
        real = write_worker.write_po_batch

        def slow(engine_, shipment_po_id, **kw):
            time.sleep(1.5)
            return real(engine_, shipment_po_id, **kw)

        restore = patched_write(slow)
        try:
            request_id = open_request(engine, po)
            started = time.monotonic()
            thread = write_worker.dispatch(engine, request_id, client=client_for(ns))
            returned_after = time.monotonic() - started
            check(returned_after < 0.5 and thread.is_alive() and not thread.daemon,
                  "dispatch returns before the write is done, in a non-daemon thread",
                  f"returned after {returned_after:.2f}s")
            thread.join(timeout=60)
            check(not thread.is_alive() and row(engine, request_id)["finish_reason"] == "COMPLETED"
                  and len(ns.patches()) == 1, "and the thread then writes and finishes it")
        finally:
            restore()
            engine.dispose()


# ---------------------------------------------------------------------------
# The sweeper
# ---------------------------------------------------------------------------


def test_the_sweeper_hands_on_what_was_lost_and_fails_what_is_capped() -> None:
    section("the sweeper: lost dispatches and expired claims go again; the cap is FAILED")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, first_po, _changes, _ns = po_world(sqlite_file=Path(td) / "sweep-test.db")
        try:
            with engine.begin() as conn:
                ship = mk_shipment(conn, origin="PAULA_DIRECTED")
                pos = [first_po] + [mk_po(conn, ship, f"PO#{n}", str(n))
                                    for n in range(2001, 2007)]
            ids = {name: open_request(engine, po) for name, po in zip(
                ("lost", "waiting", "expired", "live", "capped", "finished", "capped_live"), pos)}
            age(engine, ids["lost"], started=-(wr.DISPATCH_THRESHOLD_SECONDS + 60))
            for name in ("expired", "live", "capped", "finished", "capped_live"):
                write_worker.claim(engine, ids[name])
            age(engine, ids["expired"], claimed=-120, expires=-60)
            age(engine, ids["capped"], claimed=-120, expires=-60, claim_count=wr.MAX_CLAIMS)
            age(engine, ids["capped_live"], claim_count=wr.MAX_CLAIMS)
            age(engine, ids["finished"], claimed=-120, expires=-60,
                finished_at=wr.utc_now(), finish_reason="COMPLETED")

            sent, errors = [], capture_errors()
            try:
                report = write_worker.sweep_once(engine, send=sent.append)
            finally:
                release_capture(errors)
            check(sorted(sent) == sorted([ids["lost"], ids["expired"]]),
                  "it hands on the lost dispatch and the expired claim -- and nothing waiting, "
                  "live, finished or capped", f"{len(sent)} sent")
            capped = row(engine, ids["capped"])
            check(report.failed == [ids["capped"]] and capped["finish_reason"] == "FAILED"
                  and capped["finished_at"] is not None,
                  "the request expired at three claims is finished FAILED")
            check(row(engine, ids["capped_live"])["finished_at"] is None,
                  "a request at the cap whose last claim is still LIVE is left alone: its "
                  "worker may still be writing")
            check(any("attempted 3 times and stopped" in rec.getMessage()
                      and "nothing more will happen automatically" in rec.getMessage()
                      for rec in errors.records),
                  "and the FAILED is logged at ERROR, in plain words")
            again = write_worker.sweep_once(engine, send=[].append)
            check(again.failed == [], "a second sweep does not fail it twice")
        finally:
            engine.dispose()


def test_the_sweeper_runs_on_its_own() -> None:
    section("start_sweeper: the loop sweeps without being asked, until stopped")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        engine, po, _changes, _ns = po_world(sqlite_file=Path(td) / "loop-test.db")
        try:
            request_id = open_request(engine, po)
            age(engine, request_id, started=-(wr.DISPATCH_THRESHOLD_SECONDS + 60))
            sent, got = [], threading.Event()

            def send(rid):
                sent.append(rid)
                got.set()
            stop = write_worker.start_sweeper(engine, send=send, every=0.2)
            try:
                check(got.wait(timeout=10) and sent[0] == request_id,
                      "within moments it hands the lost dispatch on")
            finally:
                stop.set()
        finally:
            engine.dispose()
