### Task 5: Avoid redundant dispatcher enqueues in ScanPage

**Files:**
- Modify: `frontend/Views/ScanPage.xaml.cs`
- Create: `frontend/Services/ScanPageDispatchPolicy.cs`
- Create: `frontend.tests/Services/ScanPageDispatchPolicyTests.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`

**Interfaces:**
- Produces: pure `ScanPageDispatchPolicy.ShouldEnqueue(bool hasThreadAccess)` for testable dispatch choice.
- Consumed by: `ScanPage.Session_StateChanged`.

- [ ] **Step 1: Run exact upstream impact**

Run upstream impact for `ScanPage`, `Session_StateChanged`, and `Render`. Stop on HIGH or CRITICAL.

- [ ] **Step 2: Write the dispatch policy tests RED**

```csharp
[Theory]
[InlineData(true, false)]
[InlineData(false, true)]
public void ShouldEnqueue_DependsOnUiThreadAccess(bool hasAccess, bool expected)
{
    ScanPageDispatchPolicy.ShouldEnqueue(hasAccess).Should().Be(expected);
}
```

Run filtered tests. Expected: compile failure because `ScanPageDispatchPolicy` does not exist.

- [ ] **Step 3: Implement the policy and page handler**

Create:

```csharp
namespace FaceVault.Services;

public static class ScanPageDispatchPolicy
{
    public static bool ShouldEnqueue(bool hasThreadAccess) => !hasThreadAccess;
}
```

Update the handler:

```csharp
private void Session_StateChanged(object? sender, ScanSessionSnapshot snapshot)
{
    if (!ScanPageDispatchPolicy.ShouldEnqueue(DispatcherQueue.HasThreadAccess))
    {
        Render(snapshot);
        return;
    }

    _ = DispatcherQueue.TryEnqueue(() => Render(snapshot));
}
```

Link the policy into the test project.

- [ ] **Step 4: Run policy and coordinator tests GREEN**

Run filtered policy/coordinator tests. Expected: all pass.

- [ ] **Step 5: Build WinUI Release**

```powershell
dotnet build frontend/FaceVault.csproj -c Release -p:Platform=x64 --no-restore
```

Expected: zero errors; document existing unrelated warnings.

- [ ] **Step 6: Commit dispatch correction**

Run staged GitNexus `detect_changes`, then:

```powershell
git add frontend/Views/ScanPage.xaml.cs frontend/Services/ScanPageDispatchPolicy.cs frontend.tests/Services/ScanPageDispatchPolicyTests.cs frontend.tests/FaceVault.Tests.csproj
git commit -m "fix: avoid redundant scan page dispatches"
```

---

