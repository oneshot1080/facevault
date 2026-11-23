"""Typed DTO contracts matching the FaceVault loopback HTTP API."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class BackendException(Exception):
    """Raised when the FaceVault HTTP backend returns an error payload."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ActionResult:
    success: bool
    message: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ActionResult":
        return cls(
            success=bool(data.get("success", False)),
            message=str(data.get("message", "") or ""),
        )


@dataclass(frozen=True)
class HealthResponse:
    status: str
    timestamp: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HealthResponse":
        return cls(
            status=str(data.get("status", "")),
            timestamp=str(data.get("timestamp", "")),
        )


@dataclass(frozen=True)
class DashboardData:
    total_photos: int
    active_persons: int
    staging_items_count: int
    corrupt_photos: int
    db_size_bytes: str
    recent_logs_summary: tuple[str, ...]
    moved_today: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DashboardData":
        return cls(
            total_photos=int(data.get("totalPhotos", 0)),
            active_persons=int(data.get("activePersons", 0)),
            staging_items_count=int(data.get("stagingItemsCount", 0)),
            corrupt_photos=int(data.get("corruptPhotos", 0)),
            db_size_bytes=str(data.get("dbSizeBytes", "0 B")),
            recent_logs_summary=tuple(str(x) for x in (data.get("recentLogsSummary") or [])),
            moved_today=int(data.get("movedToday", 0)),
        )


@dataclass(frozen=True)
class ConfigResponse:
    settings: dict[str, str]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConfigResponse":
        raw = data.get("settings") or {}
        return cls(settings={str(k): str(v) for k, v in raw.items()})


