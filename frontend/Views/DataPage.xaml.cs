// FaceVault/Views/DataPage.xaml.cs
using System;
using System.Collections.ObjectModel;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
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
        private readonly IBackendClient _backendClient;
        private readonly ObservableCollection<PersonThresholdItem> _persons = new();

        public DataPage()
        {
            this.InitializeComponent();
            _backendClient = App.BackendClient;
            PersonsThresholdListView.ItemsSource = _persons;

            this.Loaded += DataPage_Loaded;
        }

        private async void DataPage_Loaded(object sender, RoutedEventArgs e)
        {
            await LoadAnalyticsAsync();
            await LoadPersonsAsync();
        }

        private Task LoadAnalyticsAsync()
        {
            EerValueText.Text = "Not measured";
            FarValueText.Text = "Not measured";
            FrrValueText.Text = "Not measured";
            return Task.CompletedTask;
        }

        private async Task LoadPersonsAsync()
        {
            try
            {
                _persons.Clear();
                var pList = await _backendClient.GetPersonsAsync();
                foreach (var p in pList.Items)
                {
                    _persons.Add(new PersonThresholdItem
                    {
                        Id = p.Id,
                        Name = p.Name,
                        AverageSimilarity = p.AverageSimilarity,
                        DynamicThreshold = p.DynamicThreshold ?? 0,
                        CustomThresholdText = p.CustomThreshold is null or < 0 ? "" : p.CustomThreshold.Value.ToString("F4")
                    });
                }
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error loading persons: {ex.Message}";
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

                var response = await _backendClient.UpdatePersonThresholdAsync(item.Id, thresh);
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
