"""po_writes: the durable "write started" marker and a per-PO write claim with an expiry

Adds the table `po_writes`, one row per request to write a PO's approved lines to
NetSuite (an Approve, or a "send again"), with:
- the filtered unique index `ux_po_writes_one_open_per_po` (one open request per PO);
- the plain index `ix_po_writes_shipment_po_id_started_at` (a PO's request history);
- `finished_by`, naming the person who gave a request up;
and adds `write_attempts.po_write_id`, the request an attempt was made under.

**Why.** Deployment Plan section 6.2, the long-Approve decision (Kiko, 2026-11-30):
Approve returns at once with a result page, the write runs apart from the request,
and the page polls. That needs things the schema did not have:

- **a durable marker** that a write was started, written in the same transaction
  as the verdicts. Without it a queued or mid-flight write has no `write_attempts`
  row and reads exactly like one that never started, so "send again" would be
  offered for a write that is running;
- **a per-PO claim**, so two writes for one PO never run at once (a queue
  redelivery, a second click). It EXPIRES, so a worker that dies mid-write does
  not leave the PO locked for good: once `claim_expires_at` has passed, the next
  attempt may take the claim over, up to three claims in all (the `schema.py` comment);
- **the link from an attempt to its request**, so that after a "send again" the
  result page can show one request's attempts, not every attempt on the PO
  (added 2026-12-07, code review of this migration, before it merged).

**No view dance.** `po_writes` is new, and no view reads `write_attempts`, so
`batch_alter_table` rebuilding it on SQLite invalidates nothing -- the same shape as
0018 on `messages`.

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
OPEN_INDEX = 'ux_po_writes_one_open_per_po'
HISTORY_INDEX = 'ix_po_writes_shipment_po_id_started_at'
ATTEMPTS = 'write_attempts'
ATTEMPT_FK = 'fk_write_attempts_po_write_id'

#: Frozen literals, per the freeze rule -- never imported from schema.py.
OPEN_PREDICATE = "finished_at IS NULL"
CLAIM_CHECK = (
    "(claim_count = 0 AND claim_token IS NULL AND claimed_at IS NULL "
    "AND claim_expires_at IS NULL) OR "
    "(claim_count > 0 AND claim_token IS NOT NULL AND claimed_at IS NOT NULL "
    "AND claim_expires_at IS NOT NULL AND claim_expires_at > claimed_at)"
)
FINISH_CHECK = (
    "(finished_at IS NULL AND finish_reason IS NULL AND finished_by IS NULL) OR "
    "(finished_at IS NOT NULL AND finish_reason IS NOT NULL AND ("
    "(finish_reason IN ('COMPLETED','FAILED') AND finished_by IS NULL) OR "
    "(finish_reason = 'GIVEN_UP' AND finished_by IS NOT NULL)))"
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
        sa.Column('finished_by', sa.Unicode(length=320), nullable=True),
        sa.CheckConstraint(CLAIM_CHECK, name=op.f('ck_po_writes_claim')),
        sa.CheckConstraint(FINISH_CHECK, name=op.f('ck_po_writes_finish')),
        sa.ForeignKeyConstraint(['shipment_po_id'], ['shipment_pos.id'],
                                name=op.f('fk_po_writes_shipment_po_id')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_po_writes')),
    )
    op.create_index(OPEN_INDEX, TABLE, ['shipment_po_id'], unique=True,
                    sqlite_where=sa.text(OPEN_PREDICATE),
                    mssql_where=sa.text(OPEN_PREDICATE))
    op.create_index(HISTORY_INDEX, TABLE, ['shipment_po_id', 'started_at'], unique=False)
    with op.batch_alter_table(ATTEMPTS, schema=None) as batch_op:
        batch_op.add_column(sa.Column('po_write_id', sa.Unicode(length=36), nullable=True))
        batch_op.create_foreign_key(batch_op.f(ATTEMPT_FK), TABLE, ['po_write_id'], ['id'])


def downgrade() -> None:
    # Dropping the table forgets that a write is in flight. A downgraded database
    # would then read a running write as "approved, but not sent yet" and offer
    # "send again" for it -- two writes for one PO, the case this table exists to
    # prevent. So the downgrade refuses while any request is still open, as 0018
    # refuses rows its predecessor cannot represent. Finished rows are dropped, and
    # with them each attempt's link to its request; the attempts themselves stay,
    # and each line's outcome with them.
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
    # The foreign key goes before the column, and both before the table it points at:
    # SQL Server refuses to drop a column a constraint still names, or a table a
    # foreign key still references.
    with op.batch_alter_table(ATTEMPTS, schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f(ATTEMPT_FK), type_='foreignkey')
        batch_op.drop_column('po_write_id')
    op.drop_index(HISTORY_INDEX, table_name=TABLE)
    op.drop_index(OPEN_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
