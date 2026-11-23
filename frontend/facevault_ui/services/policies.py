"""Pure UI domain policies ported from the original desktop frontend."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
from typing import Iterable

from facevault_ui.services.contracts import ActionResult, OperationDto, PersonDto, StagingItemDto


VIDEO_EXTENSIONS: frozenset[str] = frozenset({
    ".mp4", ".mov", ".avi", ".mkv", ".flv", ".webm", ".wmv", ".m4v", ".mpg", ".mpeg", ".3gp",
})

IMAGE_EXTENSIONS: frozenset[str] = frozenset({
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif", ".heic", ".heif",
})

KNOWN_SYSTEM_TAGS: tuple[str, ...] = (
    "unidentified",
    "low_quality",
    "ambiguous_match",
    "missing_source",
    "replacement_pending",
    "preview_unavailable",
    "video",
    "data_error",
    "scan_result_changed",
)


class BackendLifecyclePolicy:
    SHUTDOWN_GRACE_SECONDS: float = 3.0
    HEARTBEAT_INTERVAL_MS: int = 8_000


class BackendRestartPolicy:
    """Bounded automatic restart guard for the local HTTP backend."""

    def __init__(self, max_consecutive_restarts: int = 3) -> None:
        self._max_consecutive_restarts = max_consecutive_restarts
        self._consecutive_restarts = 0
        self._restarting = False

    def try_acquire_restart(self) -> bool:
        if self._restarting or self._consecutive_restarts >= self._max_consecutive_restarts:
            return False
        self._restarting = True
        self._consecutive_restarts += 1
        return True

    def release_restart(self) -> None:
        self._restarting = False

    def record_heartbeat_success(self) -> None:
        self._consecutive_restarts = 0
        self._restarting = False


class LocalMediaUriPolicy:
    @staticmethod
    def normalize_path(path: str | None) -> str:
        if not path or not path.strip():
            return ""
        return str(Path(path.strip()).expanduser())

    @staticmethod
    def is_video_path(path: str | None) -> bool:
        if not path:
            return False
        return Path(path).suffix.lower() in VIDEO_EXTENSIONS

    @staticmethod
    def resolve_existing_file(path: str | None) -> Path | None:
        clean = LocalMediaUriPolicy.normalize_path(path)
        if not clean:
            return None
        candidate = Path(clean)
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            return None
        return None


class StagingPreview:
    @staticmethod
    def get_image_path(item_or_path: StagingItemDto | str | None) -> Path | None:
        raw = item_or_path.preview_path if isinstance(item_or_path, StagingItemDto) else item_or_path
        resolved = LocalMediaUriPolicy.resolve_existing_file(raw)
        if resolved is None:
            return None
        if resolved.suffix.lower() in VIDEO_EXTENSIONS:
            return None
        return resolved


@dataclass(frozen=True)
class StagingFilterRequest:
    filter_type: str
    tags: tuple[str, ...]
    tag_mode: str
    source_state: str
    limit: int
    offset: int


class StagingFilterPolicy:
    RECOGNIZED_FILTER_TYPES: tuple[str, ...] = (
        "all",
        "uncertain_face",
        "suggested_person_merge",
        "suggested_split",
        "body_hint",
        "bulk_import_onboarding",
        "unidentified_group",
        "merge_suggestion",
    )

    @classmethod
    def is_recognized_filter_type(cls, filter_type: str | None) -> bool:
        if not filter_type or not filter_type.strip():
            return False
        normalized = filter_type.strip().lower()
        return any(item.lower() == normalized for item in cls.RECOGNIZED_FILTER_TYPES)

    @classmethod
    def build(
        cls,
        filter_type: str | None = "all",
        tags: Iterable[str] | None = None,
        source_state: str | None = "",
        any_tag: bool = False,
        page: int = 0,
        page_size: int = 50,
    ) -> StagingFilterRequest:
        clean_filter = filter_type.strip() if cls.is_recognized_filter_type(filter_type) else "all"
        seen: dict[str, str] = {}
        for tag in (tags or ()):
            if tag and tag.strip():
                t = tag.strip()
                seen.setdefault(t.lower(), t)
        clean_tags = tuple(sorted(seen.values(), key=str.lower))
        size = max(1, int(page_size))
        offset = max(0, int(page)) * size
        return StagingFilterRequest(
            filter_type=clean_filter,
            tags=clean_tags,
            tag_mode="any" if any_tag else "all",
            source_state=(source_state or "").strip(),
            limit=size,
            offset=offset,
        )


class StagingResolutionPolicy:
    @staticmethod
    def try_build_person_resolution(
        *,
        create: bool,
        name: str | None,
        selected_person: PersonDto | None,
    ) -> tuple[bool, str, str]:
        if create:
            display_name = (name or "").strip()
            if not display_name:
                return False, "", "Enter a person name before confirming."
            return True, f"create:{display_name}", ""

        if selected_person is None:
            return False, "", "Choose a person before confirming."
        return True, f"assign:{selected_person.id}", ""

    @staticmethod
    def should_remove_card(response: ActionResult) -> bool:
        return response.success

    @staticmethod
    def should_reload_after_replacement(response: ActionResult) -> bool:
        return response.success

    @staticmethod
    def failure_message(response: ActionResult) -> str:
        return response.message.strip() or "The backend did not resolve this staging item."

    @staticmethod
    def replacement_failure_message(source_state: str) -> str:
        if (source_state or "").lower() == "replacement_pending":
            return (
                "The replacement is no longer available. Choose the source file again "
                "and check replacement before attaching."
            )
        return "The source file could not be attached. Choose the source file and try again."

    @staticmethod
    def replacement_rejected_message(backend_message: str | None) -> str:
        msg = (backend_message or "").strip()
        if not msg:
            return "This source does not match the staging identity. Choose another source and check similarity."
        return f"{msg} Choose another source and check similarity."


class ScanDepthPolicy:
    OPTIONS: tuple[str, ...] = (
        "This folder only (0)",
        "1 subfolder level",
        "2 subfolder levels",
        "3 subfolder levels",
        "Unlimited",
    )

    @staticmethod
    def to_stored_value(display: str | None) -> str:
        text = (display or "").strip()
        if text.lower() == "unlimited":
            return "all"
        match = re.search(r"\d+", text)
        if match:
            depth = max(0, int(match.group(0)))
            return "top" if depth == 0 else str(min(depth, 3))
        if text.lower() == "top":
            return "top"
        return "all"

    @staticmethod
    def to_display_value(stored: str | None) -> str:
        text = (stored or "").strip().lower()
        if text in ("all", "unlimited", ""):
            return "Unlimited"
        if text in ("top", "0"):
            return "This folder only (0)"
        try:
            depth = int(text)
        except ValueError:
            return "Unlimited"
        if depth <= 0:
            return "This folder only (0)"
        return f"{depth} subfolder level{'' if depth == 1 else 's'}"


class ScanProgressPresenter:
    MAX_LOG_LINES = 200
    RENDER_INTERVAL = timedelta(milliseconds=100)

    def __init__(self) -> None:
        self._log_lines: deque[str] = deque(maxlen=self.MAX_LOG_LINES)
        self._last_rendered_utc = datetime.min.replace(tzinfo=timezone.utc)

    @property
    def log_text(self) -> str:
        return "\n".join(self._log_lines)

    @staticmethod
    def format_summary(update: OperationDto) -> str:
        return (
            f"Processed: {update.processed} | Ingested: {update.ingested} | "
            f"Moved: {update.moved} | Copied: {update.copied} | "
            f"Unknown: {update.unknown} | No face: {update.no_face} | "
            f"Skipped: {update.skipped} | Errors: {update.errors}"
        )

    def append_log(self, line: str) -> None:
        self._log_lines.append(line)

    def should_render_log(self, utc_now: datetime, force: bool = False) -> bool:
        if not force and utc_now - self._last_rendered_utc < self.RENDER_INTERVAL:
            return False
        self._last_rendered_utc = utc_now
        return True


@dataclass(frozen=True)
class ScanSessionSnapshot:
    is_running: bool
    is_cancelling: bool
    path: str
    status: str
    latest_progress: OperationDto | None
    log_text: str

    @classmethod
    def idle(cls) -> "ScanSessionSnapshot":
        return cls(False, False, "", "Idle", None, "")


@dataclass(frozen=True)
class ScanPageViewState:
    path: str
    status: str
    start_enabled: bool
    cancel_enabled: bool
    progress_maximum: int
    progress_value: int
    percent_text: str
    current_file_text: str
    summary_text: str
    log_text: str


_EMPTY_OPERATION = OperationDto(
    id="",
    kind="scan",
    running=False,
    finished=False,
    cancelled=False,
    total=0,
    processed=0,
    ingested=0,
    skipped=0,
    moved=0,
    errors=0,
    current_file="",
    status_message="",
)


class ScanPageStateMapper:
    @staticmethod
    def map(snapshot: ScanSessionSnapshot) -> ScanPageViewState:
        progress = snapshot.latest_progress
        maximum = progress.total if progress is not None else 0
        value = progress.processed if progress is not None else 0
        percent = int((value / maximum) * 100) if maximum > 0 else 0
        return ScanPageViewState(
            path=snapshot.path,
            status=snapshot.status,
            start_enabled=not snapshot.is_running,
            cancel_enabled=snapshot.is_running and not snapshot.is_cancelling,
            progress_maximum=maximum,
            progress_value=value,
            percent_text=f"{percent}%",
            current_file_text="" if progress is None else f"Current File: {progress.current_file}",
            summary_text=ScanProgressPresenter.format_summary(progress or _EMPTY_OPERATION),
            log_text=snapshot.log_text,
        )


def paths_overlap(left: str, right: str) -> bool:
    try:
        a = Path(left).expanduser().resolve(strict=False)
        b = Path(right).expanduser().resolve(strict=False)
        return a == b or a.is_relative_to(b) or b.is_relative_to(a)
    except Exception:
        return False
