### Task 4: Replace generated protobuf C# types and client with one HTTP client seam

**Files:**
- Create: `frontend/Services/BackendContracts.cs`
- Rename using GitNexus: `frontend/Services/IGrpcService.cs` to `frontend/Services/IBackendClient.cs`
- Replace: `frontend/Services/GrpcService.cs` with `frontend/Services/HttpBackendClient.cs`
- Modify: `frontend/Services/ScanSessionCoordinator.cs`
- Modify: `frontend/Views/DashboardPage.xaml.cs`, `AuditLogPage.xaml.cs`, `HistoryPage.xaml.cs`, `PersonsPage.xaml.cs`, `StagingPage.xaml.cs`, `SettingsPage.xaml.cs`, `FoldersPage.xaml.cs`, `DataPage.xaml.cs`, `MainWindow.xaml.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`
- Rename/replace: `frontend.tests/Services/GrpcServiceTests.cs` -> `frontend.tests/Services/HttpBackendClientTests.cs`
- Modify: `frontend.tests/Services/ScanSessionCoordinatorTests.cs`, `StagingResolutionPolicyTests.cs`, `StagingPreviewTests.cs`, `PersonsPageForceRescanContractTests.cs`

**Interfaces:**
- `IBackendClient` exposes supported resource methods using `BackendContracts` records and `Task`/`Task<T>` values, not generated protobuf types and not `IAsyncEnumerable` for finite lists.
- `HttpBackendClient(HttpClient client, Uri baseUri, string launchToken)` owns no `HttpClient`; every request creates an `HttpRequestMessage` carrying the token and uses `System.Text.Json` camelCase settings.
- `ScanSessionCoordinator` receives `IBackendClient`, starts an operation, and polls `GetOperationAsync` every 750 ms with cancellation-aware `Task.Delay`.

**Instructions:**
- Use GitNexus rename: `node .gitnexus/rename.cjs IGrpcService IBackendClient --apply` and `node .gitnexus/rename.cjs GrpcService HttpBackendClient --apply`.
- Write red contract tests with `HttpMessageHandler` mock checking verb/path/body and token header, finite paging deserialization, error handling, and 750 ms operation polling.
- Remove unsupported features: DataPage shows "Not measured" for EER/FAR/FRR; no calls to ResetDatabase, Launch3DSphereVisualizer, or GetEerThresholds.
- Verify with `dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore` and `dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64 --no-restore`.
