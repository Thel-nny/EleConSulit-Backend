"""device heartbeats and alerts: camera telemetry and device problems

Revision ID: 23a967f82500
Revises: e3d719fc041a
Create Date: 2026-12-31 10:49:15.969500

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '23a967f82500'
down_revision: Union[str, Sequence[str], None] = 'e3d719fc041a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('device_alerts',
    sa.Column('alert_id', sa.Uuid(), nullable=False),
    sa.Column('device_id', sa.Uuid(), nullable=False),
    sa.Column('room_id', sa.Uuid(), nullable=True),
    sa.Column('property_id', sa.Uuid(), nullable=True),
    sa.Column('alert_type', sa.Enum('THERMAL', 'ALIGNMENT', 'TAMPER', 'MISSING_UPLOADS', 'OFFLINE', name='alert_type', native_enum=False, create_constraint=True, length=20), nullable=False),
    sa.Column('severity', sa.Enum('WARNING', 'CRITICAL', name='alert_severity', native_enum=False, create_constraint=True, length=20), nullable=False),
    sa.Column('message', sa.String(length=255), nullable=False),
    sa.Column('details', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('opened_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('resolved_by', sa.Uuid(), nullable=True),
    sa.ForeignKeyConstraint(['device_id'], ['devices.device_id'], name=op.f('fk_device_alerts_device_id_devices'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['property_id'], ['properties.property_id'], name=op.f('fk_device_alerts_property_id_properties'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['resolved_by'], ['users.user_id'], name=op.f('fk_device_alerts_resolved_by_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['room_id'], ['rooms.room_id'], name=op.f('fk_device_alerts_room_id_rooms'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('alert_id', name=op.f('pk_device_alerts'))
    )
    op.create_index('ix_device_alerts_opened', 'device_alerts', ['opened_at'], unique=False)
    op.create_index('uq_device_alerts_open', 'device_alerts', ['device_id', 'alert_type'], unique=True, postgresql_where=sa.text('resolved_at IS NULL'), sqlite_where=sa.text('resolved_at IS NULL'))
    op.create_table('device_heartbeats',
    sa.Column('heartbeat_id', sa.Uuid(), nullable=False),
    sa.Column('device_id', sa.Uuid(), nullable=False),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('reported_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('battery_pct', sa.SmallInteger(), nullable=True),
    sa.Column('board_temp_c', sa.Numeric(precision=4, scale=1), nullable=True),
    sa.Column('wifi_rssi', sa.SmallInteger(), nullable=True),
    sa.Column('firmware_version', sa.String(length=20), nullable=True),
    sa.ForeignKeyConstraint(['device_id'], ['devices.device_id'], name=op.f('fk_device_heartbeats_device_id_devices'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('heartbeat_id', name=op.f('pk_device_heartbeats'))
    )
    op.create_index('ix_device_heartbeats_device_received', 'device_heartbeats', ['device_id', 'received_at'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_device_heartbeats_device_received', table_name='device_heartbeats')
    op.drop_table('device_heartbeats')
    op.drop_index('uq_device_alerts_open', table_name='device_alerts', postgresql_where=sa.text('resolved_at IS NULL'), sqlite_where=sa.text('resolved_at IS NULL'))
    op.drop_index('ix_device_alerts_opened', table_name='device_alerts')
    op.drop_table('device_alerts')
