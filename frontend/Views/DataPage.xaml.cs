// FaceVault/Views/DataPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Proto;
using FaceVault.Services;

namespace FaceVault.Views
{
    public class PersonThresholdItem
    {
        public int Id { get; set; }
        public string Name { get; set; } = "";
        public double AverageSimilarity { get; set; }
        public double DynamicThreshold { get; set; }
        public string CustomThresholdText { get; set; } = "";
        
        public string AverageSimilarityText => AverageSimilarity.ToString("F4");
        public string DynamicThresholdText => DynamicThreshold.ToString("F4");
    }

    public partial class DataPage : Page
    {
        private readonly IGrpcService _grpcService;
        private readonly ObservableCollection<PersonThresholdItem> _persons = new();

        public DataPage()
        {
            this.InitializeComponent();
            _grpcService = new GrpcService();
            PersonsThresholdListView.ItemsSource = _persons;

            this.Loaded += DataPage_Loaded;
        }

        private async void DataPage_Loaded(object sender, RoutedEventArgs e)
        {
            PopulateScripts();
            await LoadAnalyticsAsync();
            await LoadPersonsAsync();
        }

        private string FindScriptsDirectory()
        {
            var dir = new System.IO.DirectoryInfo(System.AppDomain.CurrentDomain.BaseDirectory);
            while (dir != null)
            {
                var target = System.IO.Path.Combine(dir.FullName, "scripts");
                if (System.IO.Directory.Exists(target))
                {
                    return target;
                }
                dir = dir.Parent;
            }
            return System.IO.Path.GetFullPath(System.IO.Path.Combine(System.AppDomain.CurrentDomain.BaseDirectory, @"..\..\..\..\..\scripts"));
        }

        private void PopulateScripts()
        {
            try
            {
                var scriptsDir = FindScriptsDirectory();
                if (System.IO.Directory.Exists(scriptsDir))
                {
                    var files = System.IO.Directory.GetFiles(scriptsDir, "*.py");
                    var scriptNames = new List<string>();
                    foreach (var file in files)
                    {
                        scriptNames.Add(System.IO.Path.GetFileName(file));
                    }
                    ScriptsComboBox.ItemsSource = scriptNames;
                    if (scriptNames.Count > 0)
                    {
                        ScriptsComboBox.SelectedIndex = 0;
                    }
                }
                else
                {
                    StatusText.Text = $"Scripts folder not found at: {scriptsDir}";
                }
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error reading scripts folder: {ex.Message}";
            }
        }

        private async Task LoadAnalyticsAsync()
        {
            try
            {
                var eer = await _grpcService.GetEerThresholdsAsync();
                EerValueText.Text = eer.EerValue.ToString("F4");
                FarValueText.Text = eer.FarValue.ToString("F4");
                FrrValueText.Text = eer.FrrValue.ToString("F4");
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error loading EER: {ex.Message}";
            }
        }

        private async Task LoadPersonsAsync()
        {
            try
            {
                _persons.Clear();
                var pList = await _grpcService.GetPersonsAsync();
                foreach (var p in pList.Items)
                {
                    _persons.Add(new PersonThresholdItem
                    {
                        Id = p.Id,
                        Name = p.Name,
                        AverageSimilarity = p.AverageSimilarity,
                        DynamicThreshold = p.DynamicThreshold,
                        CustomThresholdText = p.CustomThreshold < 0 ? "" : p.CustomThreshold.ToString("F4")
                    });
                }
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error loading persons: {ex.Message}";
            }
        }

        private void RunScriptButton_Click(object sender, RoutedEventArgs e)
        {
            var selectedScript = ScriptsComboBox.SelectedItem as string;
            if (string.IsNullOrEmpty(selectedScript))
            {
                StatusText.Text = "Please select a script to run.";
                return;
            }

            try
            {
                var pythonExe = @"C:\Users\Admin\miniconda3\envs\gpu_env\python.exe";
                var scriptsDir = FindScriptsDirectory();
                var scriptPath = System.IO.Path.Combine(scriptsDir, selectedScript);

                StatusText.Text = $"Running {selectedScript}...";

                var startInfo = new System.Diagnostics.ProcessStartInfo
                {
                    FileName = "cmd.exe",
                    Arguments = $"/k \"\"{pythonExe}\" \"{scriptPath}\"\"",
                    WorkingDirectory = scriptsDir,
                    UseShellExecute = true
                };

                System.Diagnostics.Process.Start(startInfo);
                StatusText.Text = $"Started {selectedScript} in new console window.";
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error running script: {ex.Message}";
            }
        }

        private async void SetThresholdButton_Click(object sender, RoutedEventArgs e)
        {
            var btn = sender as Button;
            var item = btn?.DataContext as PersonThresholdItem;
            if (item == null) return;

            try
            {
                StatusText.Text = $"Updating threshold for {item.Name}...";
                float thresh = -1.0f;
                if (!string.IsNullOrEmpty(item.CustomThresholdText) && float.TryParse(item.CustomThresholdText, out float parsed))
                {
                    thresh = parsed;
                }

                var response = await _grpcService.UpdatePersonThresholdAsync(item.Id, thresh);
                if (response.Success)
                {
                    StatusText.Text = $"Successfully set threshold for {item.Name} to {(thresh < 0 ? "Auto" : thresh.ToString("F4"))}.";
                    await LoadPersonsAsync();
                }
                else
                {
                    StatusText.Text = $"Error: {response.Message}";
                }
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error setting threshold: {ex.Message}";
            }
        }
    }
}
