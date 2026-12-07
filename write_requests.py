"""
The rules for a write request (`po_writes`, migration 0019), as SQL: the ONE
place the claim, its renewal, the finishes and the "now" they are judged by are
written. The worker, the sweeper and the review app all build their statements
here, so the three cannot drift apart.

**Every "now" is the database's own clock** (Kiko, 2026-12-07; the po_writes
comment in `schema.py`). `utc_now()` compiles to the server's UTC time function,
evaluated INSIDE the statement: `SYSUTCDATETIME()` on SQL Server, `datetime('now')`
on SQLite. No statement here takes a timestamp from the application. Workers on
different instances may disagree with each other; they all agree with the
database. `test_write_worker.test_no_statement_carries_an_application_timestamp`
compiles each statement for both engines and fails on a datetime parameter.

This module imports nothing that can write to NetSuite, so the review app may use
it (`test_review_app_never_imports_netsuite_client`).
"""

from __future__ import annotations

from sqlalchemy import and_, case, exc, literal_column, or_, select, update
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.types import DateTime

from schema import po_writes

#: How long a claim stands without renewal before another worker may take it over
#: (Kiko, 2026-12-07: 5 minutes, down from 30). It no longer has to outlast the
#: longest write (about 18 minutes in the theoretical worst case, Deployment Plan
#: section 6.1), because the claim is RENEWED while the write runs; it only has to
#: outlast a run of failed renewals. Shorter means a write a scale-in killed is
#: recovered in 5 minutes rather than 30.
CLAIM_TTL_SECONDS = 5 * 60

#: A running worker extends its claim this often. Ten intervals per TTL: a live
#: write's claim lapses only after ten consecutive renewal failures.
RENEW_EVERY_SECONDS = 30

#: Three claims in all, the first plus two takeovers (Kiko, 2026-12-07).
MAX_CLAIMS = 3

#: A request still unclaimed this long after it was opened lost its dispatch (the
#: thread never started, or the process died between the commit and the hand-over).
#: Younger than this, it is waiting to be picked up, which takes about a second.
DISPATCH_THRESHOLD_SECONDS = 2 * 60

#: The sweeper's interval.
SWEEP_EVERY_SECONDS = 60


class utc_now(FunctionElement):
    """The database server's current UTC time, plus `seconds` (which may be negative).

    A per-dialect SQL function, never a value computed here. An engine with no
    compiler below is REFUSED, not given a guess: a silently wrong clock is the
    failure this exists to prevent.
    """

    type = DateTime()
    name = "utc_now"
    #: The offset is not part of SQLAlchemy's cache key, so caching would let two
    #: offsets share one compiled statement. Off, deliberately: these statements
    #: are few and cheap.
    inherit_cache = False

    def __init__(self, seconds: int = 0):
        self.seconds = int(seconds)
        super().__init__()


@compiles(utc_now, "mssql")
def _utc_now_mssql(element, compiler, **kw):
    # SYSUTCDATETIME, never GETDATE / CURRENT_TIMESTAMP: those are the server's
    # LOCAL time. Azure SQL happens to run in UTC; the code does not rely on it.
    if element.seconds == 0:
        return "SYSUTCDATETIME()"
    return f"DATEADD(second, {element.seconds:d}, SYSUTCDATETIME())"


@compiles(utc_now, "sqlite")
def _utc_now_sqlite(element, compiler, **kw):
    # datetime('now') is UTC, whole seconds, space-separated: it sorts correctly
    # against SQLAlchemy's stored 'YYYY-MM-DD HH:MM:SS.ffffff'. Not strftime('%f'),
    # whose 3-digit fraction both mis-sorts and mis-parses (code review, 2026-12-07).
    if element.seconds == 0:
        return "datetime('now')"
    return f"datetime('now', '{element.seconds:+d} seconds')"


@compiles(utc_now)
def _utc_now_other(element, compiler, **kw):
    raise exc.CompileError(
        f"utc_now() has no compiler for the {compiler.dialect.name!r} dialect: add one "
        "that calls that server's own UTC clock, never an application timestamp")


# ---------------------------------------------------------------------------
# Predicates
# ---------------------------------------------------------------------------

c = po_writes.c

#: Open: not finished.
OPEN = c.finished_at.is_(None)

#: A worker holds it, and its claim has not expired by the database's clock.
CLAIM_LIVE = and_(c.claim_token.is_not(None), c.claim_expires_at > utc_now())

#: Nobody has picked it up yet, and it is young enough to be on its way.
WAITING = and_(c.claim_token.is_(None), c.started_at > utc_now(-DISPATCH_THRESHOLD_SECONDS))

