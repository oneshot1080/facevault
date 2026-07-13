// OfflineFaceManager/Views/ScanPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using OfflineFaceManager.Services;

namespace OfflineFaceManager.Views
{
    public partial class ScanPage : Page
    {
        private readonly IGrpcService _grpcService;
        private CancellationTokenSource? _scanCts;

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
                LogConsoleTextBox.Text += $"Error browsing folder: {ex.Message}\r\n";
            }
        }

        private async void StartScanButton_Click(object sender, RoutedEventArgs e)
        {
            var path = ScanPathTextBox.Text?.Trim();
            if (string.IsNullOrEmpty(path))
            {
                LogConsoleTextBox.Text += "Error: Scan path cannot be empty.\r\n";
                return;
            }

            StartScanButton.IsEnabled = false;
            CancelScanButton.IsEnabled = true;
            ScanProgressBar.Value = 0;
            ProgressPercentText.Text = "0%";
            StatusLabel.Text = "Scanning...";
            LogConsoleTextBox.Text += $"Starting scan for path: {path}...\r\n";

            _scanCts = new CancellationTokenSource();

            try
            {
                var progressStream = _grpcService.IngestPhotosAsync(new List<string> { path });
                await foreach (var update in progressStream)
                {
                    if (_scanCts.IsCancellationRequested)
                    {
                        throw new OperationCanceledException();
                    }

                    ScanProgressBar.Maximum = update.Total;
                    ScanProgressBar.Value = update.Processed;
                    int percent = update.Total > 0 ? (int)((double)update.Processed / update.Total * 100) : 0;
                    ProgressPercentText.Text = $"{percent}%";
                    CurrentFileText.Text = $"Current File: {update.CurrentFile}";
                    SummaryText.Text = $"Processed: {update.Processed} | Moved: {update.Moved} | Errors: {update.Errors}";
                    
                    LogConsoleTextBox.Text += $"[{DateTime.Now:HH:mm:ss}] {update.StatusMessage} - File: {update.CurrentFile}\r\n";
                }
                
                StatusLabel.Text = "Completed";
                LogConsoleTextBox.Text += "Scan finished successfully.\r\n";
            }
            catch (OperationCanceledException)
            {
                StatusLabel.Text = "Cancelled";
                LogConsoleTextBox.Text += "Scan cancelled by user.\r\n";
                await _grpcService.StopScanAsync();
            }
            catch (Exception ex)
            {
                StatusLabel.Text = "Error";
                LogConsoleTextBox.Text += $"Scan error: {ex.Message}\r\n";
            }
            finally
            {
                StartScanButton.IsEnabled = true;
                CancelScanButton.IsEnabled = false;
                _scanCts = null;
            }
        }

        private void CancelScanButton_Click(object sender, RoutedEventArgs e)
        {
            if (_scanCts != null)
            {
                _scanCts.Cancel();
                LogConsoleTextBox.Text += "Cancelling scan...\r\n";
            }
        }
    }
}
