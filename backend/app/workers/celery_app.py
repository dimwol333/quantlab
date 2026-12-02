"""Celery application and Beat schedule (from config/market_data.yaml)."""

from __future__ import annotations

from typing import Any

from celery import Celery
from celery.schedules import crontab

from app.core.config import ScheduleConfig, get_settings, get_yaml_config
from app.core.logging import configure_logging


def parse_cron(expr: str) -> crontab:
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError(f"cron expression needs 5 fields: {expr!r}")
    minute, hour, dom, month, dow = parts
    return crontab(minute=minute, hour=hour, day_of_month=dom, month_of_year=month, day_of_week=dow)


def build_beat_schedule(schedule: ScheduleConfig, pipeline_cron: str) -> dict[str, dict[str, Any]]:
    def entry(cron: str, job_type: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "task": "quantlab.schedule_job",
            "schedule": parse_cron(cron),
            "args": (job_type, params),
        }

    return {
        "ohlcv-1h": entry(schedule.ohlcv_1h_cron, "ohlcv_update_all", {"timeframes": ["1h"]}),
        "ohlcv-4h": entry(schedule.ohlcv_4h_cron, "ohlcv_update_all", {"timeframes": ["4h"]}),
        "ohlcv-1d": entry(schedule.ohlcv_1d_cron, "ohlcv_update_all", {"timeframes": ["1d"]}),
        "calendars": entry(schedule.calendars_cron, "calendars_refresh", {}),
        "gap-scan": entry(schedule.gap_scan_cron, "gap_scan", {}),
        "fundamentals": entry(schedule.fundamentals_cron, "fundamentals_refresh", {}),
        "macro": entry(schedule.macro_cron, "macro_refresh", {}),
        "news": entry(schedule.news_cron, "news_ingest", {}),
        "pipelines": {"task": "quantlab.schedule_pipelines", "schedule": parse_cron(pipeline_cron)},
    }


def create_celery() -> Celery:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = Celery(
        "quantlab",
        broker=settings.redis_url,
        backend=settings.redis_url,
        include=["app.workers.tasks", "app.workers.pipeline"],
    )
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        # Redis re-delivers unacknowledged tasks after this many seconds. Market
        # scans run for hours, so keep it well above the longest job.
        broker_transport_options={"visibility_timeout": 12 * 3600},
        result_expires=86400,
        beat_schedule=build_beat_schedule(
            get_yaml_config().market_data.schedule, get_yaml_config().decision.pipeline_cron
        ),
    )
    return app


celery_app = create_celery()
