"""1.3: leave approval separate from availability; expiring slot offers for cross-day recovery

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None
JB = postgresql.JSONB(astext_type=sa.Text())
TS = sa.DateTime(timezone=True)


def upgrade():
    op.add_column("technician_availability", sa.Column("approval", sa.String(20), nullable=False,
                                                        server_default="not_required"))
    op.add_column("technician_availability", sa.Column("request_kind", sa.String(20)))
    op.add_column("technician_availability", sa.Column("decided_by", sa.Integer(), sa.ForeignKey("users.id")))
    op.add_column("technician_availability", sa.Column("decided_at", TS))
    op.add_column("technician_availability", sa.Column("decision_reason", sa.Text()))
    op.add_column("technician_availability", sa.Column("stopped_at", TS))
    op.add_column("technician_availability", sa.Column("progress", JB, nullable=False, server_default="{}"))
    op.add_column("technicians", sa.Column("operational_status", sa.String(20), nullable=False,
                                           server_default="available"))
    op.add_column("technicians", sa.Column("unavailable_since", TS))
    op.create_table(
        "slot_offers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dealership_id", sa.Integer(), sa.ForeignKey("dealerships.id"), index=True, nullable=False),
        sa.Column("ro_id", sa.Integer(), sa.ForeignKey("repair_orders.id"), index=True, nullable=False),
        sa.Column("disruption_id", sa.Integer(), sa.ForeignKey("disruptions.id")),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("plan", JB, nullable=False, server_default="[]"),
        sa.Column("start_min", sa.Integer(), nullable=False),
        sa.Column("finish_min", sa.Integer(), nullable=False),
        sa.Column("tech_id", sa.Integer(), sa.ForeignKey("technicians.id"), nullable=False),
        sa.Column("bay_id", sa.Integer(), sa.ForeignKey("bays.id"), nullable=False),
        sa.Column("status", sa.String(30), nullable=False, server_default="offered"),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("overnight", JB, nullable=False, server_default="{}"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("decided_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("decided_at", TS),
        sa.Column("channel", sa.String(20)),
        sa.Column("response_note", sa.Text()),
        sa.Column("committed_version", sa.Integer()),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
    )
    # one live offer per visit at a time
    op.create_index("uq_live_offer_per_ro", "slot_offers", ["ro_id"], unique=True,
                    postgresql_where=sa.text("status IN ('offered','held')"))


def downgrade():
    op.drop_index("uq_live_offer_per_ro", "slot_offers")
    op.drop_table("slot_offers")
    op.drop_column("technicians", "unavailable_since")
    op.drop_column("technicians", "operational_status")
    for c in ("progress", "stopped_at", "decision_reason", "decided_at", "decided_by", "request_kind", "approval"):
        op.drop_column("technician_availability", c)
