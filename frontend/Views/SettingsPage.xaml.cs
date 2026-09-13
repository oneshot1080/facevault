// FaceVault/Views/SettingsPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Services;

namespace FaceVault.Views
{
    public partial class SettingsPage : Page
    {
        private readonly IBackendClient _backendClient;
        private readonly UserActionCommandBus _commandBus;

        public SettingsPage()
        {
            this.InitializeComponent();
            _backendClient = App.BackendClient;
            _commandBus = new UserActionCommandBus(_backendClient);
            this.Loaded += SettingsPage_Loaded;
        }

        private async void SettingsPage_Loaded(object sender, RoutedEventArgs e)
        {
            await LoadSettingsAsync();
        }

        private async Task LoadSettingsAsync()
        {
            try
            {
                StatusText.Text = "Loading settings...";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 245, 158, 11));

                var config = await _backendClient.GetConfigAsync();
                var settings = config.Settings;

                if (settings.TryGetValue("output_dir", out string? outputDir) && outputDir != null)
                {
                    OutputDirTextBox.Text = outputDir;
                }

                ScanDepthComboBox.Text = ScanDepthPolicy.ToDisplayValue(
                    settings.TryGetValue("scan_depth", out string? scanDepth) && scanDepth != null ? scanDepth : "all");

                StatusText.Text = "Settings loaded.";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 16, 185, 129));
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error loading settings: {ex.Message}";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 239, 68, 68));
            }
        }

        private async void SaveButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                StatusText.Text = "Saving settings...";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 245, 158, 11));

                var settings = new Dictionary<string, string>
                {
                    { "output_dir", OutputDirTextBox.Text?.Trim() ?? "" },
                    { "scan_depth", ScanDepthPolicy.ToStoredValue(ScanDepthComboBox.Text) },
                };

                var response = await _commandBus.ExecuteAsync(new UpdateConfigCommand(settings));

                StatusText.Text = "Settings saved successfully.";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 16, 185, 129));
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error saving settings: {ex.Message}";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 239, 68, 68));
            }
        }
    }
}