#: Nobody picked it up, and it is too old to still be on its way: a lost dispatch.
LOST_DISPATCH = and_(c.claim_token.is_(None),
                     c.started_at <= utc_now(-DISPATCH_THRESHOLD_SECONDS))

#: A claim was taken and has expired: the worker died, or was killed by a scale-in.
EXPIRED = and_(c.claim_token.is_not(None), c.claim_expires_at <= utc_now())

#: Free for a worker to take: never claimed, or expired -- and under the cap.
CLAIMABLE = and_(OPEN, c.claim_count < MAX_CLAIMS,
                 or_(c.claim_token.is_(None), c.claim_expires_at <= utc_now()))

#: Expired at the cap: finished FAILED, never claimed again.
CAPPED = and_(OPEN, c.claim_count >= MAX_CLAIMS, EXPIRED)


def flags():
    """Columns telling a reader, by the database's clock, which of the states above
    an open request is in -- so the review app never compares times itself."""
    # SQL literals, not bound parameters: a parameter inside a SELECT-list CASE is
    # a needless question for SQL Server's driver (code review, 2026-12-07).
    def flag(cond, name):
        return case((cond, literal_column("1")), else_=literal_column("0")).label(name)
    return (flag(CLAIM_LIVE, "live"), flag(WAITING, "waiting"),
            flag(LOST_DISPATCH, "lost_dispatch"), flag(EXPIRED, "expired"),
            utc_now().label("db_now"))


# ---------------------------------------------------------------------------
# Statements -- each judged by its rowcount
# ---------------------------------------------------------------------------


def claim(request_id: str, token: str):
    """Take the claim: a first claim, or a takeover of an expired one. One row
    touched means this worker has it; none means someone else does, or the request
    is finished or at the cap."""
    return (update(po_writes).where(c.id == request_id, CLAIMABLE)
            .values(claim_token=token, claimed_at=utc_now(),
                    claim_expires_at=utc_now(CLAIM_TTL_SECONDS),
                    claim_count=c.claim_count + 1))


def renew(request_id: str, token: str):
    """Extend a held claim. `claimed_at` and `claim_count` stay as they are."""
    return (update(po_writes).where(c.id == request_id, c.claim_token == token, OPEN)
            .values(claim_expires_at=utc_now(CLAIM_TTL_SECONDS)))


def finish(request_id: str, token: str):
    """The worker ran to its end: COMPLETED, fenced on its own token, so a worker
    whose claim was taken over cannot stamp the request its successor is writing."""
    return (update(po_writes).where(c.id == request_id, c.claim_token == token, OPEN)
            .values(finished_at=utc_now(), finish_reason="COMPLETED"))


def release_after_crash(request_id: str, token: str):
    """The write RAISED (a bug, not a NetSuite answer). Let the claim lapse at once,
    so the sweeper takes the request over now rather than after the full TTL. One
    second ahead, because the CHECK needs the expiry after `claimed_at`."""
    return (update(po_writes).where(c.id == request_id, c.claim_token == token, OPEN)
            .values(claim_expires_at=utc_now(1)))


def fail_at_cap(request_id: str):
    """Expired at the cap: finished FAILED. Fenced on the cap and the expiry, not a
    token -- nobody live holds it."""
    return (update(po_writes).where(c.id == request_id, CAPPED)
            .values(finished_at=utc_now(), finish_reason="FAILED"))


def give_up(request_id: str, by: str):
    """A person leaves the lines as they are. Only a request nobody holds: never
    claimed, or expired."""
    return (update(po_writes)
            .where(c.id == request_id, OPEN,
                   or_(c.claim_token.is_(None), c.claim_expires_at <= utc_now()))
            .values(finished_at=utc_now(), finish_reason="GIVEN_UP", finished_by=by))


def open_request(request_id: str, shipment_po_id: str, by: str):
    """A new request, UNCLAIMED (Kiko, 2026-12-07): `claimed_at` NULL is "not picked
    up yet". `started_at` is the database's clock too."""
    return po_writes.insert().values(
        id=request_id, shipment_po_id=shipment_po_id, started_at=utc_now(),
        started_by=by, claim_count=0)


def sweepable():
    """Open requests the sweeper should hand to a worker again: a lost dispatch, or
    an expired claim under the cap."""
    return (select(c.id).where(OPEN, c.claim_count < MAX_CLAIMS,
                               or_(LOST_DISPATCH, EXPIRED)))


def capped():
    return select(c.id, c.shipment_po_id, c.claim_count).where(CAPPED)
