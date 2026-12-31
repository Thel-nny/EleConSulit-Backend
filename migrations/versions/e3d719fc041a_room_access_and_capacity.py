"""Room access revocation and subscription capacity."""
from alembic import op
import sqlalchemy as sa

revision = "e3d719fc041a"
down_revision = "d623a837fd12"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tenant_assignments", sa.Column("revoked_at", sa.DateTime(timezone=True)))
    op.create_table(
        "capacity_subscriptions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("landlord_id", sa.Uuid(), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("property_id", sa.Uuid(), sa.ForeignKey("properties.property_id", ondelete="CASCADE")),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.Uuid(), sa.ForeignKey("users.user_id")),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_capacity_subscriptions_landlord_id", "capacity_subscriptions", ["landlord_id"])


def downgrade():
    op.drop_table("capacity_subscriptions")
    op.drop_column("tenant_assignments", "revoked_at")
