# FaceVault WinUI 3 Full Parity Scaffolding Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement all 9 screens (Dashboard, Persons, Scan, Folders, Settings, History, Audit Log, GPU Test, Data) and auxiliary widgets (GPU Monitor sidebar, Image Preview) in the WinUI 3 app to reach 100% feature parity with the old TUI and system specification.

---

### Task 1: Complete IGrpcService Interfaces for Remaining Features

- [ ] **Step 1: Expand gRPC Service wrappers**

Update [IGrpcService.cs](file:///D:/python/facevault/OfflineFaceManager/Services/IGrpcService.cs) and [GrpcService.cs](file:///D:/python/facevault/OfflineFaceManager/Services/GrpcService.cs) to expose:
- `GetScanProgressAsync()`
- `StopScanAsync()`
- `GetFoldersAsync()` / `UpdateFoldersAsync()`
- `GetAuditLogsAsync()`
- `RunGpuBenchmarkAsync()`
- `Launch3DSphereVisualizerAsync()`
- `GetEerThresholdsAsync()`

---

### Task 2: Scaffold Remaining Views & Pages

- [ ] **Step 1: Create `ScanPage.xaml` & `ScanPage.xaml.cs`**
  Add Folder Scanner page with folder paths input, progress bar, file-by-file logging textbox, and a Cancel button calling `StopScanAsync()`.

- [ ] **Step 2: Create `FoldersPage.xaml` & `FoldersPage.xaml.cs`**
  Add UI lists to manage watched and excluded folder paths, supporting check/toggle to enable/disable, and FolderPicker.

- [ ] **Step 3: Create `AuditLogPage.xaml` & `AuditLogPage.xaml.cs`**
  Add ListView or grid to display 100 recent audit logs from SQLite.

- [ ] **Step 4: Create `GpuTestPage.xaml` & `GpuTestPage.xaml.cs`**
  Add GPU detection info display, benchmark control button to trigger 10-iteration ONNX benchmark, and results report area.

- [ ] **Step 5: Create `DataPage.xaml` & `DataPage.xaml.cs`**
  Add button to launch 3D Sphere Visualizer, EER threshold analytics display, and grid to set person-level dynamic thresholds.

---

### Task 3: Update Main Window & Auxiliary Widgets

- [ ] **Step 1: Add GPU Monitor Sidebar Widget**
  Add a real-time GPU load progress bar widget inside the NavigationView sidebar in [MainWindow.xaml](file:///D:/python/facevault/OfflineFaceManager/MainWindow.xaml), updated periodically by a 1-second timer calling backend diagnostics.

- [ ] **Step 2: Update NavigationView Menu Items**
  Expose all 9 pages in the navigation pane.

- [ ] **Step 3: Update Dashboard Page cards**
  Add 4 cards (Total Photos, Persons, New Faces, Moved Today), a "Sync DEMO" button, and real-time activity log area.

---

### Task 4: Compile and Launch

- [ ] **Step 1: Verify the build succeeds**
- [ ] **Step 2: Launch and confirm visual and functional parity**
