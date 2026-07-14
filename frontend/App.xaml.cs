// FaceVault/App.xaml.cs
using Microsoft.UI.Xaml;
using Microsoft.UI.Dispatching;
using System.Diagnostics;
using System;
using System.Threading.Tasks;
using FaceVault.Services;

namespace FaceVault
{
    public partial class App : Application
    {
        public static Window? MainWindow { get; private set; }
        private Window? m_window;
        private Process? _backendProcess;
        private DispatcherQueueTimer? _heartbeatTimer;
        private int _restartAttempts;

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
                if (root?.XamlRoot == null) return;
                var dialog = new Microsoft.UI.Xaml.Controls.ContentDialog
                {
                    Title = "FaceVault encountered an error",
                    Content = e.Exception?.Message ?? "An unexpected error occurred.",
                    CloseButtonText = "Close",
                    XamlRoot = root.XamlRoot
                };
                await dialog.ShowAsync();
            }
            catch { }
        }

        protected override void OnLaunched(LaunchActivatedEventArgs args)
        {
            StartBackend();
            m_window = new MainWindow();
            MainWindow = m_window;
            m_window.Closed += MainWindow_Closed;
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
                var ping = new GrpcService().PingAsync();
                if (await Task.WhenAny(ping, Task.Delay(TimeSpan.FromSeconds(3))) != ping)
                    throw new TimeoutException("Backend heartbeat timed out");
                await ping;
                _restartAttempts = 0;
            }
            catch
            {
                if (_restartAttempts >= 2) return;
                _restartAttempts++;
                try
                {
                    if (_backendProcess != null && !_backendProcess.HasExited) _backendProcess.Kill();
                }
                catch { }
                StartBackend();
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

        private async void MainWindow_Closed(object sender, WindowEventArgs args)
        {
            try
            {
                _heartbeatTimer?.Stop();
                if (_backendProcess != null && !_backendProcess.HasExited)
                {
                    try
                    {
                        var shutdown = new GrpcService().ShutdownAsync();
                        await Task.WhenAny(shutdown, Task.Delay(TimeSpan.FromSeconds(60)));
                    }
                    catch { }
                    if (!_backendProcess.HasExited)
                        _backendProcess.Kill(entireProcessTree: true);
                }
            }
            catch { }
        }
    }
}

