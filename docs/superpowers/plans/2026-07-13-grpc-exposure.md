# FaceVault gRPC API Exposure Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the missing gRPC service endpoints in the Python backend to expose the Ingestion Pipeline, Staging Area, Person records, Event Logs, and Config details to the C# WinUI frontend.

**Architecture:** Extend `PhotoManagementServicer` in `facevault/service/grpc_server.py` to wrap the domain services. Use `UnitOfWork` for transactional data access. Implement a thread-safe scanning runner for the streaming `IngestPhotos` call.

**Tech Stack:** Python 3.11, gRPC, protobuf, SQLAlchemy, pytest.

---

### Task 1: Implement Staging and Dashboard RPCs

**Files:**
- Modify: `facevault/service/grpc_server.py`
- Test: `tests/test_grpc_staging.py`

- [ ] **Step 1: Write the failing test for dashboard and staging RPCs**

```python
# tests/test_grpc_staging.py
import pytest
import grpc
from concurrent import futures
from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.grpc_server import PhotoManagementServicer
from facevault.db.database import init_db
from facevault.db.models import Base

@pytest.fixture
def grpc_server():
    init_db() # Uses defaults / local test path
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    photomgmt_pb2_grpc.add_PhotoManagementServicer_to_server(PhotoManagementServicer(), server)
    port = server.add_insecure_port("[::]:0")
    server.start()
    channel = grpc.insecure_channel(f"localhost:{port}")
    client = photomgmt_pb2_grpc.PhotoManagementClient(channel)
    yield client
    server.stop(0)

def test_grpc_dashboard_and_staging(grpc_server):
    # Verify GetDashboard returns successfully
    dash = grpc_server.GetDashboard(photomgmt_pb2.Empty())
    assert hasattr(dash, "total_photos")
    
    # Verify GetStagingItems stream doesn't crash
    items = list(grpc_server.GetStagingItems(photomgmt_pb2.GetStagingRequest(limit=10, offset=0, filter_type="all")))
    assert isinstance(items, list)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_grpc_staging.py -v`
Expected: FAIL (AssertionError or missing attributes in returned messages).

- [ ] **Step 3: Update `GetDashboard`, `GetStagingItems`, and `ResolveStagingItems`**

Modify `facevault/service/grpc_server.py` to correctly map the request inputs to DB queries and serialize them into protobuf messages.

```python
# facevault/service/grpc_server.py (Modify GetDashboard, add GetStagingItems/ResolveStagingItems)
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_grpc_staging.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_grpc_staging.py facevault/service/grpc_server.py
git commit -m "feat: implement gRPC Staging Items and Dashboard APIs"
```

---

### Task 2: Implement Persons Management and EventLog RPCs

**Files:**
- Modify: `facevault/service/grpc_server.py`
- Test: `tests/test_grpc_persons.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_grpc_persons.py
import pytest
import grpc
from concurrent import futures
from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.grpc_server import PhotoManagementServicer
from facevault.db.database import init_db
from facevault.db.models import Base, Person, Subcluster, EventLog

@pytest.fixture
def grpc_client():
    init_db()
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    photomgmt_pb2_grpc.add_PhotoManagementServicer_to_server(PhotoManagementServicer(), server)
    port = server.add_insecure_port("[::]:0")
    server.start()
    channel = grpc.insecure_channel(f"localhost:{port}")
    client = photomgmt_pb2_grpc.PhotoManagementClient(channel)
    yield client
    server.stop(0)

def test_person_management_grpc(grpc_client):
    from facevault.db.database import get_session
    
    # 1. Setup Person and Subcluster
    session = get_session()
    p1 = Person(person_id=1, display_name="Old Name", status="active")
    p2 = Person(person_id=2, display_name="Person B", status="active")
    sub1 = Subcluster(subcluster_id=10, person_id=1, status="active", exemplar_face_ids="[]")
    session.add_all([p1, p2, sub1])
    session.commit()
    session.close()

    # Rename Person
    resp = grpc_client.RenamePerson(photomgmt_pb2.RenameRequest(person_id=1, new_name="New Name"))
    assert resp.success is True

    # Check database rename
    session = get_session()
    assert session.get(Person, 1).display_name == "New Name"
    session.close()

    # Merge Person 1 into Person 2
    resp_merge = grpc_client.MergePersons(photomgmt_pb2.MergeRequest(source_person_id=1, target_person_id=2))
    assert resp_merge.success is True

    # Check subcluster transferred and source person status updated
    session = get_session()
    assert session.get(Subcluster, 10).person_id == 2
    assert session.get(Person, 1).status == "merged"
    session.close()

    # Query event logs stream
    logs = list(grpc_client.GetEventLog(photomgmt_pb2.GetLogRequest(limit=10, offset=0, filter_actor="all")))
    assert len(logs) >= 2 # Rename + Merge events
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_grpc_persons.py -v`
Expected: FAIL (AssertionError or missing attributes in returned messages).

- [ ] **Step 3: Implement Person & Log methods in Servicer**

Add the methods `GetPersons`, `RenamePerson`, `MergePersons`, and `GetEventLog` in `facevault/service/grpc_server.py`.

```python
# facevault/service/grpc_server.py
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
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `pytest tests/test_grpc_persons.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_grpc_persons.py facevault/service/grpc_server.py
git commit -m "feat: implement Person Management and Event Log gRPC APIs"
```

---

### Task 3: Streaming Ingestion RPC

**Files:**
- Modify: `facevault/service/grpc_server.py`
- Test: `tests/test_grpc_ingest.py`

- [ ] **Step 1: Write integration test for IngestPhotos**

```python
# tests/test_grpc_ingest.py
import pytest
import grpc
import cv2
import numpy as np
from concurrent import futures
from facevault.service import photomgmt_pb2, photomgmt_pb2_grpc
from facevault.service.grpc_server import PhotoManagementServicer
from facevault.db.database import init_db

@pytest.fixture
def grpc_client():
    init_db()
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    photomgmt_pb2_grpc.add_PhotoManagementServicer_to_server(PhotoManagementServicer(), server)
    port = server.add_insecure_port("[::]:0")
    server.start()
    channel = grpc.insecure_channel(f"localhost:{port}")
    client = photomgmt_pb2_grpc.PhotoManagementClient(channel)
    yield client
    server.stop(0)

def test_grpc_ingestion_stream(grpc_client, tmp_path):
    # Setup test image file
    test_file = tmp_path / "test.jpg"
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.imwrite(str(test_file), img)
    
    # Trigger ingest
    req = photomgmt_pb2.IngestRequest(paths=[str(tmp_path)], exclude_paths=[])
    updates = list(grpc_client.IngestPhotos(req))
    
    assert len(updates) > 0
    assert updates[-1].finished is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_grpc_ingest.py -v`
Expected: FAIL (AttributeError: 'PhotoManagementServicer' object has no attribute 'IngestPhotos').

- [ ] **Step 3: Implement IngestPhotos with background worker progress stream**

Add the `IngestPhotos` streaming RPC to the servicer class inside `facevault/service/grpc_server.py`.

```python
# facevault/service/grpc_server.py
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
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `pytest tests/test_grpc_ingest.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_grpc_ingest.py facevault/service/grpc_server.py
git commit -m "feat: implement streaming IngestPhotos gRPC API"
```
