using System;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Services;
using FaceVault.Views;

namespace FaceVault
{
    public sealed partial class MainWindow : Window
    {
        private readonly IBackendClient _backendClient = App.BackendClient;

        public MainWindow()
        {
            this.InitializeComponent();
            MouseWheelScrollHelper.EnableForWindow(this);
            NavView.SelectionChanged += NavView_SelectionChanged;
            ContentFrame.Navigate(typeof(DashboardPage));
            _ = RefreshGpuInfoAsync();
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
                    case "Persons":
                        ContentFrame.Navigate(typeof(PersonsPage));
                        break;
                    case "Scan":
                        ContentFrame.Navigate(typeof(ScanPage));
                        break;
                    case "Folders":
                        ContentFrame.Navigate(typeof(FoldersPage));
                        break;
                    case "History":
                        ContentFrame.Navigate(typeof(HistoryPage));
                        break;
                    case "AuditLog":
                        ContentFrame.Navigate(typeof(AuditLogPage));
                        break;
                    case "GpuTest":
                        ContentFrame.Navigate(typeof(GpuTestPage));
                        break;
                    case "Data":
                        ContentFrame.Navigate(typeof(DataPage));
                        break;
                    case "Settings":
                        ContentFrame.Navigate(typeof(SettingsPage));
                        break;
                }
            }
        }

        private async Task RefreshGpuInfoAsync()
        {
            try
            {
                await Task.Delay(1500);
                var result = await _backendClient.RunGpuBenchmarkAsync();
                GpuNameText.Text = result.DeviceName;
                GpuDetailText.Text = $"{result.BackendUsed} — {result.IterationsPerSecond:F1} it/s";
            }
            catch
            {
                GpuNameText.Text = "GPU info unavailable";
            }
        }
    }
}
