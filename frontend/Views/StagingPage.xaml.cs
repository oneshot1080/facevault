using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using FaceVault.Proto;
using FaceVault.Services;

namespace FaceVault.Views
{
    public sealed class StagingCard
    {
        public StagingCard(StagingItem item)
        {
            Item = item;
            try { Payload = JsonDocument.Parse(item.PayloadJson).RootElement.Clone(); } catch { Payload = JsonDocument.Parse("{}").RootElement; }
            var type = item.ItemType;
            var reason = GetString("review_reason");
            (Title, Description, PrimaryAction, SecondaryAction) = type switch
            {
                "uncertain_face" => reason == "low_quality_face"
                    ? ("Low-quality face needs a person", "A face was detected, but it is excluded from automatic recognition and cluster weighting.", "Assign person", "Create person")
                    : ("Face match needs review", "The match is too close to auto-assign safely.", "Assign person", "Create person"),
                "suggested_person_merge" => ("Possible duplicate people", "Refinement found one visual cluster spanning two people.", "Review merge", ""),
                "suggested_split" => ("One person may contain two identities", "Choose a destination for each proposed face group.", "Split into people", ""),
                "body_hint" => ("Body-context identity hint", "This suggestion is based on nearby photos and co-occurrence, not a face match.", "Accept hint", ""),
                "bulk_import_onboarding" => ("Imported face cluster needs a person", "Assign this imported cluster or create a new person.", "Assign person", "Create person"),
                _ => ("Review item", "This item requires a manual decision.", "Accept", ""),
            };
            var metrics = new List<string>();
            foreach (var key in new[] { "quality_score", "detection_confidence", "distance", "confidence", "signal", "occurrence_count" })
                if (Payload.TryGetProperty(key, out var value)) metrics.Add($"{key.Replace('_', ' ')}: {value}");
            Metrics = string.Join(" • ", metrics);
            var path = GetString("preview_path");
            if (!string.IsNullOrWhiteSpace(path)) { try { Preview = new BitmapImage(new Uri(path)); } catch { } }
        }
        public StagingItem Item { get; }
        public JsonElement Payload { get; }
        public string Title { get; }
        public string Description { get; }
        public string Metrics { get; }
        public string PrimaryAction { get; }
        public string SecondaryAction { get; }
        public BitmapImage? Preview { get; }
        public Visibility PrimaryVisibility => string.IsNullOrEmpty(PrimaryAction) ? Visibility.Collapsed : Visibility.Visible;
        public Visibility SecondaryVisibility => string.IsNullOrEmpty(SecondaryAction) ? Visibility.Collapsed : Visibility.Visible;
        public string GetString(string name) => Payload.TryGetProperty(name, out var value) ? value.ToString() : "";
        public int GetInt(string name) => Payload.TryGetProperty(name, out var value) && value.TryGetInt32(out var result) ? result : 0;
    }

    public partial class StagingPage : Page
    {
        private readonly IGrpcService _grpcService;
        private readonly UserActionCommandBus _commandBus;
        private readonly ObservableCollection<StagingCard> _items = new();
        private List<PersonItem> _persons = new();

