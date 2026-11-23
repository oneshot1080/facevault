"""Tests for ScanSessionCoordinator polling, completion, and cancellation."""
from __future__ import annotations

from facevault_ui.services.contracts import ActionResult, OperationDto
from facevault_ui.services.scan_coordinator import ScanSessionCoordinator


class _FakeClient:
    def __init__(self, updates: list[OperationDto]) -> None:
        self._updates = list(updates)
        self.cancelled_ids: list[str] = []

    def start_scan(self, paths: list[str], force_reprocess: bool = False) -> OperationDto:
        return self._updates.pop(0)

    def get_operation(self, op_id: str) -> OperationDto:
        if len(self._updates) > 1:
            return self._updates.pop(0)
        return self._updates[0]

    def cancel_operation(self, op_id: str) -> ActionResult:
        self.cancelled_ids.append(op_id)
        return ActionResult(True, "Cancelled")


def test_scan_coordinator_emits_progress_and_completion(qtbot):
    fake = _FakeClient([
        OperationDto("op-1", "scan", True, False, False, 2, 0, 0, 0, 0, 0, "", "Discovering files..."),
        OperationDto("op-1", "scan", True, False, False, 2, 1, 1, 0, 1, 0, "a.jpg", "Scanning", file_logs=("a.jpg → Alice",)),
        OperationDto("op-1", "scan", False, True, False, 2, 2, 2, 0, 2, 0, "b.jpg", "Scan completed", file_logs=("a.jpg → Alice", "b.jpg → Bob")),
    ])
    coord = ScanSessionCoordinator(fake, poll_interval_seconds=0.02)
    snapshots = []
    coord.state_changed.connect(snapshots.append)

    with qtbot.waitSignal(coord.scan_completed, timeout=3000):
        assert coord.start("/tmp/photos") is True

    assert coord.current.is_running is False
    assert coord.current.status == "Completed"
    assert coord.current.latest_progress is not None
    assert coord.current.latest_progress.processed == 2
    assert "b.jpg → Bob" in coord.current.log_text
    assert len(snapshots) >= 3


def test_scan_coordinator_handles_cancellation(qtbot):
    running_op = OperationDto("op-2", "scan", True, False, False, 10, 1, 1, 0, 0, 0, "a.jpg", "Scanning")
    cancelled_op = OperationDto("op-2", "scan", False, True, True, 10, 1, 1, 0, 0, 0, "a.jpg", "Scan cancelled")

    class _CancelClient(_FakeClient):
        def get_operation(self, op_id: str) -> OperationDto:
            return cancelled_op if self.cancelled_ids else running_op

    fake = _CancelClient([running_op])
    coord = ScanSessionCoordinator(fake, poll_interval_seconds=0.02)
    completed = []
    coord.scan_completed.connect(lambda: completed.append(True))

    assert coord.start("/tmp/photos") is True
    qtbot.waitUntil(lambda: coord.current.latest_progress is not None, timeout=2000)
    coord.cancel()
    qtbot.waitUntil(lambda: not coord.current.is_running, timeout=3000)

    assert coord.current.status == "Cancelled"
    assert fake.cancelled_ids == ["op-2"]
    assert completed == []