@dataclass(frozen=True)
class FoldersResponse:
    watched_folders: tuple[str, ...]
    exclude_folders: tuple[str, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FoldersResponse":
        return cls(
            watched_folders=tuple(str(x) for x in (data.get("watchedFolders") or [])),
            exclude_folders=tuple(str(x) for x in (data.get("excludeFolders") or [])),
        )


@dataclass(frozen=True)
class FaceItemDto:
    face_id: int
    photo_path: str
    bbox_x: float
    bbox_y: float
    bbox_w: float
    bbox_h: float

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FaceItemDto":
        return cls(
            face_id=int(data.get("faceId", 0)),
            photo_path=str(data.get("photoPath", "")),
            bbox_x=float(data.get("bboxX", 0.0)),
            bbox_y=float(data.get("bboxY", 0.0)),
            bbox_w=float(data.get("bboxW", 0.0)),
            bbox_h=float(data.get("bboxH", 0.0)),
        )


@dataclass(frozen=True)
class PersonDto:
    id: int
    name: str
    sample_count: int
    average_similarity: float
    custom_threshold: float | None
    dynamic_threshold: float | None
    cluster_thresholds_json: str | None
    photo_paths: tuple[str, ...]
    faces: tuple[FaceItemDto, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PersonDto":
        custom = data.get("customThreshold")
        dynamic = data.get("dynamicThreshold")
        return cls(
            id=int(data.get("id", 0)),
            name=str(data.get("name", "")),
            sample_count=int(data.get("sampleCount", 0)),
            average_similarity=float(data.get("averageSimilarity", 0.0)),
            custom_threshold=float(custom) if custom is not None else None,
            dynamic_threshold=float(dynamic) if dynamic is not None else None,
            cluster_thresholds_json=data.get("clusterThresholdsJson"),
            photo_paths=tuple(str(p) for p in (data.get("photoPaths") or [])),
            faces=tuple(FaceItemDto.from_dict(f) for f in (data.get("faces") or [])),
        )


@dataclass(frozen=True)
class PersonsList:
    items: tuple[PersonDto, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PersonsList":
        return cls(items=tuple(PersonDto.from_dict(item) for item in (data.get("items") or [])))


@dataclass(frozen=True)
class StagingItemDto:
    id: int
    item_type: str
    payload_json: str
    created_at: str
    photo_id: int
    representative_face_id: int
    preview_path: str
    source_state: str
    tags: tuple[str, ...]
    review_state: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StagingItemDto":
        return cls(
            id=int(data.get("id", 0)),
            item_type=str(data.get("itemType", "")),
            payload_json=str(data.get("payloadJson", "{}")),
            created_at=str(data.get("createdAt", "")),
            photo_id=int(data.get("photoId", 0) or 0),
            representative_face_id=int(data.get("representativeFaceId", 0) or 0),
            preview_path=str(data.get("previewPath", "") or ""),
            source_state=str(data.get("sourceState", "") or ""),
            tags=tuple(str(t) for t in (data.get("tags") or [])),
            review_state=str(data.get("reviewState", "") or ""),
        )


@dataclass(frozen=True)
class StagingListResponse:
    items: tuple[StagingItemDto, ...]
    limit: int
    offset: int
    total: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StagingListResponse":
        return cls(
            items=tuple(StagingItemDto.from_dict(i) for i in (data.get("items") or [])),
            limit=int(data.get("limit", 50)),
            offset=int(data.get("offset", 0)),
            total=int(data.get("total", 0)),
        )


@dataclass(frozen=True)
class StagingReplacementCheck:
    accepted: bool
    confirmation_required: bool
    distance: float
    message: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StagingReplacementCheck":
        return cls(
            accepted=bool(data.get("accepted", False)),
            confirmation_required=bool(data.get("confirmationRequired", False)),
            distance=float(data.get("distance", 0.0)),
            message=str(data.get("message", "") or ""),
        )


@dataclass(frozen=True)
class EventLogEntryDto:
    event_id: int
    timestamp: str
    event_type: str
    actor: str
    target_type: str
    target_id: int
    before_state: str
    after_state: str
    trigger_reason: str
    batch_id: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EventLogEntryDto":
        return cls(
            event_id=int(data.get("eventId", 0)),
            timestamp=str(data.get("timestamp", "")),
            event_type=str(data.get("eventType", "")),
            actor=str(data.get("actor", "")),
            target_type=str(data.get("targetType", "")),
            target_id=int(data.get("targetId", 0) or 0),
            before_state=str(data.get("beforeState", "") or ""),
            after_state=str(data.get("afterState", "") or ""),
            trigger_reason=str(data.get("triggerReason", "") or ""),
            batch_id=str(data.get("batchId", "") or ""),
        )


@dataclass(frozen=True)
class EventLogListResponse:
    items: tuple[EventLogEntryDto, ...]
    limit: int
    offset: int
    total: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EventLogListResponse":
        return cls(
            items=tuple(EventLogEntryDto.from_dict(i) for i in (data.get("items") or [])),
            limit=int(data.get("limit", 50)),
            offset=int(data.get("offset", 0)),
            total=int(data.get("total", 0)),
        )


@dataclass(frozen=True)
class OperationDto:
    id: str
    kind: str
    running: bool
    finished: bool
    cancelled: bool
    total: int
    processed: int
    ingested: int
    skipped: int
    moved: int
    errors: int
    current_file: str
    status_message: str
    copied: int = 0
    unknown: int = 0
    no_face: int = 0
    file_logs: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OperationDto":
        no_face_val = data.get("noFace", data.get("no_face", 0))
        return cls(
            id=str(data.get("id", "")),
            kind=str(data.get("kind", "")),
            running=bool(data.get("running", False)),
            finished=bool(data.get("finished", False)),
            cancelled=bool(data.get("cancelled", False)),
            total=int(data.get("total", 0)),
            processed=int(data.get("processed", 0)),
            ingested=int(data.get("ingested", 0)),
            skipped=int(data.get("skipped", 0)),
            moved=int(data.get("moved", 0)),
            errors=int(data.get("errors", 0)),
            current_file=str(data.get("currentFile", "") or ""),
            status_message=str(data.get("statusMessage", "") or ""),
            copied=int(data.get("copied", 0)),
            unknown=int(data.get("unknown", 0)),
            no_face=int(no_face_val or 0),
            file_logs=tuple(str(x) for x in (data.get("fileLogs") or [])),
        )


@dataclass(frozen=True)
class CompositeActionPreview:
    allowed: bool
    preview_json: str
    message: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CompositeActionPreview":
        return cls(
            allowed=bool(data.get("allowed", False)),
            preview_json=str(data.get("previewJson", "") or ""),
            message=str(data.get("message", "") or ""),
        )


@dataclass(frozen=True)
class GpuBenchmarkResponse:
    device_name: str
    iterations_per_second: float
    backend_used: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GpuBenchmarkResponse":
        return cls(
            device_name=str(data.get("deviceName", "")),
            iterations_per_second=float(data.get("iterationsPerSecond", 0.0)),
            backend_used=str(data.get("backendUsed", "")),
        )


@dataclass(frozen=True)
class AutoClassifyResult:
    success: bool
    classified_count: int
    remaining_count: int
    message: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AutoClassifyResult":
        return cls(
            success=bool(data.get("success", False)),
            classified_count=int(data.get("classifiedCount", 0)),
            remaining_count=int(data.get("remainingCount", 0)),
            message=str(data.get("message", "") or ""),
        )
