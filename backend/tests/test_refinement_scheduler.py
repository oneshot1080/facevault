from datetime import datetime, timedelta

from facevault.core.refinement_scheduler import RefinementScheduler


def test_scheduler_triggers_at_unresolved_count_or_interval():
    scheduler = RefinementScheduler(trigger_count=200, interval=timedelta(hours=24))
    now = datetime.utcnow()
    assert scheduler.should_trigger(unresolved_count=199, last_run=now - timedelta(hours=1), now=now) is False
    assert scheduler.should_trigger(unresolved_count=200, last_run=now, now=now) is True
    assert scheduler.should_trigger(unresolved_count=1, last_run=now - timedelta(hours=24), now=now) is True
