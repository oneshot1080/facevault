"""Bounded refinement trigger policy."""

from __future__ import annotations

from datetime import datetime, timedelta

from facevault.db.models import BackgroundJob, StagingItem


class RefinementScheduler:
    def __init__(self, trigger_count: int = 200, interval: timedelta = timedelta(hours=24)):
        self.trigger_count = trigger_count
        self.interval = interval

    def should_trigger(self, unresolved_count: int, last_run: datetime | None, now: datetime | None = None) -> bool:
        now = now or datetime.utcnow()
        if unresolved_count >= self.trigger_count:
            return True
        return last_run is None or now - last_run >= self.interval

    def should_trigger_session(self, session, now: datetime | None = None) -> bool:
        unresolved = session.query(StagingItem).filter(StagingItem.resolution.is_(None)).count()
        last_job = session.query(BackgroundJob).filter(
            BackgroundJob.job_type == "refinement",
            BackgroundJob.status == "completed",
        ).order_by(BackgroundJob.completed_at.desc()).first()
        return self.should_trigger(unresolved, last_job.completed_at if last_job else None, now)
