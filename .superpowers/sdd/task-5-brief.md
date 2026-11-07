### Task 5: Verify navigation, cancellation, and completion end to end

**Files:**
- Modify only in-scope files from Tasks 1-4 if verification exposes a defect.

**Interfaces:**
- Verifies: `ScanPage -> App.ScanSession -> ScanSessionCoordinator -> IGrpcService -> backend StopScan`.

- [ ] **Step 1: Run the complete frontend test suite**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore
```

Expected: zero failed tests.

- [ ] **Step 2: Run the Release build**

Run:

```powershell
dotnet build frontend/FaceVault.csproj -c Release -p:Platform=x64 --no-restore
```

Expected: zero build errors.

- [ ] **Step 3: Manually verify navigation persistence**

Use a folder large enough that scanning remains active for at least 20 seconds:

1. Open Scan, select the folder, and start.
2. Record processed count and current file.
3. Navigate to Dashboard for five seconds.
4. Return to Scan.

Expected: path and log remain; processed count is equal to or greater than the recorded value; progress continues; Start is disabled; Cancel is enabled.

- [ ] **Step 4: Manually verify cancellation after navigation**

1. Start another scan.
2. Navigate away and return.
3. Press Cancel.

Expected: status immediately becomes `Cancelling...`; both action buttons are disabled; after current inference completes, status becomes `Cancelled`; Start becomes enabled; no subsequent file begins.

- [ ] **Step 5: Manually verify background completion notification**

1. Start a scan and navigate to Dashboard before it finishes.
2. Wait for completion without returning to Scan.
3. Open Persons, Staging, History, and Dashboard.

Expected: completion notification fires once and data-backed pages refresh; returning to Scan shows the terminal counters and complete log.

- [ ] **Step 6: Run final GitNexus regression review**

Run:

```text
detect_changes({scope: "compare", base_ref: "master"})
```

Expected: affected scope is limited to application startup, scan session services, ScanPage projection, and related tests. Investigate unrelated processes before handoff.

---

## Self-Review Record

- Spec coverage: navigation persistence, late-page restoration, cancel after navigation, one active stream, background completion, bounded logs, UI-thread rendering, tests, build, and manual acceptance all map to explicit tasks.
- Placeholder scan: no TBD/TODO/“implement later” placeholders remain.
- Type consistency: `ScanSessionSnapshot`, `IScanSessionCoordinator`, `ScanSessionCoordinator`, `ScanSessionRegistration`, and `ScanPageStateMapper` use the same names and signatures across tasks.
- Scope check: backend/protobuf recovery after frontend restart is explicitly excluded; the plan solves only state loss caused by WinUI page recreation.
