# Loopback gRPC Default Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the frontend use the verified loopback TCP gRPC endpoint by default, while retaining an explicitly configured Named Pipe endpoint.

**Architecture:** The Python backend already binds to `127.0.0.1:50051`. `GrpcService` will default to that address when `FACEVAULT_GRPC_ENDPOINT` is unset. The existing `npipe://` branch remains unchanged, so deployments may opt in after its proxy is repaired.

**Tech Stack:** .NET 8, Grpc.Net.Client, xUnit, FluentAssertions.

## Global Constraints

- The default endpoint must be loopback-only: `http://127.0.0.1:50051`.
- `FACEVAULT_GRPC_ENDPOINT` remains the explicit override mechanism.
- Do not change backend binding or remove Named Pipe support.

---

### Task 1: Make the default endpoint testable and switch it to loopback TCP

**Files:**
- Modify: `frontend/Services/GrpcService.cs:18-43`
- Modify: `frontend.tests/FaceVault.Tests.csproj`
- Modify: `frontend.tests/Services/GrpcServiceTests.cs`

**Interfaces:**
- Produces: `GrpcService.DefaultEndpoint`, a public constant used when no environment override exists.
- Consumes: `FACEVAULT_GRPC_ENDPOINT` when explicitly set.

- [ ] **Step 1: Write the failing test**

```csharp
[Fact]
public void DefaultEndpoint_UsesLoopbackTcp()
{
    GrpcService.DefaultEndpoint.Should().Be("http://127.0.0.1:50051");
}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter FullyQualifiedName~DefaultEndpoint_UsesLoopbackTcp`

Expected: FAIL because `GrpcService.DefaultEndpoint` does not exist.

- [ ] **Step 3: Write minimal implementation**

```csharp
public const string DefaultEndpoint = "http://127.0.0.1:50051";
var endpoint = Environment.GetEnvironmentVariable("FACEVAULT_GRPC_ENDPOINT") ?? DefaultEndpoint;
```

Add `GrpcService.cs` as a linked compile item in the test project.

- [ ] **Step 4: Run test to verify it passes**

Run: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter FullyQualifiedName~DefaultEndpoint_UsesLoopbackTcp`

Expected: PASS.

- [ ] **Step 5: Verify the build and the original failure path**

Run: `dotnet build frontend/FaceVault.csproj -c Release -p:Platform=x64` and call `GetPersons` through loopback TCP against a temporary backend.

Expected: build succeeds; `GetPersons` returns the known person count without `FRAME_SIZE_ERROR`.

