"""enforce one forecast per submeter period

Revision ID: f6a4c2b9d1e8
Revises: b8d4e6f1a2c3, e3d719fc041a
Create Date: 2027-01-02 16:31:10.596000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f6a4c2b9d1e8"
down_revision: Union[str, Sequence[str], None] = ("b8d4e6f1a2c3", "e3d719fc041a")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    forecasts = sa.table(
        "forecasts",
        sa.column("forecast_id", sa.Uuid()),
        sa.column("submeter_id", sa.Uuid()),
        sa.column("period_start", sa.Date()),
        sa.column("period_end", sa.Date()),
        sa.column("generated_at", sa.DateTime(timezone=True)),
    )
    ranked_forecasts = sa.select(
        forecasts.c.forecast_id,
        sa.func.row_number()
        .over(
            partition_by=[
                forecasts.c.submeter_id,
                forecasts.c.period_start,
                forecasts.c.period_end,
            ],
            order_by=[forecasts.c.generated_at.desc(), forecasts.c.forecast_id.desc()],
        )
        .label("duplicate_rank"),
    ).subquery()
    bind = op.get_bind()
    duplicate_ids = bind.execute(
        sa.select(ranked_forecasts.c.forecast_id).where(
            ranked_forecasts.c.duplicate_rank > 1
        )
    ).scalars().all()
    for offset in range(0, len(duplicate_ids), 500):
        bind.execute(
            forecasts.delete().where(
                forecasts.c.forecast_id.in_(duplicate_ids[offset : offset + 500])
            )
        )

    with op.batch_alter_table("forecasts") as batch_op:
        batch_op.create_unique_constraint(
            "uq_forecasts_submeter_period",
            ["submeter_id", "period_start", "period_end"],
        )
        batch_op.add_column(sa.Column("visibility_from", sa.DateTime(timezone=True)))
        batch_op.add_column(
            sa.Column("projected_total_lower_kwh", sa.Numeric(12, 3), nullable=True)
        )
        batch_op.add_column(
            sa.Column("projected_total_upper_kwh", sa.Numeric(12, 3), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "daily_average_baseline_remaining_kwh",
                sa.Numeric(12, 3),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "daily_average_baseline_total_kwh",
                sa.Numeric(12, 3),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "weather_fallback_days",
                sa.Integer(),
                server_default=sa.text("0"),
                nullable=False,
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("forecasts") as batch_op:
        batch_op.drop_constraint("uq_forecasts_submeter_period", type_="unique")
        batch_op.drop_column("visibility_from")
        batch_op.drop_column("projected_total_lower_kwh")
        batch_op.drop_column("projected_total_upper_kwh")
        batch_op.drop_column("daily_average_baseline_remaining_kwh")
        batch_op.drop_column("daily_average_baseline_total_kwh")
        batch_op.drop_column("weather_fallback_days")