        public StagingPage()
        {
            InitializeComponent();
            _grpcService = new GrpcService();
            _commandBus = new UserActionCommandBus(_grpcService);
            StagingListView.ItemsSource = _items;
        }
        private async void Page_Loaded(object sender, RoutedEventArgs e) => await LoadItemsAsync();
        private async Task LoadItemsAsync()
        {
            _items.Clear();
            _persons = (await _grpcService.GetPersonsAsync()).Items.ToList();
            await foreach (var item in _grpcService.GetStagingItemsAsync("all")) _items.Add(new StagingCard(item));
        }
        private async void ActionButton_Click(object sender, RoutedEventArgs e)
        {
            if (sender is not Button button || button.DataContext is not StagingCard card) return;
            var action = button.Tag?.ToString();
            if (action == "dismiss") await ResolveAsync(card, "ignored");
            else if (action == "primary" && card.Item.ItemType == "suggested_split") await ShowSplitDialogAsync(card);
            else if (action == "primary" && card.Item.ItemType == "suggested_person_merge") await ApplyMergeAsync(card);
            else if ((action == "primary" || action == "secondary") && (card.PrimaryAction == "Assign person" || card.SecondaryAction == "Create person"))
                await ShowPersonDialogAsync(card, action == "secondary");
            else await ResolveAsync(card, "accepted");
        }
        private async Task ShowPersonDialogAsync(StagingCard card, bool create)
        {
            var input = new TextBox { PlaceholderText = "Person name" };
            var picker = new ComboBox { ItemsSource = _persons, DisplayMemberPath = "Name", PlaceholderText = "Choose a person" };
            var dialog = new ContentDialog { Title = create ? "Create person" : "Assign person", Content = create ? input : picker, PrimaryButtonText = "Confirm", CloseButtonText = "Cancel", XamlRoot = XamlRoot };
            if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
            var resolution = create ? $"create:{input.Text.Trim()}" : picker.SelectedItem is PersonItem person ? $"assign:{person.Id}" : "";
            if (string.IsNullOrWhiteSpace(resolution)) return;
            if (card.Item.ItemType == "bulk_import_onboarding" && !create && picker.SelectedItem is PersonItem target)
            {
                var faceIds = card.Payload.TryGetProperty("face_ids", out var faces)
                    ? faces.EnumerateArray().Where(face => face.TryGetInt32(out _)).Select(face => face.GetInt32())
                    : Enumerable.Empty<int>();
                var assigned = await _grpcService.AssignFacesAsync(faceIds, target.Id);
                if (!assigned.Success) return;
                await ResolveAsync(card, "accepted");
                return;
            }
            await ResolveAsync(card, resolution);
        }
        private async Task ApplyMergeAsync(StagingCard card)
        {
            var source = card.GetInt("person_id_1");
            var target = card.GetInt("person_id_2");
            if (source == 0 || target == 0) return;
            var preview = await _grpcService.PreviewCompositeActionAsync("merge_persons", source, target);
            if (!preview.Allowed) return;
            var response = await _grpcService.ApplyCompositeActionAsync("merge_persons", source, target, Guid.NewGuid().ToString("N"));
            if (response.Success) await ResolveAsync(card, "accepted");
        }
        private async Task ShowSplitDialogAsync(StagingCard card)
        {
            var first = new ComboBox { ItemsSource = _persons, DisplayMemberPath = "Name", PlaceholderText = "Group 1: choose known person (or leave blank for new)" };
            var second = new ComboBox { ItemsSource = _persons, DisplayMemberPath = "Name", PlaceholderText = "Group 2: choose known person (or leave blank for new)" };
            var firstName = new TextBox { PlaceholderText = "Group 1 new-person name" };
            var secondName = new TextBox { PlaceholderText = "Group 2 new-person name" };
            var panel = new StackPanel { Spacing = 8 };
            foreach (var control in new Control[] { first, firstName, second, secondName }) panel.Children.Add(control);
            var dialog = new ContentDialog { Title = "Split into two people", Content = panel, PrimaryButtonText = "Apply split", CloseButtonText = "Cancel", XamlRoot = XamlRoot };
            if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
            object Destination(ComboBox choice, TextBox name) => choice.SelectedItem is PersonItem person ? new { type = "existing", person_id = person.Id } : new { type = "new", name = name.Text.Trim() };
            var resolution = "split:" + JsonSerializer.Serialize(new { destinations = new[] { Destination(first, firstName), Destination(second, secondName) } });
            await ResolveAsync(card, resolution);
        }
        private async Task ResolveAsync(StagingCard card, string resolution)
        {
            var response = await _commandBus.ExecuteAsync(new ResolveStagingCommand(card.Item.Id, resolution));
            if (response.Success) await LoadItemsAsync();
        }
    }
}
