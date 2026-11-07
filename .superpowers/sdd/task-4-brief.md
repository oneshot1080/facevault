### Task 4: Make ScanPage a lifecycle-safe projection of the session

**Files:**
- Modify: `frontend/Views/ScanPage.xaml.cs`
- Create: `frontend/Services/ScanPageStateMapper.cs`
- Create: `frontend.tests/Services/ScanPageStateMapperTests.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`

**Interfaces:**
- Consumes: `App.ScanSession`, `ScanSessionSnapshot`, `ScanProgressPresenter.FormatSummary`.
- Produces: page behavior where navigation only attaches/detaches presentation; scan ownership remains in the coordinator.

- [ ] **Step 1: Run exact GitNexus impact analysis**

Run upstream impact for `ScanPage`, `StartScanButton_Click`, `CancelScanButton_Click`, and `AppendLog` before editing. Current refreshed index reports LOW, but use the new result as authoritative.

- [ ] **Step 2: Write failing state-mapping tests**

Create a UI-neutral view model record and mapper:

```csharp
[Fact]
public void Map_RunningSnapshot_EnablesCancelAndRestoresProgress()
{
    var snapshot = new ScanSessionSnapshot(
        true, false, @"C:\photos", "Scanning...",
        new ProgressUpdate { Total = 10, Processed = 4, CurrentFile = "four.jpg" },
        "line one");

    var view = ScanPageStateMapper.Map(snapshot);

    view.Path.Should().Be(@"C:\photos");
    view.StartEnabled.Should().BeFalse();
    view.CancelEnabled.Should().BeTrue();
    view.ProgressMaximum.Should().Be(10);
    view.ProgressValue.Should().Be(4);
    view.PercentText.Should().Be("40%");
    view.CurrentFileText.Should().Be("Current File: four.jpg");
    view.LogText.Should().Be("line one");
}

[Fact]
public void Map_CancellingSnapshot_DisablesBothCommands()
{
    var snapshot = new ScanSessionSnapshot(true, true, @"C:\photos", "Cancelling...", null, "");
    var view = ScanPageStateMapper.Map(snapshot);
    view.StartEnabled.Should().BeFalse();
    view.CancelEnabled.Should().BeFalse();
}
```

- [ ] **Step 3: Run mapper tests and confirm RED**

Expected: FAIL because `ScanPageStateMapper` does not exist.

- [ ] **Step 4: Implement the mapper**

Create `ScanPageViewState` and `ScanPageStateMapper.Map(ScanSessionSnapshot)` returning all values needed by existing controls: path, status, start/cancel enabled, maximum/value, percentage, current file, formatted summary, and log text. For no progress use maximum/value `0`, percent `0%`, empty current file, and the existing zero-counter summary.

- [ ] **Step 5: Refactor ScanPage ownership**

In `ScanPage`:

- Replace `_grpcService`, `_progressPresenter`, and `_isScanRunning` with `private IScanSessionCoordinator Session => App.ScanSession;`.
- In the constructor, attach `Loaded` and `Unloaded` handlers.
- `Loaded`: subscribe to `Session.StateChanged`, then call `Render(Session.Current)` immediately.
- `Unloaded`: unsubscribe only; do not cancel and do not alter session state.
- State-change handler: use `DispatcherQueue.TryEnqueue(() => Render(snapshot))` so coordinator events never mutate detached controls directly.
- `Render`: map the snapshot and assign all existing controls from `ScanPageViewState`.
- Start click: validate the textbox, then call `_ = Session.StartAsync(path)`; coordinator publishes the running state.
- Cancel click: `await Session.CancelAsync()`; do not gate on page-local booleans.
- Remove page-local completion notification; coordinator owns it so completion works while another tab is visible.

- [ ] **Step 6: Run mapper and coordinator tests**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --filter "ScanPageStateMapperTests|ScanSessionCoordinatorTests" --no-restore
```

Expected: all selected tests pass.

- [ ] **Step 7: Build the WinUI application**

Run:

```powershell
dotnet build frontend/FaceVault.csproj -c Release -p:Platform=x64 --no-restore
```

Expected: build succeeds with zero errors; existing unrelated warnings may remain documented.

- [ ] **Step 8: Review and commit**

Run staged GitNexus `detect_changes`, then:

```powershell
git add frontend/Views/ScanPage.xaml.cs frontend/Services/ScanPageStateMapper.cs frontend.tests/Services/ScanPageStateMapperTests.cs frontend.tests/FaceVault.Tests.csproj
git commit -m "fix: preserve scan state across navigation"
```

---

