// FaceVault/Views/ScanPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Services;
using FaceVault.Proto;

namespace FaceVault.Views
{
    public partial class ScanPage : Page
    {
        private readonly IGrpcService _grpcService;
        private readonly ScanProgressPresenter _progressPresenter = new();
        private bool _isScanRunning;

        public ScanPage()
        {
            this.InitializeComponent();
            _grpcService = new GrpcService();
        }

        private async void BrowseButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                var folderPicker = new Windows.Storage.Pickers.FolderPicker();
                var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(App.MainWindow);
                WinRT.Interop.InitializeWithWindow.Initialize(folderPicker, hwnd);
                folderPicker.FileTypeFilter.Add("*");
                folderPicker.SuggestedStartLocation = Windows.Storage.Pickers.PickerLocationId.PicturesLibrary;

                var folder = await folderPicker.PickSingleFolderAsync();
                if (folder != null)
                {
                    ScanPathTextBox.Text = folder.Path;
                }
            }
            catch (Exception ex)
            {
                AppendLog($"Error browsing folder: {ex.Message}", force: true);
            }
        }

        private async void StartScanButton_Click(object sender, RoutedEventArgs e)
        {
            var path = ScanPathTextBox.Text?.Trim();
            if (string.IsNullOrEmpty(path))
            {
                AppendLog("Error: Scan path cannot be empty.", force: true);
                return;
            }

            StartScanButton.IsEnabled = false;
            CancelScanButton.IsEnabled = true;
            ScanProgressBar.Value = 0;
            ProgressPercentText.Text = "0%";
            StatusLabel.Text = "Scanning...";
            AppendLog($"Starting scan for path: {path}...", force: true);
            _isScanRunning = true;

            try
            {
                var progressStream = _grpcService.IngestPhotosAsync(new List<string> { path });
                ProgressUpdate? finalProgress = null;
                await foreach (var update in progressStream)
                {
                    if (update.Finished)
                        finalProgress = update;

                    ScanProgressBar.Maximum = update.Total;
                    ScanProgressBar.Value = update.Processed;
                    int percent = update.Total > 0 ? (int)((double)update.Processed / update.Total * 100) : 0;
                    ProgressPercentText.Text = update.Total > 0 ? $"{percent}%" : "…";
                    CurrentFileText.Text = $"Current File: {update.CurrentFile}";
                    SummaryText.Text = ScanProgressPresenter.FormatSummary(update);
                    if (!update.Finished)
                        StatusLabel.Text = update.StatusMessage.StartsWith("Discovering") ? "Discovering files..." : "Scanning...";
                    AppendLog($"[{DateTime.Now:HH:mm:ss}] {update.StatusMessage} - File: {update.CurrentFile}");
                    if (update.Finished && update.StatusMessage.StartsWith("Scan cancelled"))
                    {
                        StatusLabel.Text = "Cancelled";
                        return;
                    }
                }
                
                var completedWithErrors = finalProgress?.Errors > 0;
                StatusLabel.Text = completedWithErrors == true ? "Completed with errors" : "Completed";
                AppendLog(completedWithErrors == true ? "Scan finished with errors." : "Scan finished successfully.", force: true);
                if (finalProgress?.Finished == true)
                    AppDataChangeNotifier.PublishScanCompleted();
            }
            catch (Exception ex)
            {
                StatusLabel.Text = "Error";
                AppendLog($"Scan error: {ex.Message}", force: true);
            }
            finally
            {
                StartScanButton.IsEnabled = true;
                CancelScanButton.IsEnabled = false;
                _isScanRunning = false;
            }
        }

        private async void CancelScanButton_Click(object sender, RoutedEventArgs e)
        {
            if (_isScanRunning)
            {
                CancelScanButton.IsEnabled = false;
                StatusLabel.Text = "Cancelling...";
                AppendLog("Cancelling scan...", force: true);
                try
                {
                    await _grpcService.StopScanAsync();
                }
                catch (Exception ex)
                {
                    StatusLabel.Text = "Error";
                    AppendLog($"Could not cancel scan: {ex.Message}", force: true);
                }
            }
        }

        private void AppendLog(string line, bool force = false)
        {
            _progressPresenter.AppendLog(line);
            if (_progressPresenter.ShouldRenderLog(DateTime.UtcNow, force))
                LogConsoleTextBox.Text = _progressPresenter.LogText;
        }
    }
}
