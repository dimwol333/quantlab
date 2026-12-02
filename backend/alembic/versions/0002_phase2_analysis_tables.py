"""phase 2: indicators (hypertable), fundamentals and macro_series (point-in-time), symbols.cik

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-02 10:06:47.411626
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0002'
down_revision: str | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('macro_series',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('source', sa.String(length=32), nullable=False),
    sa.Column('series_id', sa.String(length=64), nullable=False),
    sa.Column('observation_date', sa.Date(), nullable=False),
    sa.Column('value', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('vintage_end', sa.DateTime(timezone=True), nullable=True),
    sa.Column('retrieved_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_macro_series')),
    sa.UniqueConstraint('source', 'series_id', 'observation_date', 'published_at', name='uq_macro_series_vintage')
    )
    op.create_index('ix_macro_series_series_published', 'macro_series', ['series_id', 'published_at'], unique=False)
    op.create_table('fundamentals',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('symbol_id', sa.Integer(), nullable=False),
    sa.Column('concept', sa.String(length=160), nullable=False),
    sa.Column('unit', sa.String(length=32), nullable=False),
    sa.Column('period_start', sa.Date(), nullable=True),
    sa.Column('period_end', sa.Date(), nullable=False),
    sa.Column('fiscal_year', sa.Integer(), nullable=True),
    sa.Column('fiscal_period', sa.String(length=8), nullable=True),
    sa.Column('form', sa.String(length=16), nullable=False),
    sa.Column('value', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('accession', sa.String(length=32), nullable=False),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('source', sa.String(length=32), nullable=False),
    sa.Column('retrieved_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['symbol_id'], ['symbols.id'], name=op.f('fk_fundamentals_symbol_id_symbols'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_fundamentals')),
    sa.UniqueConstraint('symbol_id', 'concept', 'unit', 'period_start', 'period_end', 'accession', name='uq_fundamentals_fact', postgresql_nulls_not_distinct=True)
    )
    op.create_index('ix_fundamentals_symbol_concept_published', 'fundamentals', ['symbol_id', 'concept', 'published_at'], unique=False)
    op.create_table('indicators',
    sa.Column('symbol_id', sa.Integer(), nullable=False),
    sa.Column('timeframe', sa.Enum('1h', '4h', '1d', name='timeframe', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
    sa.Column('params_hash', sa.String(length=16), nullable=False),
    sa.Column('adjusted', sa.Boolean(), nullable=False),
    sa.Column('values', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('computed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['symbol_id'], ['symbols.id'], name=op.f('fk_indicators_symbol_id_symbols'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('symbol_id', 'timeframe', 'ts', 'params_hash', name=op.f('pk_indicators'))
    )
    op.execute(
        "SELECT create_hypertable('indicators', by_range('ts', INTERVAL '90 days'), "
        "create_default_indexes => FALSE)"
    )
    op.add_column('symbols', sa.Column('cik', sa.String(length=10), nullable=True))


def downgrade() -> None:
    op.drop_column('symbols', 'cik')
    op.drop_table('indicators')
    op.drop_index('ix_fundamentals_symbol_concept_published', table_name='fundamentals')
    op.drop_table('fundamentals')
    op.drop_index('ix_macro_series_series_published', table_name='macro_series')
    op.drop_table('macro_series')
