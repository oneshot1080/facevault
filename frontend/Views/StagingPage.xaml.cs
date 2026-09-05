using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using FaceVault.Services;

namespace FaceVault.Views
{
    public sealed class StagingCard
    {
        public StagingCard(StagingItemDto item)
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
                "unidentified_group" => ("Unidentified face group", $"{GetInt("member_count")} photos appear to be the same new person. Assign them together or create one person.", "Assign person", "Create person"),
                _ => ("Review item", "This item requires a manual decision.", "Accept", ""),
            };
            if (item.SourceState is "missing" or "replacement_pending")
            {
                PrimaryAction = "Provide source";
                Description = "The original file is unavailable. Choose a replacement image to continue this identity decision.";
            }
            var metrics = new List<string>();
            foreach (var key in new[] { "member_count", "quality_score", "detection_confidence", "distance", "confidence", "signal", "occurrence_count" })
                if (Payload.TryGetProperty(key, out var value)) metrics.Add($"{key.Replace('_', ' ')}: {value}");
            Metrics = string.Join(" • ", metrics);
            var previewUri = StagingPreview.GetFileUri(item);
            if (previewUri is not null) Preview = new BitmapImage(previewUri);
        }
        public StagingItemDto Item { get; }
        public JsonElement Payload { get; }
        public string Title { get; }
        public string Description { get; }
        public string Metrics { get; }
        public string PrimaryAction { get; }
        public string SecondaryAction { get; }
        public BitmapImage? Preview { get; }
        public bool HasPreview => Preview is not null;
        public string PreviewHint => HasPreview ? "Double-click to view the full image" : "Original image is unavailable";
        public string SourceState => Item.SourceState;
        private static readonly HashSet<string> KnownSystemTags = new(StringComparer.OrdinalIgnoreCase)
        { "unidentified", "low_quality", "ambiguous_match", "missing_source", "replacement_pending", "preview_unavailable", "video", "data_error", "scan_result_changed" };
        public string SystemTags => string.Join(", ", Item.Tags.Where(t => KnownSystemTags.Contains(t)).OrderBy(t => t, StringComparer.OrdinalIgnoreCase));
        public bool IsSourceUnavailable => Item.SourceState is "missing" or "replacement_pending";
        public Visibility PreviewVisibility => HasPreview ? Visibility.Visible : Visibility.Collapsed;
        public Visibility MissingPreviewVisibility => HasPreview ? Visibility.Collapsed : Visibility.Visible;
        public Visibility PrimaryVisibility => string.IsNullOrEmpty(PrimaryAction) ? Visibility.Collapsed : Visibility.Visible;
        public Visibility SecondaryVisibility => string.IsNullOrEmpty(SecondaryAction) ? Visibility.Collapsed : Visibility.Visible;
        public string GetString(string name) => Payload.TryGetProperty(name, out var value) ? value.ToString() : "";
        public int GetInt(string name) => Payload.TryGetProperty(name, out var value) && value.TryGetInt32(out var result) ? result : 0;
    }

    public partial class StagingPage : Page
    {
        private readonly IBackendClient _backendClient;
        private readonly UserActionCommandBus _commandBus;
        private readonly ObservableCollection<StagingCard> _items = new();
        private List<PersonDto> _persons = new();
        private int _page;

        public StagingPage()
        {
            InitializeComponent();
            SourceStateFilter.ItemsSource = new[] { "", "missing", "replacement_pending", "data_error", "scan_result_changed" };
            SystemTagFilter.ItemsSource = new[] { "unidentified", "low_quality", "ambiguous_match", "missing_source", "replacement_pending", "preview_unavailable", "video", "data_error", "scan_result_changed" };
            _backendClient = new HttpBackendClient();
            _commandBus = new UserActionCommandBus(_backendClient);
            StagingListView.ItemsSource = _items;
            Unloaded += StagingPage_Unloaded;
        }
        private void StagingPage_Unloaded(object sender, RoutedEventArgs e) =>
            AppDataChangeNotifier.ScanCompleted -= OnScanCompleted;
        private void OnScanCompleted(object? sender, EventArgs e)
        {
            if (IsLoaded)
                _ = LoadItemsAsync();
        }
        private async void Page_Loaded(object sender, RoutedEventArgs e)
        {
            AppDataChangeNotifier.ScanCompleted += OnScanCompleted;
            await LoadItemsAsync();
        }
        private async void RepairRescanButton_Click(object sender, RoutedEventArgs e)
        {
            var originalContent = RepairRescanButton.Content;
            RepairRescanButton.IsEnabled = false;
            try
            {
                var folders = await _backendClient.GetFoldersAsync();
                var config = await _backendClient.GetConfigAsync();
                config.Settings.TryGetValue("output_dir", out var outputDirectory);
                var outputPath = string.IsNullOrWhiteSpace(outputDirectory) ? "" : Path.GetFullPath(outputDirectory);
                var sources = folders.WatchedFolders
                    .Where(path => !string.IsNullOrWhiteSpace(path) && Directory.Exists(path))
                    .Where(path => string.IsNullOrWhiteSpace(outputPath) || !string.Equals(Path.GetFullPath(path), outputPath, StringComparison.OrdinalIgnoreCase))
                    .Distinct(StringComparer.OrdinalIgnoreCase)
                    .ToList();
                if (sources.Count == 0)
                {
                    await new ContentDialog
                    {
                        Title = "No source folders to scan",
                        Content = "Add an existing source folder in Folders before repairing staging paths.",
                        CloseButtonText = "Close",
                        XamlRoot = XamlRoot,
                    }.ShowAsync();
                    return;
                }

                var op = await _backendClient.StartScanAsync(new ScanStartRequest(sources));
                OperationDto? finalProgress = null;
                while (true)
                {
                    var progress = await _backendClient.GetOperationAsync(op.Id);
                    finalProgress = progress;
                    RepairRescanButton.Content = $"Repairing: {progress.Processed}/{progress.Total}";
                    if (progress.Finished || progress.Cancelled)
                        break;
                    await Task.Delay(750);
                }
                await LoadItemsAsync();
                var errors = finalProgress?.Errors ?? 0;
                await new ContentDialog
                {
                    Title = "Repair & rescan complete",
                    Content = errors == 0
                        ? "Source paths were checked and the staging list was refreshed."
                        : $"Source paths were checked. {errors} files could not be processed.",
                    CloseButtonText = "Close",
                    XamlRoot = XamlRoot,
                }.ShowAsync();
            }
            catch (Exception ex)
            {
                await new ContentDialog
                {
                    Title = "Repair & rescan failed",
                    Content = ex.Message,
                    CloseButtonText = "Close",
                    XamlRoot = XamlRoot,
                }.ShowAsync();
            }
            finally
            {
                RepairRescanButton.Content = originalContent;
                RepairRescanButton.IsEnabled = true;
            }
        }
        private async void Preview_DoubleTapped(object sender, DoubleTappedRoutedEventArgs e)
        {
            if (sender is not FrameworkElement { DataContext: StagingCard card } || card.Preview is null) return;
            var image = new Image { Source = card.Preview, Stretch = Stretch.Uniform, MaxWidth = 1000, MaxHeight = 700 };
            var dialog = new ContentDialog
            {
                Title = card.Title,
                Content = new ScrollViewer { Content = image, HorizontalScrollBarVisibility = ScrollBarVisibility.Auto, VerticalScrollBarVisibility = ScrollBarVisibility.Auto },
                CloseButtonText = "Close",
                XamlRoot = XamlRoot,
            };
            await dialog.ShowAsync();
        }
        private async Task LoadItemsAsync()
        {
            _items.Clear();
            _page = 0;
            _persons = (await _backendClient.GetPersonsAsync()).Items.ToList();
            var tags = SystemTagFilter.SelectedItems.Cast<object>().Select(item => item.ToString() ?? "").Where(tag => tag.Length > 0).ToArray();
            var response = await _backendClient.GetStagingItemsAsync(
                "all",
                tags,
                TagModeToggle.IsOn ? "any" : "all",
                SourceStateFilter.SelectedItem?.ToString() ?? "",
                50,
                _page * 50);
            foreach (var item in response.Items) _items.Add(new StagingCard(item));
        }
        private async void LoadMoreButton_Click(object sender, RoutedEventArgs e)
        {
            _page++;
            var tags = SystemTagFilter.SelectedItems.Cast<object>().Select(item => item.ToString() ?? "").Where(tag => tag.Length > 0).ToArray();
            var response = await _backendClient.GetStagingItemsAsync(
                "all",
                tags,
                TagModeToggle.IsOn ? "any" : "all",
                SourceStateFilter.SelectedItem?.ToString() ?? "",
                50,
                _page * 50);
            foreach (var item in response.Items) _items.Add(new StagingCard(item));
        }
        private async void TagFilterChanged(object sender, Microsoft.UI.Xaml.Controls.SelectionChangedEventArgs args)
        {
            if (IsLoaded) await LoadItemsAsync();
        }
        private async void ToggleFilterChanged(object sender, RoutedEventArgs args)
        {
            if (IsLoaded) await LoadItemsAsync();
        }
        private async void ActionButton_Click(object sender, RoutedEventArgs e)
        {
            if (sender is not Button button || button.DataContext is not StagingCard card) return;
            var action = button.Tag?.ToString();
            if (action == "dismiss") await ResolveAsync(card, "ignored");
            else if (action == "primary" && card.PrimaryAction == "Provide source") await ProvideSourceAsync(card);
            else if (action == "primary" && card.Item.ItemType == "suggested_split") await ShowSplitDialogAsync(card);
            else if (action == "primary" && card.Item.ItemType == "suggested_person_merge") await ApplyMergeAsync(card);
            else if ((action == "primary" || action == "secondary") && (card.PrimaryAction == "Assign person" || card.SecondaryAction == "Create person"))
                await ShowPersonDialogAsync(card, action == "secondary");
            else await ResolveAsync(card, "accepted");
        }
        private async Task ProvideSourceAsync(StagingCard card)
        {
            var picker = new Windows.Storage.Pickers.FileOpenPicker();
            var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(App.MainWindow);
            WinRT.Interop.InitializeWithWindow.Initialize(picker, hwnd);
            picker.ViewMode = Windows.Storage.Pickers.PickerViewMode.Thumbnail;
            picker.FileTypeFilter.Add(".jpg"); picker.FileTypeFilter.Add(".jpeg"); picker.FileTypeFilter.Add(".png");
            var file = await picker.PickSingleFileAsync();
            if (file is null) return;
            var check = await _backendClient.CheckStagingReplacementAsync(card.Item.Id, file.Path);
            if (!check.Accepted && !check.ConfirmationRequired)
            {
                await ShowMessageAsync("Replacement rejected", StagingResolutionPolicy.ReplacementRejectedMessage(check.Message));
                return;
            }
            if (check.ConfirmationRequired)
            {
                var confirmation = new ContentDialog { Title = "Confirm replacement", Content = $"Similarity distance: {check.Distance:0.000}. Attach this source?", PrimaryButtonText = "Attach", CloseButtonText = "Cancel", XamlRoot = XamlRoot };
                if (await confirmation.ShowAsync() != ContentDialogResult.Primary) return;
            }
            var response = await _backendClient.AttachStagingReplacementAsync(card.Item.Id, file.Path, check.ConfirmationRequired);
            if (!StagingResolutionPolicy.ShouldReloadAfterReplacement(response))
            {
                // Keep the card visible so the user can pick another source and retry.
                await ShowMessageAsync("Source not attached", StagingResolutionPolicy.ReplacementFailureMessage(card.Item.SourceState));
                return;
            }

            await LoadItemsAsync();
        }
        private Task ShowMessageAsync(string title, string message) => new ContentDialog { Title = title, Content = message, CloseButtonText = "Close", XamlRoot = XamlRoot }.ShowAsync().AsTask();
        private async Task ShowPersonDialogAsync(StagingCard card, bool create)
        {
            var input = new TextBox { PlaceholderText = "Person name" };
            var picker = new ComboBox { ItemsSource = _persons, DisplayMemberPath = "Name", PlaceholderText = "Choose a person" };
            var dialog = new ContentDialog { Title = create ? "Create person" : "Assign person", Content = create ? input : picker, PrimaryButtonText = "Confirm", CloseButtonText = "Cancel", XamlRoot = XamlRoot };
            if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
            if (!StagingResolutionPolicy.TryBuildPersonResolution(
                    create,
                    input.Text,
                    picker.SelectedItem as PersonDto,
                    out var resolution,
                    out var validationError))
            {
                await new ContentDialog
                {
                    Title = "Cannot confirm assignment",
                    Content = validationError,
                    CloseButtonText = "Close",
                    XamlRoot = XamlRoot,
                }.ShowAsync();
                return;
            }
            if (card.Item.ItemType == "bulk_import_onboarding" && !create && picker.SelectedItem is PersonDto target)
            {
                var faceIds = card.Payload.TryGetProperty("face_ids", out var faces)
                    ? faces.EnumerateArray().Where(face => face.TryGetInt32(out _)).Select(face => face.GetInt32())
                    : Enumerable.Empty<int>();
                var assigned = await _backendClient.AssignFacesAsync(faceIds, target.Id);
                if (!assigned.Success)
                {
                    await new ContentDialog
                    {
                        Title = "Assignment failed",
                        Content = StagingResolutionPolicy.FailureMessage(assigned),
                        CloseButtonText = "Close",
                        XamlRoot = XamlRoot,
                    }.ShowAsync();
                    return;
                }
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
            var preview = await _backendClient.PreviewCompositeActionAsync("merge_persons", source, target);
            if (!preview.Allowed) return;
            var response = await _backendClient.ApplyCompositeActionAsync("merge_persons", source, target, Guid.NewGuid().ToString("N"));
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
            object Destination(ComboBox choice, TextBox name) => choice.SelectedItem is PersonDto person ? new { type = "existing", person_id = person.Id } : new { type = "new", name = name.Text.Trim() };
            var resolution = "split:" + JsonSerializer.Serialize(new { destinations = new[] { Destination(first, firstName), Destination(second, secondName) } });
            await ResolveAsync(card, resolution);
        }
        private async Task ResolveAsync(StagingCard card, string resolution)
        {
            var response = await _commandBus.ExecuteAsync(new ResolveStagingCommand(card.Item.Id, resolution));
            if (!StagingResolutionPolicy.ShouldRemoveCard(response))
            {
                await new ContentDialog
                {
                    Title = "Could not resolve staging item",
                    Content = StagingResolutionPolicy.FailureMessage(response),
                    CloseButtonText = "Close",
                    XamlRoot = XamlRoot,
                }.ShowAsync();
                return;
            }

            _items.Remove(card);
            await LoadItemsAsync();
        }
    }
}
