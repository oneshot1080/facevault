### Task 3: Register one coordinator for the application lifetime

**Files:**
- Modify: `frontend/App.xaml.cs`
- Create: `frontend.tests/Services/ScanSessionRegistrationTests.cs`

**Interfaces:**
- Consumes: `ScanSessionCoordinator(new GrpcService(), AppDataChangeNotifier.PublishScanCompleted)`.
- Produces: `App.ScanSession` available to every `ScanPage` instance.

- [ ] **Step 1: Run GitNexus impact analysis**

Run upstream impact for class `App`, method `OnLaunched`, and `AppDataChangeNotifier.PublishScanCompleted`. Warn before any HIGH/CRITICAL edit.

- [ ] **Step 2: Add a failing registration policy test**

Because WinUI `Application` is not constructed in the unit-test host, extract registration into a UI-neutral factory:

```csharp
[Fact]
public void CreateScanSession_ReturnsSingleCoordinatorInstancePerCallSite()
{
    var grpc = Substitute.For<IGrpcService>();
    var completed = 0;

    var session = ScanSessionRegistration.Create(grpc, () => completed++);

    session.Should().BeOfType<ScanSessionCoordinator>();
    session.Current.Should().Be(ScanSessionSnapshot.Idle);
}
```

Create `frontend/Services/ScanSessionRegistration.cs` with:

```csharp
public static IScanSessionCoordinator Create(IGrpcService grpc, Action completed) =>
    new ScanSessionCoordinator(grpc, completed);
```

Link it in the test project.

- [ ] **Step 3: Run the registration test and confirm RED**

Expected: FAIL because `ScanSessionRegistration` does not exist.

- [ ] **Step 4: Implement registration and expose the singleton**

In `App` add:

```csharp
public static IScanSessionCoordinator ScanSession { get; private set; } = null!;
```

At the beginning of `OnLaunched`, after backend readiness and before constructing `MainWindow`, assign exactly once:

```csharp
ScanSession = ScanSessionRegistration.Create(
    new GrpcService(),
    AppDataChangeNotifier.PublishScanCompleted);
```

Do not recreate the coordinator during heartbeat recovery; backend restart handling remains separate. If a later change must reconcile a restarted backend, it belongs to a new recovery feature.

- [ ] **Step 5: Run registration and coordinator tests**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --filter "ScanSessionRegistrationTests|ScanSessionCoordinatorTests" --no-restore
```

Expected: all selected tests pass.

- [ ] **Step 6: Review and commit**

Run staged GitNexus `detect_changes`, then:

```powershell
git add frontend/App.xaml.cs frontend/Services/ScanSessionRegistration.cs frontend.tests/Services/ScanSessionRegistrationTests.cs frontend.tests/FaceVault.Tests.csproj
git commit -m "feat: register application scan session"
```

---

