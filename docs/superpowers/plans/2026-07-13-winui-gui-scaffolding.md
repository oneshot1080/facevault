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
- Create: `OfflineFaceManager/Views/DashboardPage.xaml`
- Create: `OfflineFaceManager/Views/DashboardPage.xaml.cs`
- Create: `OfflineFaceManager/Views/StagingPage.xaml`
- Create: `OfflineFaceManager/Views/StagingPage.xaml.cs`

- [x] **Step 1: Create App.xaml markup and codebehind**

Create `OfflineFaceManager/App.xaml`:
```xml
<!-- OfflineFaceManager/App.xaml -->
<Application
    x:Class="OfflineFaceManager.App"
    xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">
    <Application.Resources>
        <ResourceDictionary>
            <ResourceDictionary.MergedDictionaries>
                <XamlControlsResources xmlns="using:Microsoft.UI.Xaml.Controls" />
            </ResourceDictionary.MergedDictionaries>
        </ResourceDictionary>
    </Application.Resources>
</Application>
```

Create `OfflineFaceManager/App.xaml.cs`:
```csharp
// OfflineFaceManager/App.xaml.cs
using Microsoft.UI.Xaml;

namespace OfflineFaceManager
{
    public partial class App : Application
    {
        private Window? m_window;

        public App()
        {
            this.InitializeComponent();
        }

        protected override void OnLaunched(LaunchActivatedEventArgs args)
        {
            m_window = new MainWindow();
            m_window.Activate();
        }
    }
}
```

- [x] **Step 2: Create MainWindow layout and navigation handler**

Create `OfflineFaceManager/MainWindow.xaml`:
```xml
<!-- OfflineFaceManager/MainWindow.xaml -->
<Window
    x:Class="OfflineFaceManager.MainWindow"
    xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
    Title="FaceVault Offline Manager">

    <Grid Background="#0B0F19">
        <NavigationView x:Name="NavView" PaneDisplayMode="Left" SelectedItem="{x:Bind NavView.MenuItems[0]}">
            <NavigationView.MenuItems>
                <NavigationViewItem Content="Dashboard" Tag="Dashboard" Icon="Home" />
                <NavigationViewItem Content="Staging Area" Tag="Staging" Icon="People" />
            </NavigationView.MenuItems>
            <Frame x:Name="ContentFrame" Margin="12"/>
        </NavigationView>
    </Grid>
</Window>
```

Create `OfflineFaceManager/MainWindow.xaml.cs`:
```csharp
// OfflineFaceManager/MainWindow.xaml.cs
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using OfflineFaceManager.Views;

namespace OfflineFaceManager
{
    public partial class MainWindow : Window
    {
        public MainWindow()
        {
            this.InitializeComponent();
            NavView.SelectionChanged += NavView_SelectionChanged;
            ContentFrame.Navigate(typeof(DashboardPage));
        }

        private void NavView_SelectionChanged(NavigationView sender, NavigationViewSelectionChangedEventArgs args)
        {
            if (args.SelectedItemContainer is NavigationViewItem item)
            {
                switch (item.Tag.ToString())
                {
                    case "Dashboard":
                        ContentFrame.Navigate(typeof(DashboardPage));
                        break;
                    case "Staging":
                        ContentFrame.Navigate(typeof(StagingPage));
                        break;
                }
            }
        }
    }
}
```

- [x] **Step 3: Scaffold Dashboard and Staging views**

Create `OfflineFaceManager/Views/DashboardPage.xaml`:
```xml
<!-- OfflineFaceManager/Views/DashboardPage.xaml -->
<Page
    x:Class="OfflineFaceManager.Views.DashboardPage"
    xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">

    <StackPanel Spacing="20" Margin="24">
        <TextBlock Text="Dashboard Overview" Style="{ThemeResource TitleTextBlockStyle}" Foreground="#F9FAFB"/>
        <Grid ColumnSpacing="20">
            <Grid.ColumnDefinitions>
                <ColumnDefinition Width="*"/>
                <ColumnDefinition Width="*"/>
            </Grid.ColumnDefinitions>
            
            <Border Grid.Column="0" Background="#111827" BorderBrush="#1F2937" BorderThickness="1" CornerRadius="8" Padding="20">
                <StackPanel>
                    <TextBlock Text="Total Photos" Foreground="#9CA3AF"/>
                    <TextBlock Text="14,204" Style="{ThemeResource HeaderTextBlockStyle}" Foreground="#06B6D4" FontWeight="Bold"/>
                </StackPanel>
            </Border>

            <Border Grid.Column="1" Background="#111827" BorderBrush="#1F2937" BorderThickness="1" CornerRadius="8" Padding="20">
                <StackPanel>
                    <TextBlock Text="Identities Created" Foreground="#9CA3AF"/>
                    <TextBlock Text="214" Style="{ThemeResource HeaderTextBlockStyle}" Foreground="#8B5CF6" FontWeight="Bold"/>
                </StackPanel>
            </Border>
        </Grid>
    </StackPanel>
</Page>
```

Create `OfflineFaceManager/Views/DashboardPage.xaml.cs`:
```csharp
// OfflineFaceManager/Views/DashboardPage.xaml.cs
using Microsoft.UI.Xaml.Controls;

namespace OfflineFaceManager.Views
{
    public partial class DashboardPage : Page
    {
        public DashboardPage()
        {
            this.InitializeComponent();
        }
    }
}
```

Create `OfflineFaceManager/Views/StagingPage.xaml`:
```xml
<!-- OfflineFaceManager/Views/StagingPage.xaml -->
<Page
    x:Class="OfflineFaceManager.Views.StagingPage"
    xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">

    <StackPanel Spacing="20" Margin="24">
        <TextBlock Text="Staging Area Review" Style="{ThemeResource TitleTextBlockStyle}" Foreground="#F9FAFB"/>
        <TextBlock Text="Uncertain face classifications requiring manual action." Foreground="#9CA3AF"/>
    </StackPanel>
</Page>
```

Create `OfflineFaceManager/Views/StagingPage.xaml.cs`:
```csharp
// OfflineFaceManager/Views/StagingPage.xaml.cs
using Microsoft.UI.Xaml.Controls;

namespace OfflineFaceManager.Views
{
    public partial class StagingPage : Page
    {
        public StagingPage()
        {
            this.InitializeComponent();
        }
    }
}
```

- [x] **Step 4: Update Program entrypoint or remove Program.cs**

Since WinUI 3 handles entry point generation automatically through MSIX, delete `OfflineFaceManager/Program.cs` to prevent conflicting `Main` declarations.

Run: `Remove-Item OfflineFaceManager/Program.cs`

- [x] **Step 5: Compile WinUI Application**

Run: `dotnet build OfflineFaceManager/OfflineFaceManager.csproj`
Expected: SUCCESS

- [x] **Step 6: Commit**

```bash
git add OfflineFaceManager/
git commit -m "feat: scaffold WinUI 3 Navigation shell with Dashboard & Staging Pages"
```
