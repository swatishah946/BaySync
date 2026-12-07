"""1.2: real time only, disruption outcomes, bay holds, prep state, requested deadlines, AI drafts, check-in evidence

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None
JB = postgresql.JSONB(astext_type=sa.Text())


def upgrade():
    # the simulated clock is gone from the product; the table survives only for the automated test harness
    op.rename_table("demo_clock", "test_clock")
    op.execute("DELETE FROM test_clock")
    op.add_column("disruptions", sa.Column("outcome", JB, nullable=False, server_default="{}"))
    op.add_column("disruptions", sa.Column("owner", sa.String(30)))
    op.add_column("disruptions", sa.Column("next_action", sa.Text()))
    op.add_column("disruptions", sa.Column("resolved_version", sa.Integer()))
    op.add_column("disruptions", sa.Column("resolved_by_id", sa.Integer(), sa.ForeignKey("users.id")))
    op.add_column("disruptions", sa.Column("fingerprint", sa.String(200)))
    # 'escalated' used to be a closed state (resolved_at set) although the work still needed someone: it becomes an
    # OPEN intervention. Only the newest per condition is reopened, so the unique open-condition index holds.
    op.execute("""
        UPDATE disruptions d SET status = 'needs_intervention', resolved_at = NULL,
               owner = COALESCE(owner, 'manager'),
               next_action = COALESCE(next_action, 'Decide: reassign, defer or rebook the affected work')
        WHERE d.status = 'escalated'
          AND d.id = (SELECT max(x.id) FROM disruptions x WHERE x.dealership_id = d.dealership_id
                      AND x.condition_key = d.condition_key)
          AND NOT EXISTS (SELECT 1 FROM disruptions o WHERE o.dealership_id = d.dealership_id
                          AND o.condition_key = d.condition_key AND o.id <> d.id
                          AND o.status NOT IN ('resolved','superseded','no_impact','escalated'))""")
    op.execute("UPDATE disruptions SET status = 'superseded' WHERE status = 'escalated'")
    # historical inconsistency: suspected no-shows still open although the vehicle is recorded as arrived
    op.execute("""
        UPDATE disruptions d SET status = 'resolved', resolved_at = now(), updated_at = now(),
               resolution = 'Reconciled: vehicle was already recorded as arrived',
               outcome = '{"kind": "handled", "label": "Vehicle arrived"}'
        FROM repair_orders r
        WHERE d.family = 'no_show' AND d.status NOT IN ('resolved','superseded','no_impact')
          AND d.condition_key = 'noshow:' || r.id AND r.arrived_at IS NOT NULL""")
    op.add_column("jobs", sa.Column("prep_state", sa.String(20)))          # e.g. 'staged' (tools/parts at bay)
    op.add_column("jobs", sa.Column("prep_at", sa.DateTime(timezone=True)))
    op.add_column("repair_orders", sa.Column("bay_hold_id", sa.Integer(), sa.ForeignKey("bays.id")))
    op.add_column("repair_orders", sa.Column("bay_hold_reason", sa.Text()))
    op.add_column("repair_orders", sa.Column("requested_deadline", sa.DateTime(timezone=True)))
    op.add_column("repair_orders", sa.Column("requested_deadline_status", sa.String(30)))
    op.add_column("repair_orders", sa.Column("checkin_evidence", JB, nullable=False, server_default="{}"))
    op.add_column("findings", sa.Column("ai_draft", JB, nullable=False, server_default="{}"))
    op.add_column("findings", sa.Column("customer_explanation", sa.Text()))
    op.add_column("findings", sa.Column("client_key", sa.String(80)))
    op.add_column("findings", sa.Column("confidence", sa.String(20)))
    op.create_index("uq_finding_client_key", "findings", ["job_id", "client_key"], unique=True,
                    postgresql_where=sa.text("client_key IS NOT NULL"))


def downgrade():
    op.drop_index("uq_finding_client_key", "findings")
    for c in ("confidence", "client_key", "customer_explanation", "ai_draft"):
        op.drop_column("findings", c)
    for c in ("checkin_evidence", "requested_deadline_status", "requested_deadline", "bay_hold_reason", "bay_hold_id"):
        op.drop_column("repair_orders", c)
    op.drop_column("jobs", "prep_at")
    op.drop_column("jobs", "prep_state")
    for c in ("fingerprint", "resolved_by_id", "resolved_version", "next_action", "owner", "outcome"):
        op.drop_column("disruptions", c)
    op.rename_table("test_clock", "demo_clock")
