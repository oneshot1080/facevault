# FaceVault TUI-to-WinUI 3 GUI Porting Plan

This plan outlines the mapping and translation of python-based Textual TUI screens to C# WinUI 3 Fluent XAML pages.

## 1. Feature Screen Mapping

| C# WinUI 3 Page | Replaces TUI Screen | Description & Key UI Elements |
|---|---|---|
| `DashboardPage.xaml` | `dashboard.py` | Total counts, db size, GPU status, dynamic line graph of ingestion. *(Scaffolded, needs real-time refresh).* |
| `ScanPage.xaml` | `scan.py` | Progress bar, current file being processed, numbers of active vs staging vs error images, and cancel button. |
| `PersonsPage.xaml` | `persons.py` | ListView of persons, filter/search bar, renaming field, selection checkboxes for multi-person merging. |
| `FoldersPage.xaml` | `folders.py` | Add/Remove folder paths to scan or exclude, with file picker dialog support. |
| `HistoryPage.xaml` | `history.py` | Table layout showing chronological event logs, with filters for actor type (System/User) and target type. |
| `SettingsPage.xaml` | `settings.py` | Sliders for dynamic cluster margin, dynamic k factor, and GPU execution provider toggles. |
| `DataAuditPage.xaml` | `data.py` & `audit.py` | Manual overrides list, EER (Equal Error Rate) audit numbers, and DB cleanup buttons. |

---

## 2. Porting Tasks

### Task 1: Port `folders.py` to `FoldersPage.xaml` (Manage Scan Folders)
- Add RPC methods to `IGrpcService` for scan folder management (adding/removing scan paths, fetching lists).
- Create `FoldersPage.xaml` containing two list sections: "Watched Folders" and "Excluded Folders".
- Add "Add Path" button triggering native Windows `FolderPicker`.

### Task 2: Port `history.py` to `HistoryPage.xaml` (Event Log viewer) [COMPLETED]
- Create `HistoryPage.xaml` with a clean `DataGrid` (or standard `ListView` grid) showing events from the `GetEventLog` RPC.
- Add filters for Actor (All / System / User) and Target Type.

### Task 3: Port `persons.py` to `PersonsPage.xaml` (Identity Manager) [COMPLETED]
- Implement `PersonsPage.xaml` displaying active persons.
- Add rename inline textbox and a "Merge Selected" button utilizing the `MergePersons` gRPC call.

### Task 4: Port `settings.py` to `SettingsPage.xaml` (Configuration) [COMPLETED]
- Add settings page with sliders for thresholds (`k` factor, `REVIEW_MARGIN`) and toggle switch for GPU execution.
- Call `UpdateConfig` RPC when settings are modified.
