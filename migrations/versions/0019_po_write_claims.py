"""po_writes: the durable "write started" marker and a per-PO write claim with an expiry

Adds the table `po_writes`, one row per request to write a PO's approved lines to
NetSuite (an Approve, or a "send again"), and the filtered unique index
`ux_po_writes_one_open_per_po` (one open request per PO).

**Why.** Deployment Plan section 6.2, the long-Approve decision (Kiko, 2026-11-30):
Approve returns at once with a result page, the write runs apart from the request,
and the page polls. That needs two things the schema did not have:

- **a durable marker** that a write was started, written in the same transaction
  as the verdicts. Without it a queued or mid-flight write has no `write_attempts`
  row and reads exactly like one that never started, so "send again" would be
  offered for a write that is running;
- **a per-PO claim**, so two writes for one PO never run at once (a queue
  redelivery, a second click). It EXPIRES, so a worker that dies mid-write does
  not leave the PO locked for good: once `claim_expires_at` has passed, the next
  attempt may take the claim over.

**No view dance.** A new table; no view reads it, and no existing table is altered.

**Filtered index, spelled for both engines.** As in 0017: SQLAlchemy silently drops
a dialect keyword it does not recognise, and a filtered index without its filter
becomes a FULL unique index -- here, one request per PO EVER.

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-30 12:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '0019'
down_revision = '0018'
branch_labels = None
depends_on = None

TABLE = 'po_writes'
INDEX = 'ux_po_writes_one_open_per_po'

#: Frozen literals, per the freeze rule -- never imported from schema.py.
OPEN_PREDICATE = "finished_at IS NULL"
CLAIM_CHECK = (
    "(claim_count = 0 AND claim_token IS NULL AND claimed_at IS NULL "
    "AND claim_expires_at IS NULL) OR "
    "(claim_count > 0 AND claim_token IS NOT NULL AND claimed_at IS NOT NULL "
    "AND claim_expires_at IS NOT NULL AND claim_expires_at > claimed_at)"
)
FINISH_CHECK = (
    "(finished_at IS NULL AND finish_reason IS NULL) OR "
    "(finished_at IS NOT NULL AND finish_reason IS NOT NULL "
    "AND finish_reason IN ('COMPLETED','GIVEN_UP'))"
)


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column('id', sa.Unicode(length=36), nullable=False),
        sa.Column('shipment_po_id', sa.Unicode(length=36), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('started_by', sa.Unicode(length=320), nullable=False),
        sa.Column('claim_token', sa.Unicode(length=36), nullable=True),
        sa.Column('claimed_at', sa.DateTime(), nullable=True),
        sa.Column('claim_expires_at', sa.DateTime(), nullable=True),
        sa.Column('claim_count', sa.Integer(), nullable=False),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.Column('finish_reason', sa.Unicode(length=16), nullable=True),
        sa.CheckConstraint(CLAIM_CHECK, name=op.f('ck_po_writes_claim')),
        sa.CheckConstraint(FINISH_CHECK, name=op.f('ck_po_writes_finish')),
        sa.ForeignKeyConstraint(['shipment_po_id'], ['shipment_pos.id'],
                                name=op.f('fk_po_writes_shipment_po_id')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_po_writes')),
    )
    op.create_index(INDEX, TABLE, ['shipment_po_id'], unique=True,
                    sqlite_where=sa.text(OPEN_PREDICATE),
                    mssql_where=sa.text(OPEN_PREDICATE))


def downgrade() -> None:
    # Dropping the table forgets that a write is in flight. A downgraded database
    # would then read a running write as "approved, but not sent yet" and offer
    # "send again" for it -- two writes for one PO, the case this table exists to
    # prevent. So the downgrade refuses while any request is still open, as 0018
    # refuses rows its predecessor cannot represent. Finished rows are dropped:
    # each line's outcome stays in write_attempts.
    bind = op.get_bind()
    open_requests = bind.execute(sa.text(
        "SELECT COUNT(*) FROM po_writes WHERE finished_at IS NULL"
    )).scalar()
    if open_requests:
        raise RuntimeError(
            f"refusing to downgrade 0019: {open_requests} write request(s) are still open, "
            "and the 0018 schema has no way to say a write is in flight. Let them finish, "
            "or finish them deliberately, first."
        )
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_table(TABLE)
