"""add device files inventory

Revision ID: f1a2b3c4d5e6
Revises: d4b7e2f9a1c3
Create Date: 2026-12-06 20:00:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f1a2b3c4d5e6'
down_revision = 'd4b7e2f9a1c3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'device_files',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('device_sn', sa.String(100), nullable=False),
        sa.Column('client_key', sa.String(500), nullable=False),
        sa.Column('filename', sa.String(500), nullable=False),
        sa.Column('title', sa.String(500), nullable=True),
        sa.Column('type', sa.String(100), nullable=True),
        sa.Column('size', sa.Integer, server_default='0', nullable=False),
        sa.Column('duration_sec', sa.Float, nullable=True),
        sa.Column('created', sa.DateTime(timezone=True), nullable=True),
        sa.Column('device_uploaded', sa.Boolean, server_default='0', nullable=False),
        sa.Column('present', sa.Boolean, server_default='1', nullable=False),
        sa.Column('delete_requested_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('delete_error', sa.Text, nullable=True),
        sa.Column('last_reported_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.UniqueConstraint('device_sn', 'client_key', name='uq_device_files_sn_client_key'),
    )
    op.create_index('ix_device_files_device_sn', 'device_files', ['device_sn'])


def downgrade():
    op.drop_index('ix_device_files_device_sn', table_name='device_files')
    op.drop_table('device_files')
