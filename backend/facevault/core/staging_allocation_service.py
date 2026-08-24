"""Allocate scanned media once across confirmed and review-only identities."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from facevault.config import Config
from facevault.core.library_paths import validate_person_directory_name
from facevault.core.staging_media_service import StagingMediaService
from facevault.db.models import Face, Person, Photo, PhotoIdentityAssignment, Subcluster, SubclusterMember
from facevault.engine.organizer import FileOrganizer, OrganizationResult
from facevault.core.filesystem_operation import FilesystemOperationJournal


@dataclass(frozen=True)
class AllocationResult:
    photo_id: int
    primary_destination: Path | None
    copied_destinations: tuple[Path, ...]
    unknown: bool
    error: str | None = None
    source_path: Path | None = None
    operation_id: str | None = None


@dataclass(frozen=True)
class DesiredLocation:
    role: str
    directory: Path
    person_id: int | None = None


class StagingAllocationService:
    """One allocation path for ingest and later staging resolution."""

    def __init__(self, session: Session, output_dir: Path | None = None) -> None:
        self.session = session
        config = Config(session)
        self.media = StagingMediaService(session, config)
        self.organizer = FileOrganizer(Path(output_dir) if output_dir is not None else config.output_dir)
        self.journal = FilesystemOperationJournal(self.organizer.output_dir / ".facevault-allocation-journal.json")

    def desired_locations(self, photo_id: int, additional_person_ids=()) -> tuple[DesiredLocation, ...]:
        face_person_ids = {
            person_id for (person_id,) in self.session.query(Subcluster.person_id)
            .join(SubclusterMember, SubclusterMember.subcluster_id == Subcluster.subcluster_id)
            .join(Face, Face.face_id == SubclusterMember.face_id)
            .filter(
                Face.photo_id == photo_id,
                Subcluster.status == "active",
                Subcluster.person_id.is_not(None),
            )
        }
        assigned_person_ids = {
            person_id for (person_id,) in self.session.query(PhotoIdentityAssignment.person_id)
            .filter(PhotoIdentityAssignment.photo_id == photo_id)
        }
        person_ids = face_person_ids | assigned_person_ids | {int(value) for value in additional_person_ids}
        people = (
            self.session.query(Person)
            .filter(Person.person_id.in_(person_ids), Person.status == "active")
            .order_by(Person.person_id)
            .all()
            if person_ids else []
        )
        active_people = self.session.query(Person).filter(Person.status == "active").all()
        if people:
            return tuple(
                DesiredLocation(
                    "canonical" if index == 0 else "person_copy",
                    self.organizer.output_dir / validate_person_directory_name(
                        person.display_name,
                        (other.display_name for other in active_people if other.person_id != person.person_id),
                    ),
                    person.person_id,
                )
                for index, person in enumerate(people)
            )
        system = "Unknown" if self.session.query(Face.face_id).filter(Face.photo_id == photo_id).first() else "No_Face"
        return (DesiredLocation("canonical", self.organizer.output_dir / system),)

    def allocate_photo(self, photo_id: int, additional_person_ids=()) -> AllocationResult:
        photo = self.session.get(Photo, photo_id)
        if photo is None:
            return AllocationResult(photo_id, None, (), False, "photo_not_found")
        source_item = self._source_item(photo_id)
        if source_item is not None:
            source = self.media.resolve_source(source_item)
            if source.path is None:
                return AllocationResult(photo_id, None, (), False, "source_missing")
            # The resolver is the sole source of truth for the path used by
            # organization; no shadow media/source path is retained.
            photo.file_path = str(source.path)
        source_path = Path(photo.file_path)
        result = self.organizer.organize_scanned_photo(
            self.session,
            photo,
            batch_id=photo.import_batch_id,
            journal=self.journal,
            desired_locations=self.desired_locations(photo_id, additional_person_ids),
        )
        allocation = self._result(photo_id, result, source_path)
        if result.operation_id:
            allocation = AllocationResult(**{**allocation.__dict__, "operation_id": result.operation_id})
        return allocation

    def rollback_allocations(self, results) -> None:
        """Undo filesystem effects for allocations whose DB transaction failed."""
        journal = self.journal
        for result in results:
            if result.primary_destination is not None or result.copied_destinations:
                if result.operation_id is None:
                    journal.record(result.source_path, result.primary_destination, result.copied_destinations)
        journal.rollback()

    def complete_allocations(self, results) -> None:
        self.journal.complete(result.operation_id for result in results if result.operation_id)

    def allocate_group(self, subcluster_id: int, person_id: int) -> list[AllocationResult]:
        photo_ids = [
            photo_id for (photo_id,) in self.session.query(Face.photo_id)
            .join(SubclusterMember, SubclusterMember.face_id == Face.face_id)
            .filter(SubclusterMember.subcluster_id == subcluster_id)
            .distinct()
            .order_by(Face.photo_id)
        ]
        return [self.allocate_photo(photo_id, (person_id,)) for photo_id in photo_ids]

    def _source_item(self, photo_id: int):
        from facevault.db.models import StagingItem

        return self.session.query(StagingItem).filter(
            StagingItem.photo_id == photo_id,
            StagingItem.resolved_at.is_(None),
        ).order_by(StagingItem.staging_id).first()

    @staticmethod
    def _result(photo_id: int, result: OrganizationResult, source_path: Path | None = None) -> AllocationResult:
        return AllocationResult(
            photo_id=photo_id,
            primary_destination=result.primary_destination,
            copied_destinations=result.copied_destinations,
            unknown=result.unknown,
            error=result.error,
            source_path=source_path,
        )
