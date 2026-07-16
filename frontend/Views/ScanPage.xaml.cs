// FaceVault/Views/ScanPage.xaml.cs
using System;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Services;

namespace FaceVault.Views
{
    public partial class ScanPage : Page
    {
        private IScanSessionCoordinator Session => App.ScanSession;

        public ScanPage()
        {
            this.InitializeComponent();
            Loaded += ScanPage_Loaded;
            Unloaded += ScanPage_Unloaded;
        }

        private void ScanPage_Loaded(object sender, RoutedEventArgs e)
        {
            Session.StateChanged += Session_StateChanged;
            Render(Session.Current);
            _ = Session.RefreshProgressAsync();
        }

        private void ScanPage_Unloaded(object sender, RoutedEventArgs e)
        {
            Session.StateChanged -= Session_StateChanged;
        }

        private void Session_StateChanged(object? sender, ScanSessionSnapshot snapshot)
        {
            if (!ScanPageDispatchPolicy.ShouldEnqueue(DispatcherQueue.HasThreadAccess))
            {
                Render(snapshot);
                return;
            }

            _ = DispatcherQueue.TryEnqueue(() => Render(snapshot));
        }

        private void Render(ScanSessionSnapshot snapshot)
        {
            var view = ScanPageStateMapper.Map(snapshot);
            ScanPathTextBox.Text = view.Path;
            StatusLabel.Text = view.Status;
            StartScanButton.IsEnabled = view.StartEnabled;
            CancelScanButton.IsEnabled = view.CancelEnabled;
            ScanProgressBar.Maximum = view.ProgressMaximum;
            ScanProgressBar.Value = view.ProgressValue;
            ProgressPercentText.Text = view.PercentText;
            CurrentFileText.Text = view.CurrentFileText;
            SummaryText.Text = view.SummaryText;
            LogConsoleTextBox.Text = view.LogText;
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
                    ScanPathTextBox.Text = folder.Path;
            }
            catch (Exception ex)
            {
                AppendLog($"Error browsing folder: {ex.Message}");
            }
        }

        private void StartScanButton_Click(object sender, RoutedEventArgs e)
        {
            var path = ScanPathTextBox.Text?.Trim();
            if (string.IsNullOrEmpty(path))
            {
                AppendLog("Error: Scan path cannot be empty.");
                return;
            }

            _ = Session.StartAsync(path);
        }

        private async void CancelScanButton_Click(object sender, RoutedEventArgs e)
        {
            await Session.CancelAsync();
        }

        private void AppendLog(string line)
        {
            LogConsoleTextBox.Text = string.IsNullOrEmpty(LogConsoleTextBox.Text)
                ? line
                : $"{LogConsoleTextBox.Text}{Environment.NewLine}{line}";
        }
    }
}
