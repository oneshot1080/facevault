using System;
using System.Collections.ObjectModel;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Services;
using Windows.Storage.Pickers;
using WinRT.Interop;

namespace FaceVault.Views
{
    public sealed partial class DashboardPage : Page
    {
        private readonly IGrpcService _grpcService;
        private readonly ObservableCollection<string> _recentLogs = new();

        public DashboardPage()
        {
            this.InitializeComponent();
            _grpcService = new GrpcService();
            ActivityLogList.ItemsSource = _recentLogs;
            this.Loaded += DashboardPage_Loaded;
            this.Unloaded += DashboardPage_Unloaded;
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
                var data = await _grpcService.GetDashboardAsync();

                TotalPhotosText.Text = data.TotalPhotos.ToString("N0");
                ActivePersonsText.Text = data.ActivePersons.ToString("N0");
                NewFacesText.Text = data.StagingItemsCount.ToString("N0");
                MovedTodayText.Text = data.MovedToday.ToString("N0");
                DbSizeText.Text = $"Database: {data.DbSizeBytes}";

                _recentLogs.Clear();
                foreach (var log in data.RecentLogsSummary)
                {
                    _recentLogs.Add(log);
                }

                StatusText.Text = $"Dashboard updated — {data.TotalPhotos:N0} photos, {data.DbSizeBytes}";
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Failed to load dashboard: {ex.Message}";
            }
        }

        private async void SyncButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                var picker = new FolderPicker();
                InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(App.MainWindow));
                picker.FileTypeFilter.Add("*");
                picker.SuggestedStartLocation = PickerLocationId.PicturesLibrary;

                var folder = await picker.PickSingleFolderAsync();
                if (folder == null) return;

                SyncButton.IsEnabled = false;
                StatusText.Text = "Syncing photos...";
                _recentLogs.Clear();

                var stream = _grpcService.IngestPhotosAsync(new System.Collections.Generic.List<string> { folder.Path });
                await foreach (var update in stream)
                {
                    StatusText.Text = $"{update.Processed}/{update.Total} photos — {update.StatusMessage}";
                }

                StatusText.Text = "Sync complete.";
                await RefreshDashboardAsync();
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Sync failed: {ex.Message}";
            }
            finally
            {
                SyncButton.IsEnabled = true;
            }
        }
    }
}
