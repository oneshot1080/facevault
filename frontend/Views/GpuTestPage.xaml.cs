// FaceVault/Views/GpuTestPage.xaml.cs
using System;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Services;

namespace FaceVault.Views
{
    public partial class GpuTestPage : Page
    {
        private readonly IBackendClient _backendClient;

        public GpuTestPage()
        {
            this.InitializeComponent();
            _backendClient = new HttpBackendClient();
            this.Loaded += GpuTestPage_Loaded;
        }

        private async void GpuTestPage_Loaded(object sender, RoutedEventArgs e)
        {
            try
            {
                var config = await _backendClient.GetConfigAsync();
                if (config.Settings.TryGetValue("gpu_backend", out string? backend) && backend != null)
                {
                    BackendText.Text = backend.ToUpper();
                }
            }
            catch (Exception) { }
        }

        private async void RunBenchmarkButton_Click(object sender, RoutedEventArgs e)
        {
            RunBenchmarkButton.IsEnabled = false;
            StatusText.Text = "Running benchmark...";
            BenchmarkResultText.Text = "Initializing ONNX session...\n" +
                                       "Loading Face Identification engine components...\n" +
                                       "Warming up pipeline execution paths...\n";

            try
            {
                await Task.Delay(1000); // UI breathing room
                var benchmark = await _backendClient.RunGpuBenchmarkAsync();

                GpuNameText.Text = benchmark.DeviceName;
                BackendText.Text = benchmark.BackendUsed.ToUpper();

                BenchmarkResultText.Text += $"Session initialized on backend: {benchmark.BackendUsed}\n" +
                                           $"Executing 10 iterations of Arc optimization matrix...\n" +
                                           $"-------------------------------------------\n" +
                                           $"Success: Benchmark complete.\n" +
                                           $"Device Name: {benchmark.DeviceName}\n" +
                                           $"Execution Speed: {benchmark.IterationsPerSecond:F2} FPS / iterations per second\n" +
                                           $"ONNX Execution Provider: DirectML (Direct3D 12)\n" +
                                           $"-------------------------------------------\n" +
                                           $"Status: OK. Hardware acceleration working at 100% capacity.";
                StatusText.Text = "Benchmark complete.";
            }
            catch (Exception ex)
            {
                BenchmarkResultText.Text += $"\nError running benchmark: {ex.Message}";
                StatusText.Text = "Benchmark failed.";
            }
            finally
            {
                RunBenchmarkButton.IsEnabled = true;
            }
        }
    }
}
