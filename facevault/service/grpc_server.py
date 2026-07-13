"""gRPC Server implementation hosting PhotoManagement service."""
import os
import sys
import logging
import time
from concurrent import futures
from datetime import datetime, timezone
import json
from pathlib import Path

import grpc
import numpy as np

from facevault.service import photomgmt_pb2
from facevault.service import photomgmt_pb2_grpc
from facevault.db.database import get_session
from facevault.db.models import Person, Photo
from facevault.config import Config

logger = logging.getLogger(__name__)

# gRPC server named pipe or TCP address
PIPE_PATH = r"\\.\pipe\OfflineFaceManager"
PORT = "[::]:50051"

class PhotoManagementServicer(photomgmt_pb2_grpc.PhotoManagementServicer):
    """Provides methods that implement functionality of photomgmt service."""

    def Ping(self, request, context):
        return photomgmt_pb2.Pong(timestamp=datetime.now(timezone.utc).isoformat())

    def GetConfig(self, request, context):
        session = get_session()
        try:
            cfg = Config(session)
            settings = {}
            for key in ["output_dir", "threshold_preset", "gpu_backend", "max_history", "k_factor", "review_margin", "gpu_execution"]:
                val = cfg.get(key)
                if val:
                    settings[key] = val
            return photomgmt_pb2.ConfigResponse(settings=settings)
        finally:
            session.close()

    def UpdateConfig(self, request, context):
        session = get_session()
        try:
            cfg = Config(session)
            for key, val in request.settings.items():
                cfg.set(key, val)
            
            # Log audit config change
            from facevault.audit import log_audit_event
            log_audit_event("config_changed", {"settings": dict(request.settings)})
            
            # Return fresh config
            settings = {k: cfg.get(k) or "" for k in request.settings.keys()}
            return photomgmt_pb2.ConfigResponse(settings=settings)
        finally:
            session.close()

    def GetDashboard(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import StagingItem
            total_photos = session.query(Photo).count()
            active_persons = session.query(Person).filter(Person.status != "deleted").count()
            corrupt = session.query(Photo).filter(Photo.status == "corrupt").count()
            staging_count = session.query(StagingItem).filter(StagingItem.resolution == None).count()
            
            db_path = Path.home() / ".facevault" / "facevault.db"
            db_size = "0 MB"
            if db_path.exists():
                db_size = f"{db_path.stat().st_size / (1024 * 1024):.2f} MB"
                
            return photomgmt_pb2.DashboardData(
                total_photos=total_photos,
                active_persons=active_persons,
                staging_items_count=staging_count,
                corrupt_photos=corrupt,
                db_size_bytes=db_size,
                recent_logs_summary=[]
            )
        finally:
            session.close()

    def GetStagingItems(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import StagingItem
            query = session.query(StagingItem).filter(StagingItem.resolution == None)
            if request.filter_type != "all" and request.filter_type != "":
                query = query.filter_by(item_type=request.filter_type)
            
            items = query.limit(request.limit or 50).offset(request.offset or 0).all()
            for item in items:
                yield photomgmt_pb2.StagingItem(
                    id=item.staging_id,
                    item_type=item.item_type,
                    payload_json=item.payload_json,
                    created_at=item.created_at.isoformat() if item.created_at else ""
                )
        finally:
            session.close()

    def ResolveStagingItems(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import StagingItem
            for sid in request.staging_ids:
                item = session.get(StagingItem, sid)
                if item:
                    item.resolution = request.resolution
                    item.resolved_at = datetime.utcnow()
            session.commit()
            return photomgmt_pb2.ActionResponse(success=True, message="Resolved staging items successfully.")
        except Exception as e:
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(e))
        finally:
            session.close()

    def GetPersons(self, request, context):
        session = get_session()
        try:
            persons = session.query(Person).filter(Person.status == "active").all()
            items = []
            for p in persons:
                items.append(photomgmt_pb2.PersonItem(
                    id=p.person_id,
                    name=p.display_name or "",
                    sample_count=0, # Computed as needed
                    average_similarity=0.0
                ))
            return photomgmt_pb2.PersonsList(items=items)
        finally:
            session.close()

    def RenamePerson(self, request, context):
        session = get_session()
        try:
            p = session.get(Person, request.person_id)
            if not p:
                return photomgmt_pb2.ActionResponse(success=False, message="Person not found")
            
            before = {"display_name": p.display_name}
            p.display_name = request.new_name
            
            from facevault.db.models import EventLog
            log_entry = EventLog(
                event_type="user_correction",
                actor="user",
                target_type="person",
                target_id=p.person_id,
                before_state=json.dumps(before),
                after_state=json.dumps({"display_name": request.new_name}),
                trigger_reason=json.dumps({"action": "rename"})
            )
            session.add(log_entry)
            session.commit()
            return photomgmt_pb2.ActionResponse(success=True, message="Renamed person successfully")
        except Exception as e:
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(e))
        finally:
            session.close()

    def MergePersons(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import Subcluster
            src = session.get(Person, request.source_person_id)
            tgt = session.get(Person, request.target_person_id)
            if not src or not tgt:
                return photomgmt_pb2.ActionResponse(success=False, message="One or both persons not found")
            
            # Transfer all subclusters
            subclusters = session.query(Subcluster).filter_by(person_id=src.person_id).all()
            for sub in subclusters:
                sub.person_id = tgt.person_id
            
            before = {"person_id": src.person_id, "status": src.status}
            src.status = "merged"
            
            from facevault.db.models import EventLog
            log_entry = EventLog(
                event_type="person_merge_confirmed",
                actor="user",
                target_type="person",
                target_id=src.person_id,
                before_state=json.dumps(before),
                after_state=json.dumps({"person_id": src.person_id, "status": "merged"}),
                trigger_reason=json.dumps({"merged_into": tgt.person_id})
            )
            session.add(log_entry)
            session.commit()
            return photomgmt_pb2.ActionResponse(success=True, message="Merged persons successfully")
        except Exception as e:
            session.rollback()
            return photomgmt_pb2.ActionResponse(success=False, message=str(e))
        finally:
            session.close()

    def GetEventLog(self, request, context):
        session = get_session()
        try:
            from facevault.db.models import EventLog as DBEventLog
            query = session.query(DBEventLog)
            if request.filter_actor != "all" and request.filter_actor != "":
                query = query.filter_by(actor=request.filter_actor)
            
            logs = query.order_by(DBEventLog.event_id.desc()).limit(request.limit or 50).offset(request.offset or 0).all()
            for log in logs:
                yield photomgmt_pb2.EventLogEntry(
                    event_id=log.event_id,
                    timestamp=log.ts.isoformat() if log.ts else "",
                    event_type=log.event_type,
                    actor=log.actor or "",
                    target_type=log.target_type,
                    target_id=log.target_id,
                    before_state=log.before_state or "",
                    after_state=log.after_state or "",
                    trigger_reason=log.trigger_reason or "",
                    batch_id=log.batch_id or ""
                )
        finally:
            session.close()

    def IngestPhotos(self, request, context):
        from facevault.core.uow import UnitOfWork
        from facevault.db.database import get_session
        from facevault.core.ingestion_service import IngestionService
        import os
        
        # 1. Collect all files from provided paths
        files_to_ingest = []
        for path_str in request.paths:
            p = Path(path_str)
            if p.is_file():
                files_to_ingest.append(p)
            elif p.is_dir():
                for root, _, files in os.walk(p):
                    for file in files:
                        if file.lower().endswith(('.png', '.jpg', '.jpeg')):
                            files_to_ingest.append(Path(root) / file)
                            
        total = len(files_to_ingest)
        if total == 0:
            yield photomgmt_pb2.ProgressUpdate(total=0, processed=0, finished=True, status_message="No images found.")
            return

        session_factory = lambda: get_session()
        uow = UnitOfWork(session_factory)
        
        # Instantiate engines and service
        from facevault.engine.face_engine import FaceEngine
        from facevault.engine.yolo_engine import YoloEngine
        
        face_engine = FaceEngine()
        yolo_engine = YoloEngine()
        
        svc = IngestionService(uow, face_engine=face_engine, yolo_engine=yolo_engine)
        
        processed = 0
        moved = 0
        errors = 0
        
        for idx, file_path in enumerate(files_to_ingest):
            try:
                photo = svc.ingest_file(str(file_path))
                processed += 1
                if photo and photo.status == "active":
                    moved += 1
                elif photo and photo.status == "corrupt":
                    errors += 1
            except Exception as e:
                errors += 1
                logger.error("Error ingesting %s: %s", file_path, e)
                
            yield photomgmt_pb2.ProgressUpdate(
                total=total,
                processed=processed,
                moved=moved,
                errors=errors,
                current_file=file_path.name,
                finished=(processed == total),
                status_message=f"Ingesting file {processed}/{total}"
            )




def serve(address=PORT):
    """Starts the gRPC Server."""
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    photomgmt_pb2_grpc.add_PhotoManagementServicer_to_server(
        PhotoManagementServicer(), server
    )
    
    try:
        server.add_insecure_port(address)
        logger.info("Server started on TCP: %s", address)
    except Exception as e:
        logger.error("Failed to bind port %s: %s", address, e)
        raise e

    server.start()
    return server
