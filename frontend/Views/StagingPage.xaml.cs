// FaceVault/Views/StagingPage.xaml.cs
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml;
using System.Collections.ObjectModel;
using System.Threading.Tasks;
using FaceVault.Proto;
using FaceVault.Services;

namespace FaceVault.Views
{
    public partial class StagingPage : Page
    {
        private readonly IGrpcService _grpcService;
        private readonly ObservableCollection<StagingItem> _items = new();

        public StagingPage()
        {
            this.InitializeComponent();
            _grpcService = new GrpcService();
            StagingListView.ItemsSource = _items;
        }

        private async void Page_Loaded(object sender, RoutedEventArgs e)
        {
            await LoadItemsAsync();
        }

        private async Task LoadItemsAsync()
        {
            _items.Clear();
            await foreach (var item in _grpcService.GetStagingItemsAsync("all"))
            {
                _items.Add(item);
            }
        }

        private async void ResolveButton_Click(object sender, RoutedEventArgs e)
        {
            if (sender is not Button button || button.DataContext is not StagingItem item)
                return;

            var resolution = button.Tag?.ToString() ?? "ignored";
            var response = await _grpcService.ResolveStagingItemAsync(item.Id, resolution);
            if (response.Success)
                await LoadItemsAsync();
        }
    }
}
