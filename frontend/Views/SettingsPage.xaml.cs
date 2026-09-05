// FaceVault/Views/SettingsPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Globalization;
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
        private bool _isInitialized = false;

        public SettingsPage()
        {
            this.InitializeComponent();
            _backendClient = new HttpBackendClient();
            _commandBus = new UserActionCommandBus(_backendClient);
            this.Loaded += SettingsPage_Loaded;
        }

        private async void SettingsPage_Loaded(object sender, RoutedEventArgs e)
        {
            await LoadSettingsAsync();
            _isInitialized = true;
            UpdateSliderTexts();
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

                if (settings.TryGetValue("max_history", out string? maxHistory) && maxHistory != null)
                {
                    MaxHistoryTextBox.Text = maxHistory;
                }

                ScanDepthComboBox.Text = ScanDepthPolicy.ToDisplayValue(
                    settings.TryGetValue("scan_depth", out string? scanDepth) && scanDepth != null ? scanDepth : "all");

                RefineTriggerCountTextBox.Text = settings.TryGetValue("refine_trigger_count", out string? refineCount) && refineCount != null ? refineCount : "200";
                PersonMergeThresholdTextBox.Text = settings.TryGetValue("person_merge_threshold", out string? mergeThreshold) && mergeThreshold != null ? mergeThreshold : "0.32";

                if (settings.TryGetValue("k_factor", out string? kFactorStr) && kFactorStr != null && double.TryParse(kFactorStr, NumberStyles.Any, CultureInfo.InvariantCulture, out double kFactor))
                {
                    KFactorSlider.Value = kFactor;
                }
                else
                {
                    KFactorSlider.Value = 1.5;
                }

                if (settings.TryGetValue("review_margin", out string? marginStr) && marginStr != null && double.TryParse(marginStr, NumberStyles.Any, CultureInfo.InvariantCulture, out double margin))
                {
                    ReviewMarginSlider.Value = margin;
                }
                else
                {
                    ReviewMarginSlider.Value = 0.08;
                }

                if (settings.TryGetValue("gpu_execution", out string? gpuExecutionStr) && gpuExecutionStr != null)
                {
                    GpuExecutionToggle.IsOn = (gpuExecutionStr == "true");
                }
                else if (settings.TryGetValue("gpu_backend", out string? gpuBackend) && gpuBackend != null)
                {
                    GpuExecutionToggle.IsOn = (gpuBackend != "cpu");
                }
                else
                {
                    GpuExecutionToggle.IsOn = true;
                }

                StatusText.Text = "Settings loaded.";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 16, 185, 129));
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error loading settings: {ex.Message}";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 239, 68, 68));
            }
        }

        private void Slider_ValueChanged(object sender, Microsoft.UI.Xaml.Controls.Primitives.RangeBaseValueChangedEventArgs e)
        {
            if (_isInitialized)
            {
                UpdateSliderTexts();
            }
        }

        private void UpdateSliderTexts()
        {
            if (KFactorValueText != null)
            {
                KFactorValueText.Text = KFactorSlider.Value.ToString("F1", CultureInfo.InvariantCulture);
            }
            if (ReviewMarginValueText != null)
            {
                ReviewMarginValueText.Text = ReviewMarginSlider.Value.ToString("F2", CultureInfo.InvariantCulture);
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
                    { "max_history", MaxHistoryTextBox.Text?.Trim() ?? "5000" },
                    { "scan_depth", ScanDepthPolicy.ToStoredValue(ScanDepthComboBox.Text) },
                    { "refine_trigger_count", RefineTriggerCountTextBox.Text?.Trim() ?? "200" },
                    { "person_merge_threshold", PersonMergeThresholdTextBox.Text?.Trim() ?? "0.32" },
                    { "k_factor", KFactorSlider.Value.ToString("F2", CultureInfo.InvariantCulture) },
                    { "review_margin", ReviewMarginSlider.Value.ToString("F2", CultureInfo.InvariantCulture) },
                    { "gpu_execution", GpuExecutionToggle.IsOn ? "true" : "false" }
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
