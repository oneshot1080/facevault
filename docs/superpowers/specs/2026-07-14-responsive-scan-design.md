# Responsive Folder Scan Design

## Goal

Let users choose the maximum directory depth scanned from a selected folder and keep the desktop application responsive throughout file discovery, inference, progress updates, and cancellation.

## Scope

- Persist a `scan_depth` setting: `0` means only the selected directory, positive values mean that many child-directory levels, and `all` means unlimited depth.
- Expose the setting in System Settings with an explicit Unlimited option.
- Apply it to the gRPC `IngestPhotos` directory traversal while continuing to honor excluded folders.
- Stream discovery progress before inference begins, keep only a bounded UI log, and make cancel signal the active backend scan immediately.

## Architecture

`PhotoManagementServicer` owns one active-scan cancellation event. Its scan iterator walks the filesystem incrementally, emitting a discovery update every bounded batch of files. It then reuses that discovered list for inference and checks the event before each directory and file. `StopScan` sets that event and reports whether a scan was active.

The Scan page keeps receiving the server stream asynchronously, but coalesces progress rendering and caps the visible log to avoid continuous expensive `TextBox` layout. Its Cancel handler calls `StopScanAsync` immediately instead of waiting for a later stream update.

## Error handling and UX

- Invalid setting values fall back to depth `0` (the least surprising/safest bounded scan).
- The Scan page shows `Discovering files…` until a total is known, then reports normal progress.
- A cancelled scan is reported as cancelled, not completed.
- Backend cancellation is cooperative: an in-flight model call is allowed to finish, but no subsequent file is started.

## Verification

- Unit tests cover depth parsing and depth-limited traversal.
- gRPC tests prove discovery emits before ingestion, excludes remain effective, and cancellation stops the stream.
- Frontend tests cover bounded log behavior and the settings value mapping.
- Build the Release WinUI application and run the affected backend/frontend suites.
