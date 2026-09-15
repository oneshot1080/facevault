"""Durable, review-safe media access for staging cases."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import json
from pathlib import Path

from PIL import Image
from sqlalchemy.orm import Session

from facevault.config import Config
from facevault.core.event_log_repo import EventLogRepository
from facevault.core.library_paths import is_forbidden_path, strip_extended_prefix, to_extended_path
from facevault.db.models import Face, Photo, PhotoLocation, StagingItem


@dataclass(frozen=True)
class SourceResolution:
    state: str
    path: Path | None = None


@dataclass(frozen=True)
class ReplacementCheck:
    accepted: bool
    confirmation_required: bool
    distance: float | None


class StagingMediaService:
    """Resolve original media without retaining copies and cache only previews."""

    def __init__(self, session: Session, config: Config) -> None:
        self.session = session
        self.config = config
        self.embedding_distance = self._default_embedding_distance

    def ensure_preview(self, item: StagingItem) -> Path | None:
        existing = self._preview_path(item)
        if existing is not None:
            return existing
        source = self.resolve_source(item)
        if source.path is None:
            return None
        preview = self.config.staging_preview_dir / str(item.staging_id) / "preview.jpg"
        preview.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._preview_image(source.path) as image:
                image = image.convert("RGB")
                face = self._face(item)
                if face is not None and all(value is not None for value in (face.bbox_x, face.bbox_y, face.bbox_w, face.bbox_h)):
                    width, height = image.size
                    if max(face.bbox_x, face.bbox_y, face.bbox_w, face.bbox_h) <= 1.0:
                        bx, by, bw, bh = face.bbox_x * width, face.bbox_y * height, face.bbox_w * width, face.bbox_h * height
                    else:
                        bx, by, bw, bh = face.bbox_x, face.bbox_y, face.bbox_w, face.bbox_h
                    margin_x = bw * 0.40
                    margin_y = bh * 0.40
                    left = max(0, int(bx - margin_x))
                    top = max(0, int(by - margin_y))
                    right = min(width, int(bx + bw + margin_x))
                    bottom = min(height, int(by + bh + margin_y))
                    if right > left and bottom > top:
                        image = image.crop((left, top, right, bottom))
                image.thumbnail((512, 512))
                image.save(preview, format="JPEG", quality=85)
        except (OSError, ValueError):
            return None
        item.preview_path = str(preview.resolve())
        self._audit("staging_preview_generated", item, {"preview_path": item.preview_path})
        return preview.resolve()

    def resolve_source(self, item: StagingItem) -> SourceResolution:
        photo = self._photo(item)
        if photo is None:
            item.source_state = "missing"
            return SourceResolution("missing")
        current = self._existing_path(photo.file_path)
        if current is not None:
            item.source_state = "available"
            return SourceResolution("available", current)
        for loc in self.session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).all():
            loc_path = self._existing_path(loc.path)
            if loc_path is not None:
                photo.file_path = str(loc_path)
                item.source_state = "available"
                return SourceResolution("available", loc_path)
        relinked = find_managed_hash(self.config.output_dir, self.config.staging_preview_dir, photo.file_hash)
        if relinked is None:
            item.source_state = "missing"
            return SourceResolution("missing")
        photo.file_path = str(relinked)
        item.source_state = "relinked"
        self._audit("staging_source_relinked", item, {"path": photo.file_path})
        return SourceResolution("relinked", relinked)

    def check_replacement(self, item: StagingItem, path: Path) -> ReplacementCheck:
        candidate = self._existing_path(path)
        if candidate is None or self._photo(item) is None:
            return ReplacementCheck(False, False, None)
        distance = float(self.embedding_distance(item, candidate))
        if distance <= 0.30:
            return ReplacementCheck(True, False, distance)
        if distance <= 0.40:
            return ReplacementCheck(False, True, distance)
        return ReplacementCheck(False, False, distance)

    def attach_replacement(self, item: StagingItem, path: Path, confirmed: bool) -> SourceResolution:
        candidate = self._existing_path(path)
        check = self.check_replacement(item, path)
        if candidate is None or (not check.accepted and not (check.confirmation_required and confirmed)):
            return SourceResolution("replacement_rejected")
        payload = self._payload(item)
        payload["replacement_path"] = str(candidate)
        payload["replacement_distance"] = check.distance
        item.payload_json = json.dumps(payload, sort_keys=True)
        item.source_state = "replacement_attached"
        self._audit("staging_replacement_attached", item, {"path": str(candidate), "distance": check.distance})
        return SourceResolution("replacement_attached", candidate)

    def _photo(self, item: StagingItem) -> Photo | None:
        if item.photo_id is not None:
            photo = self.session.get(Photo, item.photo_id)
            if photo is not None:
                return photo
        face = self._face(item)
        if face is not None and face.photo_id is not None:
            photo = self.session.get(Photo, face.photo_id)
            if photo is not None:
                return photo
        payload = self._payload(item)
        if payload.get("photo_id") is not None:
            photo = self.session.get(Photo, payload.get("photo_id"))
            if photo is not None:
                return photo
        if item.item_type == "suggested_person_merge":
            from facevault.db.models import Subcluster, SubclusterMember
            for person_id in (payload.get("person_id_1"), payload.get("person_id_2")):
                subcluster = self.session.query(Subcluster).filter_by(person_id=person_id, status="active").first()
                if subcluster is None:
                    continue
                member = self.session.query(SubclusterMember).filter_by(subcluster_id=subcluster.subcluster_id).first()
                merge_face = self.session.get(Face, member.face_id) if member else None
                photo = self.session.get(Photo, merge_face.photo_id) if merge_face else None
                if photo is not None:
                    return photo
        return None

    def _face(self, item: StagingItem) -> Face | None:
        if item.representative_face_id is not None:
            face = self.session.get(Face, item.representative_face_id)
            if face is not None:
                return face
        payload = self._payload(item)
        face_id = payload.get("face_id")
        if not face_id and payload.get("face_ids"):
            face_id = payload["face_ids"][0]
        if not face_id and item.item_type == "suggested_split":
            groups = payload.get("proposed_clusters", [])
            if groups and groups[0]:
                face_id = groups[0][0]
        if not face_id and item.item_type == "suggested_person_merge":
            from facevault.db.models import Subcluster, SubclusterMember
            for person_id in (payload.get("person_id_1"), payload.get("person_id_2")):
                subcluster = self.session.query(Subcluster).filter_by(person_id=person_id, status="active").first()
                if subcluster is None:
                    continue
                member = self.session.query(SubclusterMember).filter_by(subcluster_id=subcluster.subcluster_id).first()
                if member:
                    face_id = member.face_id
                    break
        if not face_id and (item.item_type == "unidentified_group" or item.subcluster_id is not None or payload.get("subcluster_id")):
            from facevault.db.models import SubclusterMember
            sub_id = item.subcluster_id or payload.get("subcluster_id")
            if sub_id:
                member = self.session.query(SubclusterMember).filter_by(subcluster_id=sub_id).first()
                if member:
                    face_id = member.face_id
        if face_id is not None:
            return self.session.get(Face, face_id)
        return None

    def _preview_path(self, item: StagingItem) -> Path | None:
        if not item.preview_path:
            return None
        path = self._existing_path(item.preview_path)
        if path is None:
            return None
        try:
            return path if path.is_relative_to(self.config.staging_preview_dir.resolve()) else None
        except OSError:
            return None

    @staticmethod
    def _existing_path(value: str | Path) -> Path | None:
        try:
            path = Path(strip_extended_prefix(value)).resolve()
            return path if to_extended_path(path).is_file() else None
        except OSError:
            return None

    @staticmethod
    def _payload(item: StagingItem) -> dict:
        try:
            value = json.loads(item.payload_json)
            return value if isinstance(value, dict) else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _preview_image(path: Path) -> Image.Image:
        video_exts = {".mp4", ".avi", ".mov", ".mkv", ".flv", ".webm", ".wmv", ".m4v", ".3gp", ".mpg", ".mpeg"}
        if path.suffix.lower() not in video_exts:
            return Image.open(to_extended_path(path))
        import cv2

        path_str = str(strip_extended_prefix(path))
        capture = cv2.VideoCapture(path_str)
        frame = None
        try:
            total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
            if total_frames > 0:
                sample_ratios = [0.05, 0.1, 0.2, 0.3, 0.5, 0.0]
                for r in sample_ratios:
                    idx = int(total_frames * r)
                    capture.set(cv2.CAP_PROP_POS_FRAMES, idx)
                    ok, f = capture.read()
                    if ok and f is not None and f.size > 0:
                        if f.mean() > 8:
                            frame = f
                            break
                        if frame is None:
                            frame = f
            if frame is None:
                capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = capture.read()
        finally:
            capture.release()
        if frame is None:
            raise OSError(f"Unable to read video frame: {path}")
        return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))

    @staticmethod
    def _default_embedding_distance(_item: StagingItem, _path: Path) -> float:
        """Production callers must inject an embedding comparator; fail closed meanwhile."""
        return 1.0

    def _audit(self, event_type: str, item: StagingItem, after_state: dict) -> None:
        EventLogRepository(self.session).add_log(
            event_type=event_type,
            actor="system",
            target_type="staging_item",
            target_id=item.staging_id,
            trigger_reason={"reason": "staging_media_service"},
            after_state=after_state,
        )


def find_managed_hash(output_dir: Path, preview_dir: Path, file_hash: str) -> Path | None:
    """Return a matching file only from managed output, never from a preview cache."""
    output_dir = Path(output_dir).resolve()
    preview_dir = Path(preview_dir).resolve()
    if not output_dir.is_dir():
        return None
    for root, directories, files in os.walk(output_dir):
        root = Path(root)
        directories[:] = sorted(
            name for name in directories
            if not is_forbidden_path(root / name, output_dir)
        )
        for name in sorted(files):
            candidate = root / name
            try:
                resolved = candidate.resolve()
                if (is_forbidden_path(resolved, output_dir) or not resolved.is_relative_to(output_dir)
                        or resolved.is_relative_to(preview_dir)):
                    continue
                if _sha256(resolved) == file_hash:
                    return resolved
            except OSError:
                continue
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with to_extended_path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
