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
        private readonly UserActionCommandBus _commandBus;
        private readonly ObservableCollection<StagingItem> _items = new();

        public StagingPage()
        {
            this.InitializeComponent();
            _grpcService = new GrpcService();
            _commandBus = new UserActionCommandBus(_grpcService);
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
            var confirmation = new ContentDialog
            {
                Title = resolution == "accepted" ? "Accept staging item?" : "Reject staging item?",
                Content = $"This will resolve staging item {item.Id} ({item.ItemType}). Review the proposed action before continuing.",
                PrimaryButtonText = "Continue",
                CloseButtonText = "Cancel",
                DefaultButton = ContentDialogButton.Close,
                XamlRoot = XamlRoot,
            };
            if (await confirmation.ShowAsync() != ContentDialogResult.Primary)
                return;
            var response = await _commandBus.ExecuteAsync(new ResolveStagingCommand(item.Id, resolution));
            if (response.Success)
                await LoadItemsAsync();
        }
    }
}
