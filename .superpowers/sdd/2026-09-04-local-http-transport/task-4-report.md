# Task 4 Implementation Report: Replace generated protobuf C# types and client with one HTTP client seam

## Summary
Task 4 of the FaceVault local HTTP transport migration has been fully executed, verified, and committed.

- Replaced generated protobuf C# contracts and gRPC client with a clean HTTP backend client seam (`IBackendClient` / `HttpBackendClient`).
- Defined immutable camelCase DTO records in `frontend/Services/BackendContracts.cs`.
- Implemented `HttpBackendClient` with per-request `HttpRequestMessage` carrying `X-FaceVault-Token`, custom `BackendException` mapping for errors, and zero automated retries for mutating operations.
- Migrated `ScanSessionCoordinator` from gRPC streaming to 750 ms polling of `GetOperationAsync(opId)`.
- Updated all WinUI pages (`DashboardPage`, `AuditLogPage`, `HistoryPage`, `PersonsPage`, `StagingPage`, `SettingsPage`, `FoldersPage`, `DataPage`, `MainWindow`) to consume HTTP DTOs and polling.
- DataPage now displays "Not measured" for removed EER/FAR/FRR features, with obsolete calls (`ResetDatabaseAsync`, `Launch3DSphereVisualizerAsync`, `GetEerThresholdsAsync`) removed.
- Replaced `GrpcServiceTests.cs` with `HttpBackendClientTests.cs` utilizing a controlled `HttpMessageHandler` mock to verify HTTP verbs, routes, query parameters, auth headers, payload serialization, error response mapping, and lack of mutation retry.
- Updated `ScanSessionCoordinatorTests.cs` verifying the deterministic 750 ms polling interval via `IScanNotificationScheduler`, progress rendering, cancellation via `CancelOperationAsync`, terminal failure handling, completion callbacks, and presentation notification coalescing.

## Verification Evidence
1. **Frontend Test Suite**:
   ```
   dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore
   Passed! - Failed: 0, Passed: 75, Skipped: 0, Total: 75, Duration: 356 ms
   ```
2. **Release Build**:
   ```
   dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64 --no-restore
   FaceVault -> D:\python\facevault\frontend\bin\x64\Release\net8.0-windows10.0.19041.0\win-x64\FaceVault.dll
   Build succeeded. 0 Error(s)
   ```
3. **GitNexus Graph Analysis**:
   - Reindexed with `node .gitnexus/run.cjs analyze`: 3,472 nodes, 7,477 edges, 183 flows.
   - Change detection: `node .gitnexus/run.cjs detect-changes --scope all --repo .`: 34 files, 278 symbols, expected processes affected across HTTP client contract, scan lifecycle, WinUI views, and tests.
4. **Git Commit**:
   - `master f2c509f`: `feat: use local http backend client`
