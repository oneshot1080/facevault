# FaceVault WinUI 3 GUI Scaffolding Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Transform the console test project `OfflineFaceManager` into a fully functional WinUI 3 Desktop Application with MVVM architecture, navigation view, and gRPC client service.

**Architecture:** Update target framework to Windows-specific SDK. Implement a gRPC wrapper service to fetch dashboard data and staging items. Scaffold a layout with navigation hosting a Dashboard view and a Staging Area view.

**Tech Stack:** C# .NET, WinUI 3 (Windows App SDK), MVVM CommunityToolkit, gRPC.NET.

---

### Task 1: Convert Project to WinUI 3 Windows App

**Files:**
- Modify: `OfflineFaceManager/OfflineFaceManager.csproj`

- [x] **Step 1: Update the project properties in csproj**

Modify `OfflineFaceManager/OfflineFaceManager.csproj` to target `net8.0-windows10.0.19041.0`, enable WinUI, and add the Windows App SDK package.

```xml
<!-- OfflineFaceManager/OfflineFaceManager.csproj -->
<Project Sdk="Microsoft.NET.Sdk">

  <PropertyGroup>
    <OutputType>WinExe</OutputType>
    <TargetFramework>net8.0-windows10.0.19041.0</TargetFramework>
    <TargetPlatformMinVersion>10.0.17763.0</TargetPlatformMinVersion>
    <Platforms>x86;x64;ARM64</Platforms>
    <RuntimeIdentifiers>win-x86;win-x64;win-arm64</RuntimeIdentifiers>
    <UseWinUI>true</UseWinUI>
    <ImplicitUsings>enable</ImplicitUsings>
    <Nullable>enable</Nullable>
    <PublishProfile>win-x64</PublishProfile>
  </PropertyGroup>

  <ItemGroup>
    <PackageReference Include="Microsoft.WindowsAppSDK" Version="1.5.240311000" />
    <PackageReference Include="Google.Protobuf" Version="3.35.1" />
    <PackageReference Include="Grpc.Net.Client" Version="2.80.0" />
    <PackageReference Include="Grpc.Tools" Version="2.82.0">
      <IncludeAssets>runtime; build; native; contentfiles; analyzers; buildtransitive</IncludeAssets>
      <PrivateAssets>all</PrivateAssets>
    </PackageReference>
    <PackageReference Include="CommunityToolkit.Mvvm" Version="8.2.2" />
  </ItemGroup>

  <ItemGroup>
    <Protobuf Include="..\facevault\service\photomgmt.proto" GrpcServices="Client" Link="Protos\photomgmt.proto" />
  </ItemGroup>

</Project>
```

- [x] **Step 2: Verify project builds after conversion**

Run: `dotnet build OfflineFaceManager/OfflineFaceManager.csproj`
Expected: SUCCESS

---

### Task 2: Implement MVVM gRPC Client Service

**Files:**
- Create: `OfflineFaceManager/Services/IGrpcService.cs`
- Create: `OfflineFaceManager/Services/GrpcService.cs`

- [x] **Step 1: Define the IGrpcService interface**

Create `OfflineFaceManager/Services/IGrpcService.cs` declaring methods to interact with Python server.

```csharp
// OfflineFaceManager/Services/IGrpcService.cs
using System.Threading.Tasks;
using System.Collections.Generic;
using OfflineFaceManager.Proto;

namespace OfflineFaceManager.Services
{
    public interface IGrpcService
    {
        Task<Pong> PingAsync();
        Task<DashboardData> GetDashboardAsync();
        IAsyncEnumerable<StagingItem> GetStagingItemsAsync(string filterType);
        Task<ActionResponse> ResolveStagingItemAsync(int stagingId, string resolution);
    }
}
```

- [x] **Step 2: Implement GrpcService class wrapper**

Create `OfflineFaceManager/Services/GrpcService.cs` connecting to `http://localhost:50051`.

```csharp
// OfflineFaceManager/Services/GrpcService.cs
using System;
using System.Threading.Tasks;
using System.Collections.Generic;
using Grpc.Net.Client;
using OfflineFaceManager.Proto;

namespace OfflineFaceManager.Services
{
    public class GrpcService : IGrpcService
    {
        private readonly PhotoManagement.PhotoManagementClient _client;

        public GrpcService()
        {
            var channel = GrpcChannel.ForAddress("http://localhost:50051");
            _client = new PhotoManagement.PhotoManagementClient(channel);
        }

        public async Task<Pong> PingAsync()
        {
            return await _client.PingAsync(new Empty());
        }

        public async Task<DashboardData> GetDashboardAsync()
        {
            return await _client.GetDashboardAsync(new Empty());
        }

        public async IAsyncEnumerable<StagingItem> GetStagingItemsAsync(string filterType)
        {
            var request = new GetStagingRequest { Limit = 50, Offset = 0, FilterType = filterType };
            using var call = _client.GetStagingItems(request);
            while (await call.ResponseStream.MoveNext(default))
            {
                yield return call.ResponseStream.Current;
            }
        }

        public async Task<ActionResponse> ResolveStagingItemAsync(int stagingId, string resolution)
        {
            var request = new ResolveRequest { StagingIds = { stagingId }, Resolution = resolution };
            return await _client.ResolveStagingItemsAsync(request);
        }
    }
}
```

- [x] **Step 3: Compile to verify syntax**

Run: `dotnet build OfflineFaceManager/OfflineFaceManager.csproj`
Expected: SUCCESS

---

### Task 3: Create Main Application and Navigation Layout

**Files:**
- Create: `OfflineFaceManager/App.xaml`
- Create: `OfflineFaceManager/App.xaml.cs`
- Create: `OfflineFaceManager/MainWindow.xaml`
- Create: `OfflineFaceManager/MainWindow.xaml.cs`

- [ ] **Step 1: Implement basic App.xaml and MainWindow.xaml layouts**

Initialize App configuration and display the navigation-based MainWindow for the user.
