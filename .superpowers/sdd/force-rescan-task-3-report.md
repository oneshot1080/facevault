# Task 3 report

Implemented Identity Manager Force Rescan.

- Added `ForceRescanButton` with destructive confirmation copy.
- Added optional `forceReprocess` propagation through `IGrpcService` and `GrpcService`.
- Reused folder picker and progress stream; refreshes people and Scan Activity on completion.
- Rejects selecting the configured output directory (or an overlapping path).
- Added source-contract test.

Verification:

- Focused frontend test: 1 passed.
- `dotnet build frontend/FaceVault.csproj --no-restore`: passed, 0 errors, 6 existing warnings.
