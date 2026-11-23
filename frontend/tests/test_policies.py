"""Unit tests for all frontend domain policies."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from facevault_ui.services.contracts import ActionResult, OperationDto, PersonDto, StagingItemDto
from facevault_ui.services.policies import (
    BackendRestartPolicy,
    LocalMediaUriPolicy,
    ScanDepthPolicy,
    ScanPageStateMapper,
    ScanProgressPresenter,
    ScanSessionSnapshot,
    StagingFilterPolicy,
    StagingPreview,
    StagingResolutionPolicy,
    paths_overlap,
)


def test_staging_filter_policy_builds_normalized_request():
    req = StagingFilterPolicy.build(
        filter_type="uncertain_face",
        tags=["video", "  unidentified ", "VIDEO", ""],
        source_state=" missing ",
        any_tag=True,
        page=2,
        page_size=25,
    )
    assert req.filter_type == "uncertain_face"
    assert req.tags == ("unidentified", "video")
    assert req.tag_mode == "any"
    assert req.source_state == "missing"
    assert req.limit == 25
    assert req.offset == 50

    fallback = StagingFilterPolicy.build(filter_type="not_a_real_type")
    assert fallback.filter_type == "all"


def test_staging_resolution_policy_validation():
    ok, res, err = StagingResolutionPolicy.try_build_person_resolution(
        create=True, name="  Alice  ", selected_person=None
    )
    assert (ok, res, err) == (True, "create:Alice", "")

    ok, res, err = StagingResolutionPolicy.try_build_person_resolution(
        create=True, name="   ", selected_person=None
    )
    assert ok is False
    assert "Enter a person name" in err

    person = PersonDto(7, "Bob", 3, 0.88, None, 0.48, None, (), ())
    ok, res, err = StagingResolutionPolicy.try_build_person_resolution(
        create=False, name="", selected_person=person
    )
    assert (ok, res, err) == (True, "assign:7", "")

    ok, res, err = StagingResolutionPolicy.try_build_person_resolution(
        create=False, name="", selected_person=None
    )
    assert ok is False
    assert "Choose a person" in err

    assert StagingResolutionPolicy.should_remove_card(ActionResult(True)) is True
    assert StagingResolutionPolicy.should_remove_card(ActionResult(False)) is False
    assert "replacement is no longer available" in StagingResolutionPolicy.replacement_failure_message(
        "replacement_pending"
    )


def test_scan_depth_policy_roundtrip():
    assert ScanDepthPolicy.to_stored_value("Unlimited") == "all"
    assert ScanDepthPolicy.to_stored_value("This folder only (0)") == "top"
    assert ScanDepthPolicy.to_stored_value("1 subfolder level") == "1"
    assert ScanDepthPolicy.to_stored_value("3 subfolder levels") == "3"

    assert ScanDepthPolicy.to_display_value("all") == "Unlimited"
    assert ScanDepthPolicy.to_display_value("top") == "This folder only (0)"
    assert ScanDepthPolicy.to_display_value("0") == "This folder only (0)"
    assert ScanDepthPolicy.to_display_value("1") == "1 subfolder level"
    assert ScanDepthPolicy.to_display_value("2") == "2 subfolder levels"


def test_scan_progress_presenter_and_mapper():
    presenter = ScanProgressPresenter()
    for i in range(250):
        presenter.append_log(f"line-{i}")
    lines = presenter.log_text.splitlines()
    assert len(lines) == 200
    assert lines[0] == "line-50"
    assert lines[-1] == "line-249"

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert presenter.should_render_log(now) is True
    assert presenter.should_render_log(now + timedelta(milliseconds=20)) is False
    assert presenter.should_render_log(now + timedelta(milliseconds=150)) is True

    op = OperationDto(
        id="op-1",
        kind="scan",
        running=True,
        finished=False,
        cancelled=False,
        total=10,
        processed=4,
        ingested=3,
        skipped=1,
        moved=2,
        errors=0,
        current_file="/tmp/a.jpg",
        status_message="Scanning",
        copied=1,
        unknown=1,
        no_face=0,
    )
    snap = ScanSessionSnapshot(True, False, "/tmp/photos", "Scanning...", op, presenter.log_text)
    view = ScanPageStateMapper.map(snap)
    assert view.start_enabled is False
    assert view.cancel_enabled is True
    assert view.progress_maximum == 10
    assert view.progress_value == 4
    assert view.percent_text == "40%"
    assert "Current File: /tmp/a.jpg" == view.current_file_text
    assert "Processed: 4" in view.summary_text


def test_local_media_and_staging_preview(tmp_path):
    img = tmp_path / "face.webp"
    img.write_bytes(b"fake")
    vid = tmp_path / "clip.mp4"
    vid.write_bytes(b"fake")

    assert LocalMediaUriPolicy.resolve_existing_file(str(img)) == img.resolve()
    assert LocalMediaUriPolicy.resolve_existing_file(str(tmp_path / "missing.jpg")) is None
    assert LocalMediaUriPolicy.is_video_path(str(vid)) is True
    assert LocalMediaUriPolicy.is_video_path(str(img)) is False

    item_img = StagingItemDto(1, "uncertain_face", "{}", "", 1, 1, str(img), "ok", (), "pending")
    item_vid = StagingItemDto(2, "uncertain_face", "{}", "", 2, 2, str(vid), "ok", ("video",), "pending")
    assert StagingPreview.get_image_path(item_img) == img.resolve()
    assert StagingPreview.get_image_path(item_vid) is None


def test_backend_restart_policy_bounds_restarts():
    policy = BackendRestartPolicy(max_consecutive_restarts=2)
    assert policy.try_acquire_restart() is True
    assert policy.try_acquire_restart() is False  # already restarting
    policy.release_restart()
    assert policy.try_acquire_restart() is True
    policy.release_restart()
    assert policy.try_acquire_restart() is False  # limit reached
    policy.record_heartbeat_success()
    assert policy.try_acquire_restart() is True


def test_paths_overlap(tmp_path):
    parent = tmp_path / "library"
    child = parent / "Nhung"
    sibling = tmp_path / "other"
    assert paths_overlap(str(parent), str(child)) is True
    assert paths_overlap(str(child), str(parent)) is True
    assert paths_overlap(str(parent), str(sibling)) is False
