"""
Step 3 of the Approve rework: the write runs apart from the request that asked
for it (Deployment Plan section 6.2; Kiko, 2026-12-07).

- **`dispatch`** starts `run_request` in a THREAD and returns at once. A thread,
  never FastAPI's `BackgroundTasks`: under `AsgiFunctionApp` that holds the HTTP
  response until the work is done (CHECK item 12, measured twice per mode).
- **`run_request`** takes the claim with the conditional UPDATE, runs
  `write_po_batch` under it, renews the claim while the write runs, and finishes
  the request -- each statement fenced on its token.
- **`sweep_once`** re-dispatches what a dead worker or a lost dispatch left open --
  an expired claim, or a request never claimed -- while under the three-claim cap,
  and finishes FAILED what has reached it.

**What recovers a write a scale-in kills** is not this code finishing: it is the
claim expiring and the sweeper handing the request to a new worker, whose re-read
refuses or settles (ALREADY_PRESENT) whatever the dead one landed. At most three
claims; then FAILED, shown to the reviewer, never retried automatically.

Every "now" is the database's clock, inside the statement (`write_requests`).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from sqlalchemy import select

import schema as sc
import write_requests as wr
from schema import po_writes
from write_path import write_po_batch

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# One request
# ---------------------------------------------------------------------------


def claim(engine, request_id: str) -> Optional[str]:
    """Take the request's claim. Its token, or None if another worker holds it, it
    is finished, or it is at the cap."""
    token = sc.new_id()
    with engine.begin() as conn:
        taken = conn.execute(wr.claim(request_id, token)).rowcount
    return token if taken == 1 else None


def run_request(engine, request_id: str, *, client=None,
                renew_every: float = wr.RENEW_EVERY_SECONDS) -> str:
    """
    Claim, write, finish. Returns what happened, for logs and tests:
    "not claimed", "claim failed", "completed", "finish refused" (the claim was
    taken over while this worker wrote), "finish failed", or "raised".

    Never raises: it runs in a thread nobody joins, where an exception would vanish.
    Every database step is caught and logged (code review, 2026-12-07):
    - the claim failing leaves the request unclaimed, for the sweeper;
    - the write raising is logged at ERROR with its traceback, and the claim is let
      go at once, so the sweeper hands the request on and, at the cap, the
      reviewer sees it FAILED;
    - the finish failing is retried, because by then the write HAS run: left
      unfinished, its claim would lapse, and enough of those would walk a landed
      write to FAILED. If every retry fails it is logged CRITICAL, and the next
      worker's re-read settles each line (CONFIRMED) -- never a second write.
    """
    try:
        token = claim(engine, request_id)
    except Exception:  # noqa: BLE001 -- the request stays unclaimed; the sweeper hands it on
        logger.exception("write request %s: the claim could not be taken; the sweeper will "
                         "hand the request on", request_id)
        return "claim failed"
    if token is None:
        logger.info("write request %s: not claimed (held, finished, or at the cap)",
                    request_id)
        return "not claimed"

    stop = threading.Event()
    renewer = threading.Thread(target=_keep_claim, args=(engine, request_id, token, stop,
                                                        renew_every),
                               name=f"po-write-renew-{request_id[:8]}", daemon=True)
    renewer.start()
    try:
        with engine.connect() as conn:
            shipment_po_id = conn.execute(select(po_writes.c.shipment_po_id)
                                          .where(po_writes.c.id == request_id)).scalar_one()
        write_po_batch(engine, shipment_po_id, client=client, po_write_id=request_id)
    except Exception:  # noqa: BLE001 -- logged, and the claim let go; see the docstring
        logger.exception("write request %s RAISED; its claim is released for the sweeper",
                         request_id)
        stop.set()
        renewer.join()
        try:
            with engine.begin() as conn:
                conn.execute(wr.release_after_crash(request_id, token))
        except Exception:  # noqa: BLE001 -- the claim then lapses at its TTL instead
            logger.exception("write request %s: could not release the claim", request_id)
        return "raised"
    stop.set()
    renewer.join()
    finished = _finish(engine, request_id, token)
    if finished is None:
        logger.critical("write request %s: the write ran, but the request could not be "
                        "marked finished after %d tries; its claim will lapse and the next "
                        "worker's re-read will settle each line", request_id, FINISH_TRIES)
        return "finish failed"
    if finished != 1:
        # The claim was taken over while this worker wrote: its successor owns the
        # request now, and its own re-read decides what this write landed.
        logger.error("write request %s: finished its write, but its claim had been taken "
                     "over; the request is left to the worker that holds it", request_id)
        return "finish refused"
    return "completed"


#: How many times the finish is tried, with a growing pause, before giving up.
FINISH_TRIES = 3


def _finish(engine, request_id: str, token: str) -> Optional[int]:
    """The finish's rowcount, or None if every try raised."""
    for attempt in range(1, FINISH_TRIES + 1):
        try:
            with engine.begin() as conn:
                return conn.execute(wr.finish(request_id, token)).rowcount
        except Exception:  # noqa: BLE001 -- retried; CRITICAL if all fail
            logger.exception("write request %s: finishing failed (try %d of %d)",
                             request_id, attempt, FINISH_TRIES)
            if attempt < FINISH_TRIES:
                time.sleep(attempt)
    return None


