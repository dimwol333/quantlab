"""5m and 15m timeframes: widen the timeframe CHECK constraints

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "agent_runs",
    "data_gaps",
    "ohlcv",
    "indicators",
    "backtests",
    "forecasts",
    "recommendations",
    "signals",
)


def _set(values: tuple[str, ...]) -> None:
    allowed = ", ".join(f"'{v}'" for v in values)
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT ck_{table}_timeframe")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_timeframe "
            f"CHECK (timeframe IN ({allowed}))"
        )


def upgrade() -> None:
    _set(("5m", "15m", "1h", "4h", "1d"))


def downgrade() -> None:
    # Fails if 5m/15m rows exist: delete them first.
    _set(("1h", "4h", "1d"))
