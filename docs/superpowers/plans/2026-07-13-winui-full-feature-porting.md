# FaceVault Complete TUI Feature Porting Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fully port all backend and frontend capabilities that the old TUI provided and what the spec requires, including Add Person, Add Sample, Delete Person, Undo, Reset Database, and displaying full details (photos list, change history) for selected persons.

---

### Task 1: Update gRPC Contract & Regenerate Stubs

- [ ] **Step 1: Add new RPCs to `photomgmt.proto`**

Add `CreatePerson`, `AddSample` RPCs to the proto contract file [photomgmt.proto](file:///D:/python/facevault/facevault/service/photomgmt.proto).

```protobuf
service PhotoManagement {
  ...
  rpc CreatePerson(CreatePersonRequest) returns (ActionResponse);
  rpc AddSample(AddSampleRequest) returns (ActionResponse);
  ...
}

message CreatePersonRequest {
  string name = 1;
  string sample_path = 2;
}

message AddSampleRequest {
  int32 person_id = 1;
  string sample_path = 2;
}
```

- [ ] **Step 2: Regenerate Protobuf stubs for Python and C#**

Run script to regenerate protobuf files.
- Python: `python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. facevault/service/photomgmt.proto`
- C# client files are automatically regenerated during compilation due to the `<Protobuf>` item in `OfflineFaceManager.csproj`.

---

### Task 2: Implement Missing gRPC Methods in Python Backend

**Files:**
- Modify: `facevault/service/grpc_server.py`

- [ ] **Step 1: Implement `CreatePerson`**
  Add `CreatePerson` method to instantiate a new `Person` in SQLite DB, copy sample file if provided, calculate embedding, and log `person_created`.

- [ ] **Step 2: Implement `AddSample`**
  Add `AddSample` method to analyze the image using `FaceEngine`, copy to `.facevault/samples/<person_id>`, recalculate exemplar/centroids, and log `sample_added`.

- [ ] **Step 3: Implement `DeletePerson`**
  Add `DeletePerson` method to mark the person status as `deleted`, unlink photos back to `new_face`, and log `person_deleted`.

- [ ] **Step 4: Implement `Undo`**
  Add `Undo` method to fetch `EventLog`, extract `before_state` JSON, restore previous db values, and log `person_merge_reverted` or appropriate event.

- [ ] **Step 5: Implement `ResetDatabase`**
  Add `ResetDatabase` method to clear all tables and run `Base.metadata.create_all`.

---

### Task 3: Port Advanced UI Controls to WinUI 3

**Files:**
- Modify: `OfflineFaceManager/Services/IGrpcService.cs` & `GrpcService.cs`
- Modify: `OfflineFaceManager/Views/PersonsPage.xaml` & `PersonsPage.xaml.cs`

- [x] **Step 1: Update C# client wrapper GrpcService**
  Add wrappers for `CreatePersonAsync`, `AddSampleAsync`, `DeletePersonAsync`, `UndoAsync`, `ResetDatabaseAsync`.

- [x] **Step 2: Implement "+ Add Person", "🗑 Delete", "+ Add Sample", "🔄 Sync Folders" in `PersonsPage.xaml`**
  Add corresponding buttons in `PersonsPage.xaml` with click handlers opening input dialogs or file picker.

- [x] **Step 3: Implement the right column "Classified Photos / Logs" in `PersonsPage.xaml`**
  Add a text block / list view on the right of `PersonsPage.xaml` to display the list of photos belonging to the selected person.

---

### Task 4: Compile and Validate

- [ ] **Step 1: Build the C# project and ensure no errors**
- [ ] **Step 2: Run gRPC server and WinUI 3 to verify functional parity**