def _keep_claim(engine, request_id: str, token: str, stop: threading.Event,
                every: float) -> None:
    """
    Renew the claim every `every` seconds until the write ends.

    **The residual gap, stated rather than hidden** (code review, 2026-12-07): a
    worker whose claim is LOST cannot stop a PATCH already in flight. If renewals
    fail for a whole TTL, the claim expires, the sweeper hands the request to a new
    worker, and the two may write at once. So a lost claim -- a renewal that
    touches no row, or failures for half the TTL -- is logged CRITICAL. It takes
    ten consecutive failed renewals (the whole TTL) while the write itself keeps
    working. Also: a process PAUSED longer than the TTL (a sleeping laptop, a frozen
    VM) wakes with its claim lapsed; its next renewal finds that and says so. Both
    writers then send the same ABSOLUTE approved quantity, and a re-read after the
    other's write refuses or confirms the line.
    """
    failing_since = None
    warned = False
    while not stop.wait(every):
        try:
            with engine.begin() as conn:
                renewed = conn.execute(wr.renew(request_id, token)).rowcount
        except Exception:  # noqa: BLE001 -- try again at the next interval
            logger.exception("write request %s: renewing the claim failed", request_id)
            failing_since = failing_since or time.monotonic()
            if not warned and time.monotonic() - failing_since >= wr.CLAIM_TTL_SECONDS / 2:
                logger.critical("write request %s: its claim has not been renewed for half "
                                "its TTL; if it lapses, another worker may write beside this "
                                "one", request_id)
                warned = True
            continue
        failing_since = None
        if renewed != 1:
            logger.critical("write request %s: its claim was LOST while the write ran; "
                            "another worker may take the request over and write beside this "
                            "one", request_id)
            return


def dispatch(engine, request_id: str, *, client=None) -> threading.Thread:
    """
    Start the write in a thread and return at once. Not a daemon thread: a process
    shutting down waits for a write in flight rather than cutting it off. (A
    scale-in that kills the process anyway is what the claim's expiry recovers.)
    """
    thread = threading.Thread(target=run_request, args=(engine, request_id),
                              kwargs={"client": client},
                              name=f"po-write-{request_id[:8]}", daemon=False)
    thread.start()
    return thread


# ---------------------------------------------------------------------------
# The sweeper
# ---------------------------------------------------------------------------


@dataclass
class SweepReport:
    dispatched: list = field(default_factory=list)
    failed: list = field(default_factory=list)


def sweep_once(engine, *, send: Callable[[str], object]) -> SweepReport:
    """
    One pass. Requests expired at the cap are finished FAILED and logged at ERROR;
    a lost dispatch or an expired claim under the cap is handed to `send` again.
    Handing on twice is harmless: only one worker's claim UPDATE touches the row.
    """
    report = SweepReport()
    with engine.connect() as conn:
        capped = conn.execute(wr.capped()).all()
    for row in capped:
        with engine.begin() as conn:
            if conn.execute(wr.fail_at_cap(row.id)).rowcount == 1:
                report.failed.append(row.id)
                logger.error("write request %s (shipment_po %s) FAILED: attempted %d times "
                             "and stopped; nothing more will happen automatically",
                             row.id, row.shipment_po_id, row.claim_count)
    with engine.connect() as conn:
        ids = conn.execute(wr.sweepable()).scalars().all()
    for request_id in ids:
        try:
            send(request_id)
            report.dispatched.append(request_id)
        except Exception:  # noqa: BLE001 -- the next sweep tries again
            logger.exception("sweeper could not dispatch write request %s", request_id)
    return report


def start_sweeper(engine, *, send: Callable[[str], object],
                  every: float = wr.SWEEP_EVERY_SECONDS) -> threading.Event:
    """Sweep every `every` seconds in a daemon thread until the returned event is
    set. A failing sweep is logged and the next one runs."""
    stop = threading.Event()

    def loop():
        while not stop.wait(every):
            try:
                sweep_once(engine, send=send)
            except Exception:  # noqa: BLE001 -- logged; the next sweep runs
                logger.exception("the write-request sweep failed")

    threading.Thread(target=loop, name="po-write-sweeper", daemon=True).start()
    return stop
