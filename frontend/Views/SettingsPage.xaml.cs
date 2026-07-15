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
        private readonly IGrpcService _grpcService;
        private readonly UserActionCommandBus _commandBus;
        private bool _isInitialized = false;

        public SettingsPage()
        {
            this.InitializeComponent();
            _grpcService = new GrpcService();
            _commandBus = new UserActionCommandBus(_grpcService);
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

                var config = await _grpcService.GetConfigAsync();
                var settings = config.Settings;

                if (settings.TryGetValue("output_dir", out string outputDir))
                {
                    OutputDirTextBox.Text = outputDir;
                }

                if (settings.TryGetValue("max_history", out string maxHistory))
                {
                    MaxHistoryTextBox.Text = maxHistory;
                }

                ScanDepthComboBox.Text = ScanDepthPolicy.ToDisplayValue(
                    settings.TryGetValue("scan_depth", out string scanDepth) ? scanDepth : "all");

                RefineTriggerCountTextBox.Text = settings.TryGetValue("refine_trigger_count", out string refineCount) ? refineCount : "200";
                PersonMergeThresholdTextBox.Text = settings.TryGetValue("person_merge_threshold", out string mergeThreshold) ? mergeThreshold : "0.32";

                if (settings.TryGetValue("k_factor", out string kFactorStr) && double.TryParse(kFactorStr, NumberStyles.Any, CultureInfo.InvariantCulture, out double kFactor))
                {
                    KFactorSlider.Value = kFactor;
                }
                else
                {
                    KFactorSlider.Value = 1.5;
                }

                if (settings.TryGetValue("review_margin", out string marginStr) && double.TryParse(marginStr, NumberStyles.Any, CultureInfo.InvariantCulture, out double margin))
                {
                    ReviewMarginSlider.Value = margin;
                }
                else
                {
                    ReviewMarginSlider.Value = 0.08;
                }

                if (settings.TryGetValue("gpu_execution", out string gpuExecutionStr))
                {
                    GpuExecutionToggle.IsOn = (gpuExecutionStr == "true");
                }
                else if (settings.TryGetValue("gpu_backend", out string gpuBackend))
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
                    { "output_dir", OutputDirTextBox.Text ?? "" },
                    { "max_history", MaxHistoryTextBox.Text ?? "50" },
                    { "k_factor", KFactorSlider.Value.ToString("F2", CultureInfo.InvariantCulture) },
                    { "review_margin", ReviewMarginSlider.Value.ToString("F2", CultureInfo.InvariantCulture) },
                    { "gpu_execution", GpuExecutionToggle.IsOn ? "true" : "false" },
                    { "gpu_backend", GpuExecutionToggle.IsOn ? "directml" : "cpu" }
                    ,{ "scan_depth", ScanDepthPolicy.ToStoredValue(ScanDepthComboBox.Text) }
                    ,{ "refine_trigger_count", RefineTriggerCountTextBox.Text ?? "200" }
                    ,{ "person_merge_threshold", PersonMergeThresholdTextBox.Text ?? "0.32" }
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
