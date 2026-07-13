// OfflineFaceManager/App.xaml.cs
using Microsoft.UI.Xaml;
using System.Diagnostics;

namespace OfflineFaceManager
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
            try
            {
                var pythonExe = @"C:\Users\Admin\miniconda3\envs\gpu_env\python.exe";
                var workingDir = System.IO.Path.GetFullPath(System.IO.Path.Combine(System.AppDomain.CurrentDomain.BaseDirectory, @"..\..\..\..\..\..\backend"));
                
                var startInfo = new ProcessStartInfo
                {
                    FileName = pythonExe,
                    Arguments = "-m facevault.main run-grpc",
                    WorkingDirectory = workingDir,
                    CreateNoWindow = true,
                    UseShellExecute = false
                };
                
                _backendProcess = Process.Start(startInfo);
            }
            catch (System.Exception ex)
            {
                Debug.WriteLine("Failed to start backend: " + ex.Message);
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

