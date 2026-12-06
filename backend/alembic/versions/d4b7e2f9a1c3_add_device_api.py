"""add device api keys, devices, device uploads and recording source fields

Revision ID: d4b7e2f9a1c3
Revises: e7f8a9b1c2d3
Create Date: 2026-12-06 10:00:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd4b7e2f9a1c3'
down_revision = 'e7f8a9b1c2d3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'device_api_keys',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('description', sa.String(500), nullable=True),
        sa.Column('key_prefix', sa.String(50), nullable=False),
        sa.Column('key_hash', sa.String(64), nullable=False),
        sa.Column('is_enabled', sa.Boolean, server_default='1', nullable=False),
        sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    )
    op.create_index('ix_device_api_keys_key_hash', 'device_api_keys', ['key_hash'], unique=True)

    op.create_table(
        'devices',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('sn', sa.String(100), nullable=False),
        sa.Column('name', sa.String(200), server_default='', nullable=False),
        sa.Column('api_key_id', sa.Integer, sa.ForeignKey('device_api_keys.id', ondelete='SET NULL'), nullable=True),
        sa.Column('battery', sa.Integer, nullable=True),
        sa.Column('charging', sa.Boolean, server_default='0', nullable=False),
        sa.Column('free_bytes', sa.Integer, nullable=True),
        sa.Column('ssid', sa.String(200), nullable=True),
        sa.Column('bssid', sa.String(50), nullable=True),
        sa.Column('firmware', sa.String(100), nullable=True),
        sa.Column('client_version', sa.String(50), nullable=True),
        sa.Column('clock_status', sa.String(30), nullable=True),
        sa.Column('clock_skew_ms', sa.Integer, nullable=True),
        sa.Column('ip_address', sa.String(100), nullable=True),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    )
    op.create_index('ix_devices_sn', 'devices', ['sn'], unique=True)

    op.create_table(
        'device_uploads',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('upload_id', sa.String(64), nullable=False),
        sa.Column('device_sn', sa.String(100), nullable=False),
        sa.Column('client_key', sa.String(500), nullable=False),
        sa.Column('filename', sa.String(500), nullable=False),
        sa.Column('total_size', sa.Integer, server_default='0', nullable=False),
        sa.Column('received_bytes', sa.Integer, server_default='0', nullable=False),
        sa.Column('status', sa.String(20), server_default='uploading', nullable=False),
        sa.Column('temp_path', sa.String(500), nullable=False),
        sa.Column('recording_id', sa.Integer, sa.ForeignKey('recordings.id', ondelete='SET NULL'), nullable=True),
        sa.Column('meta', sa.JSON, nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
    )
    op.create_index('ix_device_uploads_upload_id', 'device_uploads', ['upload_id'], unique=True)
    op.create_index('ix_device_uploads_device_sn', 'device_uploads', ['device_sn'])

    with op.batch_alter_table('recordings') as batch_op:
        batch_op.add_column(sa.Column('source', sa.String(20), server_default='web', nullable=False))
        batch_op.add_column(sa.Column('device_sn', sa.String(100), nullable=True))
        batch_op.add_column(sa.Column('title_generated', sa.Boolean, server_default='0', nullable=False))


def downgrade():
    with op.batch_alter_table('recordings') as batch_op:
        batch_op.drop_column('title_generated')
        batch_op.drop_column('device_sn')
        batch_op.drop_column('source')
    op.drop_index('ix_device_uploads_device_sn', table_name='device_uploads')
    op.drop_index('ix_device_uploads_upload_id', table_name='device_uploads')
    op.drop_table('device_uploads')
    op.drop_index('ix_devices_sn', table_name='devices')
    op.drop_table('devices')
    op.drop_index('ix_device_api_keys_key_hash', table_name='device_api_keys')
    op.drop_table('device_api_keys')
