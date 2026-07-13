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
            for key in ["output_dir", "threshold_preset", "gpu_backend", "max_history"]:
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
