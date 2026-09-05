using System;
using System.Collections.ObjectModel;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Services;

namespace FaceVault.Views
{
    public sealed partial class DashboardPage : Page
    {
        private readonly IBackendClient _backendClient;
        private readonly ObservableCollection<string> _recentLogs = new();

        public DashboardPage()
        {
            InitializeComponent();
            _backendClient = new HttpBackendClient();
            ActivityLogList.ItemsSource = _recentLogs;
            Loaded += DashboardPage_Loaded;
            Unloaded += DashboardPage_Unloaded;
        }

        private void DashboardPage_Unloaded(object sender, RoutedEventArgs e) =>
            AppDataChangeNotifier.ScanCompleted -= OnScanCompleted;

        private void OnScanCompleted(object? sender, EventArgs e)
        {
            if (IsLoaded)
                _ = RefreshDashboardAsync();
        }

        private async void DashboardPage_Loaded(object sender, RoutedEventArgs e)
        {
            AppDataChangeNotifier.ScanCompleted += OnScanCompleted;
            await RefreshDashboardAsync();
        }

        private async Task RefreshDashboardAsync()
        {
            try
            {
                StatusText.Text = "Loading dashboard data...";
                var data = await _backendClient.GetDashboardAsync();
                TotalPhotosText.Text = data.TotalPhotos.ToString("N0");
                ActivePersonsText.Text = data.ActivePersons.ToString("N0");
                NewFacesText.Text = data.StagingItemsCount.ToString("N0");
                MovedTodayText.Text = data.MovedToday.ToString("N0");
                DbSizeText.Text = $"Database: {data.DbSizeBytes}";

                _recentLogs.Clear();
                foreach (var log in data.RecentLogsSummary)
                    _recentLogs.Add(log);

                StatusText.Text = $"Dashboard updated - {data.TotalPhotos:N0} photos, {data.DbSizeBytes}";
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Failed to load dashboard: {ex.Message}";
            }
        }
    }
}
