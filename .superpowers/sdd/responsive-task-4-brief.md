### Task 4: Remove WinUI context capture from stream consumption

**Files:**
- Modify: `frontend/Services/GrpcService.cs`
- Modify: `frontend/Services/ScanSessionCoordinator.cs`
- Modify: `frontend.tests/Services/ScanSessionCoordinatorTests.cs`

**Interfaces:**
- Consumes: existing `IGrpcService.IngestPhotosAsync(List<string>)` contract.
- Produces: context-free gRPC stream reads and context-free coordinator enumeration without changing public method signatures.

- [ ] **Step 1: Run exact upstream impact**

Run upstream impact for `GrpcService.IngestPhotosAsync`, `ScanSessionCoordinator.RunScanAsync`, and `IGrpcService.IngestPhotosAsync`. Stop on HIGH or CRITICAL.

- [ ] **Step 2: Add synchronization-context regression test**

Create a test-only `CountingSynchronizationContext` whose `Post` increments a counter and schedules work on the thread pool. For this test, configure NSubstitute with a context-free iterator so the fake itself cannot create a false positive:

```csharp
private static async IAsyncEnumerable<ProgressUpdate> ReadUpdatesWithoutContext(
    ChannelReader<ProgressUpdate> reader)
{
    await foreach (var update in reader.ReadAllAsync().ConfigureAwait(false))
        yield return update;
}
```

Set the counting context before `StartAsync`, emit a progress update from a thread-pool task, complete the stream, await the scan, restore the original context in `finally`, and assert coordinator stream processing did not require posts back to that context.

The test must use a timeout:

```csharp
await running.WaitAsync(TimeSpan.FromSeconds(2));
context.PostCount.Should().Be(0);
```

- [ ] **Step 3: Run the test and confirm RED**

Run the single synchronization-context test. Expected: it reports one or more context posts with the current captured-await implementation.

- [ ] **Step 4: Configure stream awaits not to capture context**

In `GrpcService.IngestPhotosAsync`, change the read loop to:

```csharp
while (await call.ResponseStream.MoveNext(default).ConfigureAwait(false))
    yield return call.ResponseStream.Current;
```

In `ScanSessionCoordinator.RunScanAsync`, enumerate with:

```csharp
await foreach (var update in _grpc
    .IngestPhotosAsync(new List<string> { path })
    .ConfigureAwait(false))
```

All UI access remains outside these service classes.

- [ ] **Step 5: Run context and coordinator tests GREEN**

Run the synchronization-context test, then all `ScanSessionCoordinatorTests`. Expected: zero failures and no timeout.

- [ ] **Step 6: Commit context-free streaming**

Run staged GitNexus `detect_changes`, then:

```powershell
git add frontend/Services/GrpcService.cs frontend/Services/ScanSessionCoordinator.cs frontend.tests/Services/ScanSessionCoordinatorTests.cs
git commit -m "fix: process scan stream outside UI context"
```

---

