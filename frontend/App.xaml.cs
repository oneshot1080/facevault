// FaceVault/App.xaml.cs
using Microsoft.UI.Xaml;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Windowing;
using System.Diagnostics;
using System;
using System.Net.Http;
using System.Threading;
using System.Threading.Tasks;
using FaceVault.Services;

namespace FaceVault
{
    public partial class App : Application
    {
        public static Window? MainWindow { get; private set; }
        public static IScanSessionCoordinator ScanSession { get; private set; } = null!;
        public static IBackendClient BackendClient { get; private set; } = null!;
        private static readonly HttpClient _httpClient = new HttpClient();

        private Window? m_window;
        private Process? _backendProcess;
        private DispatcherQueueTimer? _heartbeatTimer;
        private readonly BackendRestartPolicy _restartPolicy = new();
        private readonly BackendStartupCoordinator _startupCoordinator = new();
        private AppWindow? _appWindow;
        private bool _shutdownInProgress;
        private bool _shutdownComplete;

        [System.Runtime.InteropServices.DllImport("user32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        private static extern int MessageBox(IntPtr hWnd, string text, string caption, uint type);

        [System.Runtime.InteropServices.DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [System.Runtime.InteropServices.DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);

        public App()
        {
            var logPath = System.IO.Path.Combine(System.AppDomain.CurrentDomain.BaseDirectory, "frontend_startup.log");
            AppDomain.CurrentDomain.UnhandledException += (s, e) =>
            {
                System.IO.File.AppendAllText(logPath, $"[FATAL] AppDomain UnhandledException: {e.ExceptionObject}\n");
            };
            TaskScheduler.UnobservedTaskException += (s, e) =>
            {
                System.IO.File.AppendAllText(logPath, $"[ERROR] TaskScheduler UnobservedTaskException: {e.Exception}\n");
            };

            this.InitializeComponent();
            this.UnhandledException += App_UnhandledException;
        }

        private async void App_UnhandledException(object sender, Microsoft.UI.Xaml.UnhandledExceptionEventArgs e)
        {
            var logPath = System.IO.Path.Combine(System.AppDomain.CurrentDomain.BaseDirectory, "frontend_startup.log");
            System.IO.File.AppendAllText(logPath, $"[ERROR] Xaml UnhandledException: {e.Exception}\n");
            e.Handled = true;
            try
            {
                var root = MainWindow?.Content as FrameworkElement;
                if (root?.XamlRoot != null)
                {
                    var dialog = new Microsoft.UI.Xaml.Controls.ContentDialog
                    {
                        Title = "FaceVault encountered an error",
                        Content = $"An unexpected error occurred. The backend will be restarted.\n\n{e.Exception?.Message}",
                        CloseButtonText = "Close",
                        XamlRoot = root.XamlRoot
                    };
                    await dialog.ShowAsync();
                }
            }
            catch { }
            finally { _ = RestartBackendIfAllowedAsync(); }
        }

        protected override async void OnLaunched(LaunchActivatedEventArgs args)
        {
            var logPath = System.IO.Path.Combine(System.AppDomain.CurrentDomain.BaseDirectory, "frontend_startup.log");
            System.IO.File.AppendAllText(logPath, $"OnLaunched called at {DateTime.Now:O}\n");
            var mainInstance = Microsoft.Windows.AppLifecycle.AppInstance.FindOrRegisterForKey("FaceVault");
            System.IO.File.AppendAllText(logPath, $"mainInstance.IsCurrent: {mainInstance.IsCurrent}\n");
            if (!mainInstance.IsCurrent)
            {
                System.IO.File.AppendAllText(logPath, "Redirecting activation to existing instance and exiting.\n");
                await mainInstance.RedirectActivationToAsync(Microsoft.Windows.AppLifecycle.AppInstance.GetCurrent().GetActivatedEventArgs());
                Exit();
                return;
            }

            var ready = await EnsureBackendReadyAsync();
            System.IO.File.AppendAllText(logPath, $"EnsureBackendReadyAsync returned: {ready}\n");
            if (!ready)
            {
                await ShowStartupFailureDialogAsync();
                Exit();
                return;
            }

            try
            {
                ScanSession ??= ScanSessionRegistration.Create(
                    BackendClient,
                    AppDataChangeNotifier.PublishScanCompleted);
                System.IO.File.AppendAllText(logPath, "Creating MainWindow...\n");
                m_window = new MainWindow();
                MainWindow = m_window;
                _appWindow = m_window.AppWindow;
                _appWindow.Closing += AppWindow_Closing;

                var hWnd = WinRT.Interop.WindowNative.GetWindowHandle(m_window);
                System.IO.File.AppendAllText(logPath, $"MainWindow HWND: 0x{hWnd.ToInt64():X}\n");

                if (_appWindow != null)
                {
                    _appWindow.Resize(new Windows.Graphics.SizeInt32(1280, 800));
                    _appWindow.Show(true);
                }

                StartHeartbeat();
                System.IO.File.AppendAllText(logPath, "Activating MainWindow...\n");
                m_window.Activate();

                if (hWnd != IntPtr.Zero)
                {
                    ShowWindow(hWnd, 9 /* SW_RESTORE */);
                    SetForegroundWindow(hWnd);
                }

                System.IO.File.AppendAllText(logPath, $"MainWindow activated. IsVisible={_appWindow?.IsVisible}, Size={_appWindow?.Size.Width}x{_appWindow?.Size.Height}\n");
            }
            catch (Exception ex)
            {
                System.IO.File.AppendAllText(logPath, $"[ERROR] Failed during MainWindow creation/activation: {ex}\n");
                throw;
            }
        }

        private static Task ShowStartupFailureDialogAsync()
        {
            try
            {
                MessageBox(
                    IntPtr.Zero,
                    "FaceVault could not start or connect to the local backend service.\n\n" +
                    "Please verify your Python environment or check 'frontend_startup.log' for details.\n\n" +
                    "The application will now exit.",
                    "FaceVault - Startup Error",
                    0x10 /* MB_ICONERROR */);
            }
            catch { }
            return Task.CompletedTask;
        }

        private void StartHeartbeat()
        {
            _heartbeatTimer = DispatcherQueue.GetForCurrentThread().CreateTimer();
            _heartbeatTimer.Interval = TimeSpan.FromSeconds(8);
            _heartbeatTimer.Tick += async (_, _) => await CheckBackendAsync();
            _heartbeatTimer.Start();
        }

        private static bool IsHealthy(HealthResponse? health) =>
            health != null && (string.Equals(health.Status, "ok", StringComparison.OrdinalIgnoreCase) ||
                               string.Equals(health.Status, "healthy", StringComparison.OrdinalIgnoreCase));

        private async Task CheckBackendAsync()
        {
            try
            {
                if (BackendClient == null)
                    throw new InvalidOperationException("BackendClient is not initialized.");

                var ping = BackendClient.PingAsync();
                if (await Task.WhenAny(ping, Task.Delay(TimeSpan.FromSeconds(3))) != ping)
                    throw new TimeoutException("Backend heartbeat timed out");
                var health = await ping;
                if (!IsHealthy(health))
                    throw new InvalidOperationException("Backend heartbeat returned non-healthy status.");

                _restartPolicy.RecordHeartbeatSuccess();
            }
            catch
            {
                _ = RestartBackendIfAllowedAsync();
            }
        }

        private async Task RestartBackendIfAllowedAsync()
        {
            if (!_restartPolicy.TryAcquireRestart())
                return;

            try
            {
                if (_backendProcess != null && !_backendProcess.HasExited)
                {
                    _backendProcess.Kill(entireProcessTree: true);
                    await _backendProcess.WaitForExitAsync();
                }
            }
            catch { }
            finally
            {
                _backendProcess = null;
            }

            var ready = await EnsureBackendReadyAsync();
            if (ready && ScanSession != null)
            {
                ScanSession = ScanSessionRegistration.Create(
                    BackendClient,
                    AppDataChangeNotifier.PublishScanCompleted);
            }
        }

        private async Task<bool> EnsureBackendReadyAsync()
        {
            return await _startupCoordinator.EnsureReadyAsync(
                PingBackendAsync,
                StartBackendAsync);
        }

        private static async Task<bool> PingBackendAsync()
        {
            if (BackendClient == null)
                return false;

            try
            {
                var ping = BackendClient.PingAsync();
                if (await Task.WhenAny(ping, Task.Delay(TimeSpan.FromSeconds(2))) != ping)
                    return false;
                var health = await ping;
                return IsHealthy(health);
            }
            catch
            {
                return false;
            }
        }

        private void StartBackend()
        {
            StartBackendAsync().GetAwaiter().GetResult();
        }

        private async Task StartBackendAsync()
        {
            var logPath = System.IO.Path.Combine(System.AppDomain.CurrentDomain.BaseDirectory, "frontend_startup.log");
            try
            {
                var token = BackendStartupCoordinator.GenerateLaunchToken();
                var startInfo = BackendStartupCoordinator.CreateProcessStartInfo(
                    token: token,
                    parentPid: Environment.ProcessId);

                System.IO.File.AppendAllText(logPath, $"Starting backend...\nPython: {startInfo.FileName}\nWorking Dir: {startInfo.WorkingDirectory}\nParent PID: {Environment.ProcessId}\n");

                _backendProcess = Process.Start(startInfo);
                if (_backendProcess == null)
                {
                    System.IO.File.AppendAllText(logPath, "Process.Start returned null\n");
                    throw new InvalidOperationException("Failed to start backend process.");
                }

                System.IO.File.AppendAllText(logPath, $"Backend started with PID: {_backendProcess.Id}\nWaiting for readiness on stdout...\n");

                using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(60));
                var port = await BackendStartupCoordinator.ReadReadinessPortAsync(_backendProcess.StandardOutput, cts.Token);
                System.IO.File.AppendAllText(logPath, $"Backend ready on port: {port}\n");

                var baseUri = new Uri($"http://127.0.0.1:{port}/");
                BackendClient = new HttpBackendClient(_httpClient, baseUri, token);

                var health = await BackendClient.PingAsync();
                System.IO.File.AppendAllText(logPath, $"Initial ping result: {health?.Status}\n");
                if (!IsHealthy(health))
                {
                    throw new InvalidOperationException("Backend reported readiness but health ping was not acknowledged.");
                }
            }
            catch (System.Exception ex)
            {
                System.IO.File.AppendAllText(logPath, "Failed to start backend: " + ex.ToString() + "\n");
                throw;
            }
        }

        private void AppWindow_Closing(AppWindow sender, AppWindowClosingEventArgs args)
        {
            if (_shutdownComplete)
                return;

            args.Cancel = true;
            if (_shutdownInProgress)
                return;

            _shutdownInProgress = true;
            _ = ShutdownBackendAndCloseAsync();
        }

        private async Task ShutdownBackendAndCloseAsync()
        {
            try
            {
                _heartbeatTimer?.Stop();
                if (_backendProcess != null && !_backendProcess.HasExited)
                {
                    var deadline = DateTime.UtcNow.Add(BackendLifecyclePolicy.ShutdownGracePeriod);
                    try
                    {
                        if (BackendClient != null)
                        {
                            var shutdown = BackendClient.ShutdownAsync();
                            await Task.WhenAny(shutdown, Task.Delay(Remaining(deadline)));
                        }
                    }
                    catch { }

                    if (!_backendProcess.HasExited)
                    {
                        var exited = _backendProcess.WaitForExitAsync();
                        await Task.WhenAny(exited, Task.Delay(Remaining(deadline)));
                    }

                    if (!_backendProcess.HasExited)
                        _backendProcess.Kill(entireProcessTree: true);
                }
            }
            catch { }
            finally
            {
                try
                {
                    _httpClient.Dispose();
                }
                catch { }
                _shutdownComplete = true;
                _shutdownInProgress = false;
                m_window?.Close();
            }
        }

        private static TimeSpan Remaining(DateTime deadline)
        {
            var remaining = deadline - DateTime.UtcNow;
            return remaining > TimeSpan.Zero ? remaining : TimeSpan.Zero;
        }
    }
}
