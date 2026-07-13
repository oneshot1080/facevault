// FaceVault/App.xaml.cs
using Microsoft.UI.Xaml;
using System.Diagnostics;

namespace FaceVault
{
    public partial class App : Application
    {
        public static Window? MainWindow { get; private set; }
        private Window? m_window;
        private Process? _backendProcess;

        public App()
        {
            this.InitializeComponent();
        }

        protected override void OnLaunched(LaunchActivatedEventArgs args)
        {
            StartBackend();
            m_window = new MainWindow();
            MainWindow = m_window;
            m_window.Closed += MainWindow_Closed;
            m_window.Activate();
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

        private void MainWindow_Closed(object sender, WindowEventArgs args)
        {
            try
            {
                if (_backendProcess != null && !_backendProcess.HasExited)
                {
                    _backendProcess.Kill();
                }
            }
            catch { }
        }
    }
}

