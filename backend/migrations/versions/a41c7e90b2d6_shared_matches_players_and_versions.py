"""Let two players share a match, remember Riot IDs, version the analysis

Revision ID: a41c7e90b2d6
Revises: 853f56d15357

No stored row is changed or removed. The match table's primary key grows from
(id) to (id, puuid), which cannot fail on existing data: ids were unique.
"""
from alembic import op
import sqlalchemy as sa


revision = 'a41c7e90b2d6'
down_revision = '853f56d15357'
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint('match_pkey', 'match', type_='primary')
    op.create_primary_key('match_pkey', 'match', ['id', 'puuid'])
    op.create_index('ix_match_puuid', 'match', ['puuid'])
    op.add_column(
        'match_timeline_summary',
        sa.Column('analysis_version', sa.Integer(), nullable=False, server_default='1'),
    )
    op.create_table(
        'player',
        sa.Column('riot_id', sa.String(), nullable=False),
        sa.Column('puuid', sa.String(), nullable=False),
        sa.PrimaryKeyConstraint('riot_id'),
    )


def downgrade():
    # Fails if two players share a stored match, which the old key cannot hold.
    op.drop_table('player')
    op.drop_column('match_timeline_summary', 'analysis_version')
    op.drop_index('ix_match_puuid', 'match')
    op.drop_constraint('match_pkey', 'match', type_='primary')
    op.create_primary_key('match_pkey', 'match', ['id'])
