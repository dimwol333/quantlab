"""phase 5: forecasts, signals, recommendations

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02 11:16:06.574843
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0005'
down_revision: str | None = '0004'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('forecasts',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('symbol_id', sa.Integer(), nullable=False),
    sa.Column('timeframe', sa.Enum('1h', '4h', '1d', name='timeframe', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('as_of', sa.DateTime(timezone=True), nullable=False),
    sa.Column('horizon', sa.Integer(), nullable=False),
    sa.Column('bullish_probability', sa.Float(), nullable=False),
    sa.Column('bearish_probability', sa.Float(), nullable=False),
    sa.Column('neutral_probability', sa.Float(), nullable=False),
    sa.Column('range_p10', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('range_p50', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('range_p90', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('confidence', sa.Float(), nullable=False),
    sa.Column('calibrated', sa.Boolean(), nullable=False),
    sa.Column('brier_score', sa.Float(), nullable=True),
    sa.Column('output', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('agent_run_id', sa.UUID(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['agent_run_id'], ['agent_runs.id'], name=op.f('fk_forecasts_agent_run_id_agent_runs')),
    sa.ForeignKeyConstraint(['symbol_id'], ['symbols.id'], name=op.f('fk_forecasts_symbol_id_symbols'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_forecasts'))
    )
    op.create_index('ix_forecasts_symbol_tf_as_of', 'forecasts', ['symbol_id', 'timeframe', 'as_of'], unique=False)
    op.create_table('recommendations',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('symbol_id', sa.Integer(), nullable=False),
    sa.Column('timeframe', sa.Enum('1h', '4h', '1d', name='timeframe', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('as_of', sa.DateTime(timezone=True), nullable=False),
    sa.Column('action', sa.String(length=16), nullable=False),
    sa.Column('entry_price', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('entry_type', sa.String(length=8), nullable=True),
    sa.Column('stop_loss', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('take_profit', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('position_size', sa.BigInteger(), nullable=True),
    sa.Column('confidence_score', sa.Float(), nullable=False),
    sa.Column('score', sa.Float(), nullable=False),
    sa.Column('score_breakdown', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('gates', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('reasoning', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('agent_output_ids', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('disclaimer', sa.Text(), nullable=False),
    sa.Column('output', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('agent_run_id', sa.UUID(), nullable=False),
    sa.Column('job_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['agent_run_id'], ['agent_runs.id'], name=op.f('fk_recommendations_agent_run_id_agent_runs')),
    sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], name=op.f('fk_recommendations_job_id_jobs'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['symbol_id'], ['symbols.id'], name=op.f('fk_recommendations_symbol_id_symbols'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_recommendations'))
    )
    op.create_index(op.f('ix_recommendations_action'), 'recommendations', ['action'], unique=False)
    op.create_index('ix_recommendations_symbol_as_of', 'recommendations', ['symbol_id', 'as_of'], unique=False)
    op.create_table('signals',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('symbol_id', sa.Integer(), nullable=False),
    sa.Column('timeframe', sa.Enum('1h', '4h', '1d', name='timeframe', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('backtest_id', sa.UUID(), nullable=False),
    sa.Column('as_of', sa.DateTime(timezone=True), nullable=False),
    sa.Column('direction', sa.String(length=8), nullable=False),
    sa.Column('state', sa.String(length=8), nullable=False),
    sa.Column('age_bars', sa.Integer(), nullable=True),
    sa.Column('signal_bar_ts', sa.DateTime(timezone=True), nullable=True),
    sa.Column('stop_distance', sa.Float(), nullable=True),
    sa.Column('agent_run_id', sa.UUID(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['agent_run_id'], ['agent_runs.id'], name=op.f('fk_signals_agent_run_id_agent_runs')),
    sa.ForeignKeyConstraint(['backtest_id'], ['backtests.id'], name=op.f('fk_signals_backtest_id_backtests'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['symbol_id'], ['symbols.id'], name=op.f('fk_signals_symbol_id_symbols'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_signals'))
    )
    op.create_index('ix_signals_symbol_tf_as_of', 'signals', ['symbol_id', 'timeframe', 'as_of'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_signals_symbol_tf_as_of', table_name='signals')
    op.drop_table('signals')
    op.drop_index('ix_recommendations_symbol_as_of', table_name='recommendations')
    op.drop_index(op.f('ix_recommendations_action'), table_name='recommendations')
    op.drop_table('recommendations')
    op.drop_index('ix_forecasts_symbol_tf_as_of', table_name='forecasts')
    op.drop_table('forecasts')
