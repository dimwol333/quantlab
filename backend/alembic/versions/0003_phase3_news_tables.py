"""phase 3: news_articles and news_sentiment

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02 10:36:08.452864
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0003'
down_revision: str | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('news_articles',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('source', sa.String(length=64), nullable=False),
    sa.Column('external_id', sa.String(length=512), nullable=False),
    sa.Column('url', sa.String(length=2048), nullable=False),
    sa.Column('title', sa.String(length=1024), nullable=False),
    sa.Column('publisher', sa.String(length=128), nullable=False),
    sa.Column('category', sa.String(length=64), nullable=True),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('related_tickers', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('duplicate_of', sa.BigInteger(), nullable=True),
    sa.Column('duplicate_similarity', sa.Float(), nullable=True),
    sa.Column('retrieved_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['duplicate_of'], ['news_articles.id'], name=op.f('fk_news_articles_duplicate_of_news_articles'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_news_articles')),
    sa.UniqueConstraint('url', name='uq_news_articles_url')
    )
    op.create_index('ix_news_articles_content_hash', 'news_articles', ['content_hash'], unique=False)
    op.create_index('ix_news_articles_published_at', 'news_articles', ['published_at'], unique=False)
    op.create_table('news_sentiment',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('article_id', sa.BigInteger(), nullable=False),
    sa.Column('model_version', sa.String(length=64), nullable=False),
    sa.Column('sentiment_score', sa.Float(), nullable=False),
    sa.Column('label', sa.String(length=16), nullable=False),
    sa.Column('prob_positive', sa.Float(), nullable=False),
    sa.Column('prob_negative', sa.Float(), nullable=False),
    sa.Column('prob_neutral', sa.Float(), nullable=False),
    sa.Column('impact_level', sa.Enum('LOW', 'MEDIUM', 'HIGH', name='impact_level', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('affected_assets', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('currencies', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('confidence', sa.Float(), nullable=False),
    sa.Column('summary', sa.Text(), nullable=False),
    sa.Column('summary_method', sa.String(length=64), nullable=False),
    sa.Column('summary_source_ids', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('agent_run_id', sa.UUID(), nullable=True),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('computed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['agent_run_id'], ['agent_runs.id'], name=op.f('fk_news_sentiment_agent_run_id_agent_runs'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['article_id'], ['news_articles.id'], name=op.f('fk_news_sentiment_article_id_news_articles'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_news_sentiment')),
    sa.UniqueConstraint('article_id', 'model_version', name='uq_news_sentiment_article_model')
    )
    op.create_index('ix_news_sentiment_affected_assets', 'news_sentiment', ['affected_assets'], unique=False, postgresql_using='gin')


def downgrade() -> None:
    op.drop_index('ix_news_sentiment_affected_assets', table_name='news_sentiment', postgresql_using='gin')
    op.drop_table('news_sentiment')
    op.drop_index('ix_news_articles_published_at', table_name='news_articles')
    op.drop_index('ix_news_articles_content_hash', table_name='news_articles')
    op.drop_table('news_articles')
