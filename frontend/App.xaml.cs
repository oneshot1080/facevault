// FaceVault/App.xaml.cs
using Microsoft.UI.Xaml;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Windowing;
using System.Diagnostics;
using System;
using System.Threading.Tasks;
using FaceVault.Services;

namespace FaceVault
{
    public partial class App : Application
    {
        public static Window? MainWindow { get; private set; }
        public static IScanSessionCoordinator ScanSession { get; private set; } = null!;
        private Window? m_window;
        private Process? _backendProcess;
        private DispatcherQueueTimer? _heartbeatTimer;
        private readonly BackendRestartPolicy _restartPolicy = new();
        private readonly BackendStartupCoordinator _startupCoordinator = new();
        private AppWindow? _appWindow;
        private bool _shutdownInProgress;
        private bool _shutdownComplete;

        public App()
        {
            this.InitializeComponent();
            this.UnhandledException += App_UnhandledException;
        }

        private async void App_UnhandledException(object sender, Microsoft.UI.Xaml.UnhandledExceptionEventArgs e)
        {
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
            await EnsureBackendReadyAsync();
            ScanSession ??= ScanSessionRegistration.Create(
                new HttpBackendClient(),
                AppDataChangeNotifier.PublishScanCompleted);
            m_window = new MainWindow();
            MainWindow = m_window;
            _appWindow = m_window.AppWindow;
            _appWindow.Closing += AppWindow_Closing;
            StartHeartbeat();
            m_window.Activate();
        }

        private void StartHeartbeat()
        {
            _heartbeatTimer = DispatcherQueue.GetForCurrentThread().CreateTimer();
            _heartbeatTimer.Interval = TimeSpan.FromSeconds(8);
            _heartbeatTimer.Tick += async (_, _) => await CheckBackendAsync();
            _heartbeatTimer.Start();
        }

        private async Task CheckBackendAsync()
        {
            try
            {
                var ping = new HttpBackendClient().PingAsync();
                if (await Task.WhenAny(ping, Task.Delay(TimeSpan.FromSeconds(3))) != ping)
                    throw new TimeoutException("Backend heartbeat timed out");
                await ping;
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
                    _backendProcess.Kill();
            }
            catch { }
            await EnsureBackendReadyAsync();
        }

        private async Task<bool> EnsureBackendReadyAsync()
        {
            return await _startupCoordinator.EnsureReadyAsync(
                PingBackendAsync,
                () =>
                {
                    StartBackend();
                    return Task.CompletedTask;
                });
        }

        private static async Task<bool> PingBackendAsync()
        {
            try
            {
                var ping = new HttpBackendClient().PingAsync();
                if (await Task.WhenAny(ping, Task.Delay(TimeSpan.FromSeconds(2))) != ping)
                    return false;
                await ping;
                return true;
            }
            catch
            {
                return false;
            }
        }

        private void StartBackend()
        {
            var logPath = System.IO.Path.Combine(System.AppDomain.CurrentDomain.BaseDirectory, "frontend_startup.log");
            try
            {
                var pythonExe = @"C:\Users\Admin\miniconda3\envs\gpu_env\python.exe";
                var workingDir = System.IO.Path.GetFullPath(System.IO.Path.Combine(System.AppDomain.CurrentDomain.BaseDirectory, @"..\..\..\..\..\..\backend"));
                
                System.IO.File.WriteAllText(logPath, $"Starting backend...\nPython: {pythonExe}\nWorking Dir: {workingDir}\n");
                
                if (!System.IO.File.Exists(pythonExe))
                {
                    System.IO.File.AppendAllText(logPath, $"Error: Python executable not found at {pythonExe}\n");
                }
                if (!System.IO.Directory.Exists(workingDir))
                {
                    System.IO.File.AppendAllText(logPath, $"Error: Working directory not found at {workingDir}\n");
                }
                
                var startInfo = new ProcessStartInfo
                {
                    FileName = pythonExe,
                    Arguments = "-m facevault.main run-grpc",
                    WorkingDirectory = workingDir,
                    CreateNoWindow = true,
                    UseShellExecute = false
                };
                
                _backendProcess = Process.Start(startInfo);
                if (_backendProcess == null)
                {
                     System.IO.File.AppendAllText(logPath, "Process.Start returned null\n");
                }
                else
                {
                     System.IO.File.AppendAllText(logPath, $"Backend started with PID: {_backendProcess.Id}\n");
                }
            }
            catch (System.Exception ex)
            {
                System.IO.File.AppendAllText(logPath, "Failed to start backend: " + ex.ToString() + "\n");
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
                        var shutdown = new HttpBackendClient().ShutdownAsync();
                        await Task.WhenAny(shutdown, Task.Delay(Remaining(deadline)));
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

