"""initial schema: market data, calendars, audit, users

Revision ID: 0001
Revises: 
Create Date: 2026-12-02 09:35:49.167169
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0001'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    op.create_table('economic_events',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('source', sa.String(length=32), nullable=False),
    sa.Column('external_id', sa.String(length=128), nullable=False),
    sa.Column('event_name', sa.String(length=200), nullable=False),
    sa.Column('country', sa.String(length=8), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=True),
    sa.Column('impact', sa.Enum('LOW', 'MEDIUM', 'HIGH', name='impact_level', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('actual', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('forecast', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('previous', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('unit', sa.String(length=32), nullable=True),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('retrieved_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_economic_events')),
    sa.UniqueConstraint('source', 'external_id', name=op.f('uq_economic_events_source_external_id'))
    )
    op.create_table('jobs',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('job_type', sa.String(length=64), nullable=False),
    sa.Column('status', sa.Enum('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', name='job_status', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('params', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('result', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('celery_task_id', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_jobs'))
    )
    op.create_index(op.f('ix_jobs_job_type'), 'jobs', ['job_type'], unique=False)
    op.create_index(op.f('ix_jobs_status'), 'jobs', ['status'], unique=False)
    op.create_table('symbols',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('asset_class', sa.Enum('STOCK', 'FX', name='asset_class', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=True),
    sa.Column('exchange', sa.String(length=32), nullable=True),
    sa.Column('currency', sa.String(length=3), nullable=True),
    sa.Column('base_currency', sa.String(length=3), nullable=True),
    sa.Column('quote_currency', sa.String(length=3), nullable=True),
    sa.Column('sector', sa.String(length=64), nullable=True),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_symbols')),
    sa.UniqueConstraint('ticker', name=op.f('uq_symbols_ticker'))
    )
    op.create_table('users',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('username', sa.String(length=64), nullable=False),
    sa.Column('password_hash', sa.String(length=128), nullable=False),
    sa.Column('is_admin', sa.Boolean(), nullable=False),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    sa.UniqueConstraint('username', name=op.f('uq_users_username'))
    )
    op.create_table('agent_runs',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('agent_name', sa.String(length=64), nullable=False),
    sa.Column('agent_version', sa.String(length=32), nullable=False),
    sa.Column('schema_version', sa.String(length=16), nullable=False),
    sa.Column('symbol', sa.String(length=20), nullable=True),
    sa.Column('timeframe', sa.Enum('1h', '4h', '1d', name='timeframe', native_enum=False, create_constraint=True, length=16), nullable=True),
    sa.Column('as_of', sa.DateTime(timezone=True), nullable=False),
    sa.Column('status', sa.Enum('SUCCESS', 'PARTIAL', 'FAILED', name='agent_run_status', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('input_payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('input_hash', sa.String(length=64), nullable=False),
    sa.Column('output_payload', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('output_hash', sa.String(length=64), nullable=True),
    sa.Column('warnings', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('git_commit', sa.String(length=64), nullable=False),
    sa.Column('job_id', sa.UUID(), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], name=op.f('fk_agent_runs_job_id_jobs'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_runs'))
    )
    op.create_index(op.f('ix_agent_runs_agent_name'), 'agent_runs', ['agent_name'], unique=False)
    op.create_index(op.f('ix_agent_runs_job_id'), 'agent_runs', ['job_id'], unique=False)
    op.create_index(op.f('ix_agent_runs_symbol'), 'agent_runs', ['symbol'], unique=False)
    op.create_table('corporate_actions',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('symbol_id', sa.Integer(), nullable=False),
    sa.Column('ex_date', sa.DateTime(timezone=True), nullable=False),
    sa.Column('action_type', sa.Enum('SPLIT', 'DIVIDEND', name='corporate_action_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('value', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('source', sa.String(length=32), nullable=False),
    sa.Column('retrieved_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['symbol_id'], ['symbols.id'], name=op.f('fk_corporate_actions_symbol_id_symbols'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_corporate_actions')),
    sa.UniqueConstraint('symbol_id', 'ex_date', 'action_type', name=op.f('uq_corporate_actions_symbol_id_ex_date_action_type'))
    )
    op.create_table('data_gaps',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('symbol_id', sa.Integer(), nullable=False),
    sa.Column('timeframe', sa.Enum('1h', '4h', '1d', name='timeframe', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('gap_start', sa.DateTime(timezone=True), nullable=False),
    sa.Column('gap_end', sa.DateTime(timezone=True), nullable=False),
    sa.Column('missing_bars', sa.Integer(), nullable=False),
    sa.Column('source', sa.String(length=32), nullable=False),
    sa.Column('detected_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['symbol_id'], ['symbols.id'], name=op.f('fk_data_gaps_symbol_id_symbols'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_data_gaps')),
    sa.UniqueConstraint('symbol_id', 'timeframe', 'gap_start', name=op.f('uq_data_gaps_symbol_id_timeframe_gap_start'))
    )
    op.create_table('earnings_events',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('source', sa.String(length=32), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('symbol_id', sa.Integer(), nullable=True),
    sa.Column('report_date', sa.Date(), nullable=False),
    sa.Column('hour', sa.Enum('BMO', 'AMC', 'DMH', 'UNKNOWN', name='earnings_hour', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('fiscal_year', sa.Integer(), nullable=True),
    sa.Column('fiscal_quarter', sa.Integer(), nullable=True),
    sa.Column('eps_estimate', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('eps_actual', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('revenue_estimate', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('revenue_actual', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('retrieved_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['symbol_id'], ['symbols.id'], name=op.f('fk_earnings_events_symbol_id_symbols'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_earnings_events')),
    sa.UniqueConstraint('source', 'ticker', 'report_date', name=op.f('uq_earnings_events_source_ticker_report_date'))
    )
    op.create_table('ohlcv',
    sa.Column('symbol_id', sa.Integer(), nullable=False),
    sa.Column('timeframe', sa.Enum('1h', '4h', '1d', name='timeframe', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
    sa.Column('open', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('high', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('low', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('close', sa.Numeric(precision=24, scale=10), nullable=False),
    sa.Column('adj_open', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('adj_high', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('adj_low', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('adj_close', sa.Numeric(precision=24, scale=10), nullable=True),
    sa.Column('volume', sa.BigInteger(), nullable=True),
    sa.Column('volume_type', sa.Enum('REAL', 'TICK', name='volume_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source', sa.String(length=32), nullable=False),
    sa.Column('ingested_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['symbol_id'], ['symbols.id'], name=op.f('fk_ohlcv_symbol_id_symbols'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('symbol_id', 'timeframe', 'ts', name=op.f('pk_ohlcv'))
    )
    # The primary key (symbol_id, timeframe, ts) is the (symbol, timeframe, ts) index.
    op.execute(
        "SELECT create_hypertable('ohlcv', by_range('ts', INTERVAL '30 days'), "
        "create_default_indexes => FALSE)"
    )
    op.create_index(op.f('ix_economic_events_scheduled_at'), 'economic_events', ['scheduled_at'], unique=False)
    op.create_index(op.f('ix_earnings_events_scheduled_at'), 'earnings_events', ['scheduled_at'], unique=False)
    op.create_index('ix_agent_runs_agent_symbol_as_of', 'agent_runs', ['agent_name', 'symbol', 'as_of'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_agent_runs_agent_symbol_as_of', table_name='agent_runs')
    op.drop_index(op.f('ix_earnings_events_scheduled_at'), table_name='earnings_events')
    op.drop_index(op.f('ix_economic_events_scheduled_at'), table_name='economic_events')
    op.drop_table('ohlcv')
    op.drop_table('earnings_events')
    op.drop_table('data_gaps')
    op.drop_table('corporate_actions')
    op.drop_index(op.f('ix_agent_runs_symbol'), table_name='agent_runs')
    op.drop_index(op.f('ix_agent_runs_job_id'), table_name='agent_runs')
    op.drop_index(op.f('ix_agent_runs_agent_name'), table_name='agent_runs')
    op.drop_table('agent_runs')
    op.drop_table('users')
    op.drop_table('symbols')
    op.drop_index(op.f('ix_jobs_status'), table_name='jobs')
    op.drop_index(op.f('ix_jobs_job_type'), table_name='jobs')
    op.drop_table('jobs')
    op.drop_table('economic_events')
