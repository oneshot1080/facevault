// FaceVault/Views/PersonsPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.IO;
using System.Text.Json;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using FaceVault.Services;

namespace FaceVault.Views
{
    public class PersonViewModel : CommunityToolkit.Mvvm.ComponentModel.ObservableObject
    {
        private string _name;
        private bool _isSelected;

        public PersonViewModel(PersonDto item)
        {
            Item = item;
            _name = item.Name;
        }

        public PersonDto Item { get; }
        public int Id => Item.Id;

        public string Name
        {
            get => _name;
            set => SetProperty(ref _name, value);
        }

        public int SampleCount => Item.SampleCount;
        public double DynamicThreshold => Item.DynamicThreshold ?? 0.0;

        public bool IsSelected
        {
            get => _isSelected;
            set => SetProperty(ref _isSelected, value);
        }

        public string DisplayText => $"ID: {Id} | Samples: {SampleCount} | Threshold: {DynamicThreshold:F3}";
    }

    public sealed class ScanActivityItem
    {
        public string Text { get; init; } = "";
    }

    public partial class PersonsPage : Page
    {
        private readonly IBackendClient _backendClient;
        private readonly UserActionCommandBus _commandBus;
        private List<PersonViewModel> _allPersons = new List<PersonViewModel>();
        private ObservableCollection<PersonViewModel> _filteredPersons = new ObservableCollection<PersonViewModel>();
        private readonly ObservableCollection<PhotoItemViewModel> _selectedPhotos = new();
        private readonly ObservableCollection<ScanActivityItem> _scanActivity = new();

        public PersonsPage()
        {
            this.InitializeComponent();
            _backendClient = App.BackendClient;
            _commandBus = new UserActionCommandBus(_backendClient);
            PersonsListView.ItemsSource = _filteredPersons;
            PersonPhotosGridView.ItemsSource = _selectedPhotos;
            ScanActivityList.ItemsSource = _scanActivity;
            this.Loaded += PersonsPage_Loaded;
            this.Unloaded += PersonsPage_Unloaded;
        }

        private void PersonsPage_Unloaded(object sender, RoutedEventArgs e) =>
            AppDataChangeNotifier.ScanCompleted -= OnScanCompleted;

        private async void OnScanCompleted(object? sender, EventArgs e)
        {
            if (IsLoaded)
            {
                await LoadPersonsAsync();
                await LoadScanActivityAsync();
            }
        }

        private async void PersonsPage_Loaded(object sender, RoutedEventArgs e)
        {
            AppDataChangeNotifier.ScanCompleted += OnScanCompleted;
            await LoadPersonsAsync();
            await LoadScanActivityAsync();
        }

        private async Task LoadScanActivityAsync()
        {
            _scanActivity.Clear();
            var events = await _backendClient.GetEventLogAsync("all", limit: 200);
            foreach (var entry in events.Items)
            {
                if (entry.EventType != "photo_organized") continue;
                try
                {
                    using var state = JsonDocument.Parse(entry.AfterState);
                    var root = state.RootElement;
                    var path = root.TryGetProperty("file_path", out var filePath) ? filePath.GetString() : "scanned file";
                    var name = root.TryGetProperty("person_name", out var personName) ? personName.GetString() : "Unknown";
                    var action = root.TryGetProperty("action", out var operation) ? operation.GetString() : "moved";
                    _scanActivity.Add(new ScanActivityItem
                    {
                        Text = $"{System.IO.Path.GetFileName(path)} → {name}{(action == "copied" ? " (copy)" : "")}",
                    });
                }
                catch (JsonException)
                {
                    // Ignore malformed legacy events.
                }
                if (_scanActivity.Count == 200) break;
            }
        }

        private Task LoadConsoleLogsAsync()
        {
            return Task.CompletedTask;
        }

        private void LogToConsole(string message)
        {
            StatusText.Text = message;
        }

        private void PersonsListView_SelectionChanged(object sender, SelectionChangedEventArgs e)
        {
            var selected = PersonsListView.SelectedItem as PersonViewModel;
            DeletePersonButton.IsEnabled = (selected != null);
            AddSampleButton.IsEnabled = (selected != null);

            _selectedPhotos.Clear();
            if (selected != null)
            {
                SelectedPersonNameText.Text = selected.Name;
                SelectedPersonIdText.Text = selected.Id.ToString();
                SelectedPersonSampleCountText.Text = selected.SampleCount.ToString();
                SelectedPersonThresholdText.Text = selected.DynamicThreshold.ToString("F4");

                foreach (var path in selected.Item.PhotoPaths)
                {
                    _selectedPhotos.Add(new PhotoItemViewModel { FilePath = path });
                }

                if (selected.Item.PhotoPaths.Count > 0)
                {
                    try
                    {
                        if (LocalMediaUriPolicy.TryCreate(selected.Item.PhotoPaths[0], out var uri))
                            PersonAvatarImage.Source = new Microsoft.UI.Xaml.Media.Imaging.BitmapImage(uri);
                        else
                            StatusText.Text = "Preview unavailable: source is missing.";
                    }
                    catch
                    {
                        PersonAvatarImage.Source = null;
                    }
                }
                else
                {
                    PersonAvatarImage.Source = null;
                }
            }
            else
            {
                SelectedPersonNameText.Text = "Select a person";
                SelectedPersonIdText.Text = "—";
                SelectedPersonSampleCountText.Text = "—";
                SelectedPersonThresholdText.Text = "—";
                PersonAvatarImage.Source = null;
            }
        }

        private async void AddPersonButton_Click(object sender, RoutedEventArgs e)
        {
            var nameInput = new TextBox { PlaceholderText = "Enter person name...", Margin = new Thickness(0, 0, 0, 12) };
            var pathInput = new TextBox { PlaceholderText = "Optional sample path...", Margin = new Thickness(0, 0, 0, 8), Width = 300 };
            var browseBtn = new Button { Content = "📁 Browse" };
            
            var pathPanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
            pathPanel.Children.Add(pathInput);
            pathPanel.Children.Add(browseBtn);

            browseBtn.Click += async (s, ev) =>
            {
                var picker = new Windows.Storage.Pickers.FileOpenPicker();
                var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(App.MainWindow);
                WinRT.Interop.InitializeWithWindow.Initialize(picker, hwnd);
                picker.ViewMode = Windows.Storage.Pickers.PickerViewMode.Thumbnail;
                picker.SuggestedStartLocation = Windows.Storage.Pickers.PickerLocationId.PicturesLibrary;
                picker.FileTypeFilter.Add(".jpg");
                picker.FileTypeFilter.Add(".jpeg");
                picker.FileTypeFilter.Add(".png");

                var file = await picker.PickSingleFileAsync();
                if (file != null)
                {
                    pathInput.Text = file.Path;
                }
            };

            var contentPanel = new StackPanel();
            contentPanel.Children.Add(new TextBlock { Text = "Name", Margin = new Thickness(0, 0, 0, 4) });
            contentPanel.Children.Add(nameInput);
            contentPanel.Children.Add(new TextBlock { Text = "Sample Image Path (Optional)", Margin = new Thickness(0, 0, 0, 4) });
            contentPanel.Children.Add(pathPanel);

            var dialog = new ContentDialog
            {
                Title = "Add New Person",
                Content = contentPanel,
                PrimaryButtonText = "Create",
                CloseButtonText = "Cancel",
                DefaultButton = ContentDialogButton.Primary,
                XamlRoot = this.XamlRoot
            };

            var result = await dialog.ShowAsync();
            if (result == ContentDialogResult.Primary)
            {
                string name = nameInput.Text.Trim();
                string samplePath = pathInput.Text.Trim();
                if (!string.IsNullOrEmpty(name))
                {
                    try
                    {
                        LogToConsole($"Creating person '{name}'...");
                        var response = await _backendClient.CreatePersonAsync(name, samplePath);
                        if (response.Success)
                        {
                            LogToConsole($"Successfully created person: {name}");
                            await LoadPersonsAsync();
                            await LoadConsoleLogsAsync();
                        }
                        else
                        {
                            LogToConsole($"Failed to create person: {response.Message}");
                        }
                    }
                    catch (Exception ex)
                    {
                        LogToConsole($"Error: {ex.Message}");
                    }
                }
            }
        }

        private async void DeletePersonButton_Click(object sender, RoutedEventArgs e)
        {
            var selected = PersonsListView.SelectedItem as PersonViewModel;
            if (selected == null) return;

            var dialog = new ContentDialog
            {
                Title = "Delete Person",
                Content = $"Are you sure you want to delete {selected.Name}?",
                PrimaryButtonText = "Delete",
                CloseButtonText = "Cancel",
                DefaultButton = ContentDialogButton.Close,
                XamlRoot = this.XamlRoot
            };

            var result = await dialog.ShowAsync();
            if (result == ContentDialogResult.Primary)
            {
                try
                {
                    LogToConsole($"Deleting person ID {selected.Id} ({selected.Name})...");
                    var response = await _commandBus.ExecuteAsync(new DeletePersonCommand(selected.Id));
                    if (response.Success)
                    {
                        LogToConsole($"Successfully deleted person ID {selected.Id}");
                        await LoadPersonsAsync();
                        await LoadConsoleLogsAsync();
                    }
                    else
                    {
                        LogToConsole($"Failed to delete person: {response.Message}");
                    }
                }
                catch (Exception ex)
                {
                    LogToConsole($"Error: {ex.Message}");
                }
            }
        }

        private async void AddSampleButton_Click(object sender, RoutedEventArgs e)
        {
            var selected = PersonsListView.SelectedItem as PersonViewModel;
            if (selected == null) return;

            var pathInput = new TextBox { PlaceholderText = "Select sample image path...", Margin = new Thickness(0, 0, 0, 8), Width = 300 };
            var browseBtn = new Button { Content = "📁 Browse" };
            
            var pathPanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
            pathPanel.Children.Add(pathInput);
            pathPanel.Children.Add(browseBtn);

            browseBtn.Click += async (s, ev) =>
            {
                var picker = new Windows.Storage.Pickers.FileOpenPicker();
                var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(App.MainWindow);
                WinRT.Interop.InitializeWithWindow.Initialize(picker, hwnd);
                picker.ViewMode = Windows.Storage.Pickers.PickerViewMode.Thumbnail;
                picker.SuggestedStartLocation = Windows.Storage.Pickers.PickerLocationId.PicturesLibrary;
                picker.FileTypeFilter.Add(".jpg");
                picker.FileTypeFilter.Add(".jpeg");
                picker.FileTypeFilter.Add(".png");

                var file = await picker.PickSingleFileAsync();
                if (file != null)
                {
                    pathInput.Text = file.Path;
                }
            };

            var contentPanel = new StackPanel();
            contentPanel.Children.Add(new TextBlock { Text = $"Add new sample photo for {selected.Name}", Margin = new Thickness(0, 0, 0, 8) });
            contentPanel.Children.Add(pathPanel);

            var dialog = new ContentDialog
            {
                Title = "Add Sample Image",
                Content = contentPanel,
                PrimaryButtonText = "Add",
                CloseButtonText = "Cancel",
                DefaultButton = ContentDialogButton.Primary,
                XamlRoot = this.XamlRoot
            };

            var result = await dialog.ShowAsync();
            if (result == ContentDialogResult.Primary)
            {
                string samplePath = pathInput.Text.Trim();
                if (!string.IsNullOrEmpty(samplePath))
                {
                    try
                    {
                        LogToConsole($"Adding sample to person ID {selected.Id}...");
                        var response = await _backendClient.AddSampleAsync(selected.Id, samplePath);
                        if (response.Success)
                        {
                            LogToConsole($"Successfully added sample photo to person ID {selected.Id}");
                            await LoadPersonsAsync();
                            await LoadConsoleLogsAsync();
                        }
                        else
                        {
                            LogToConsole($"Failed to add sample: {response.Message}");
                        }
                    }
                    catch (Exception ex)
                    {
                        LogToConsole($"Error: {ex.Message}");
                    }
                }
            }
        }

        private async void SyncFoldersButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                var picker = new Windows.Storage.Pickers.FolderPicker();
                var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(App.MainWindow);
                WinRT.Interop.InitializeWithWindow.Initialize(picker, hwnd);
                picker.SuggestedStartLocation = Windows.Storage.Pickers.PickerLocationId.Downloads;
                picker.FileTypeFilter.Add("*");

                var folder = await picker.PickSingleFolderAsync();
                if (folder != null)
                {
                    LogToConsole($"Starting sync for folder: {folder.Path}...");
                    var op = await _backendClient.StartScanAsync(new ScanStartRequest(new[] { folder.Path }));
                    while (true)
                    {
                        var progress = await _backendClient.GetOperationAsync(op.Id);
                        LogToConsole($"Sync progress: {progress.Processed}/{progress.Total} processed. Current file: {progress.CurrentFile}. {progress.StatusMessage}");
                        if (progress.Finished || progress.Cancelled)
                            break;
                        await Task.Delay(750);
                    }
                    LogToConsole("Sync folders completed successfully!");
                    await LoadPersonsAsync();
                    await LoadConsoleLogsAsync();
                }
            }
            catch (Exception ex)
            {
                LogToConsole($"Sync folders error: {ex.Message}");
            }
        }

        private async Task LoadPersonsAsync()
        {
            try
            {
                var list = await _backendClient.GetPersonsAsync();
                _allPersons = list.Items.Select(x => new PersonViewModel(x)).ToList();
                ApplyFilter();
                UpdateMergeButtonState();
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error: {ex.Message}";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 239, 68, 68));
            }
        }

        private void ApplyFilter()
        {
            var query = SearchBox.Text ?? "";
            var filtered = _allPersons.Where(p => p.Name.Contains(query, StringComparison.OrdinalIgnoreCase)).ToList();

            _filteredPersons.Clear();
            foreach (var p in filtered)
            {
                _filteredPersons.Add(p);
            }
        }

        private void SearchBox_TextChanged(object sender, TextChangedEventArgs e)
        {
            ApplyFilter();
        }

        private void MergeCheckBox_Changed(object sender, RoutedEventArgs e)
        {
            // Keep the view-model selection state authoritative. The Checked /
            // Unchecked event can run before x:Bind propagates IsChecked, so
            // relying on the generated binding alone leaves Merge disabled.
            if (sender is CheckBox checkBox && checkBox.DataContext is PersonViewModel person)
                person.IsSelected = checkBox.IsChecked == true;

            UpdateMergeButtonState();
        }

        private async void ForceRescanButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                var picker = new Windows.Storage.Pickers.FolderPicker();
                var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(App.MainWindow);
                WinRT.Interop.InitializeWithWindow.Initialize(picker, hwnd);
                picker.SuggestedStartLocation = Windows.Storage.Pickers.PickerLocationId.Downloads;
                picker.FileTypeFilter.Add("*");
                var folder = await picker.PickSingleFolderAsync();
                if (folder == null) return;

                var config = await _backendClient.GetConfigAsync();
                var outputDir = config.Settings.TryGetValue("output_dir", out var configuredOutput)
                    ? configuredOutput : string.Empty;
                if (!string.IsNullOrWhiteSpace(outputDir) && PathsOverlap(folder.Path, outputDir))
                {
                    LogToConsole("Force rescan cancelled: the selected folder is the configured output directory.");
                    return;
                }

                var dialog = new ContentDialog
                {
                    Title = "Force Rescan (replace recognition)",
                    Content = "Old recognition results for files in this folder will be deleted and rebuilt. This cannot be undone. Continue?",
                    PrimaryButtonText = "Delete and rescan",
                    CloseButtonText = "Cancel",
                    DefaultButton = ContentDialogButton.Close,
                    XamlRoot = this.XamlRoot
                };
                if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;

                LogToConsole($"Starting force rescan for folder: {folder.Path}...");
                var op = await _backendClient.StartScanAsync(new ScanStartRequest(new[] { folder.Path }, forceReprocess: true));
                while (true)
                {
                    var progress = await _backendClient.GetOperationAsync(op.Id);
                    LogToConsole($"Force rescan progress: {progress.Processed}/{progress.Total} processed. Current file: {progress.CurrentFile}. {progress.StatusMessage}");
                    if (progress.Finished || progress.Cancelled)
                        break;
                    await Task.Delay(750);
                }
                LogToConsole("Force rescan completed successfully!");
                await LoadPersonsAsync();
                await LoadScanActivityAsync();
            }
            catch (Exception ex)
            {
                LogToConsole($"Force rescan error: {ex.Message}");
            }
        }

        private static bool PathsOverlap(string left, string right)
        {
            try
            {
                var a = Path.GetFullPath(left).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                var b = Path.GetFullPath(right).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                return string.Equals(a, b, StringComparison.OrdinalIgnoreCase)
                    || a.StartsWith(b + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase)
                    || b.StartsWith(a + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);
            }
            catch { return false; }
        }

        private void UpdateMergeButtonState()
        {
            int selectedCount = _allPersons.Count(p => p.IsSelected);
            MergeButton.IsEnabled = (selectedCount == 2);
        }

        private async void RenameTextBox_LostFocus(object sender, RoutedEventArgs e)
        {
            if (sender is TextBox textBox && textBox.DataContext is PersonViewModel vm)
            {
                await RenamePersonHelperAsync(vm, textBox.Text);
            }
        }

        private async void RenameTextBox_KeyDown(object sender, KeyRoutedEventArgs e)
        {
            if (e.Key == Windows.System.VirtualKey.Enter && sender is TextBox textBox && textBox.DataContext is PersonViewModel vm)
            {
                await RenamePersonHelperAsync(vm, textBox.Text);
                FocusManager.TryMoveFocus(FocusNavigationDirection.Next);
                e.Handled = true;
            }
        }

        private async Task RenamePersonHelperAsync(PersonViewModel vm, string newName)
        {
            if (string.IsNullOrWhiteSpace(newName) || newName == vm.Item.Name)
            {
                return;
            }

            try
            {
                StatusText.Text = $"Renaming {vm.Item.Name} to {newName}...";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 245, 158, 11));
                
                var response = await _commandBus.ExecuteAsync(new RenamePersonCommand(vm.Id, newName));
                if (response.Success)
                {
                    vm.Name = newName;
                    StatusText.Text = $"Successfully renamed to {newName}";
                    StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 16, 185, 129));
                    await LoadConsoleLogsAsync();
                    await LoadPersonsAsync();
                }
                else
                {
                    StatusText.Text = $"Failed: {response.Message}";
                    StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 239, 68, 68));
                }
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error: {ex.Message}";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 239, 68, 68));
            }
        }

        private async void MergeButton_Click(object sender, RoutedEventArgs e)
        {
            var selected = _allPersons.Where(p => p.IsSelected).ToList();
            if (selected.Count != 2) return;

            // Do not silently infer direction from selection order. Ask the
            // user to confirm which identity is the source and which survives.
            var source = selected[0];
            var target = selected[1];
            var direction = new ComboBox { Header = "Merge source (will be archived)", ItemsSource = selected, DisplayMemberPath = "Name", SelectedIndex = 0 };
            var survivor = new ComboBox { Header = "Merge target (will survive)", ItemsSource = selected, DisplayMemberPath = "Name", SelectedIndex = 1, Margin = new Thickness(0, 12, 0, 0) };
            var directionPanel = new StackPanel { Children = { direction, survivor } };
            var directionDialog = new ContentDialog {
                Title = "Choose merge direction",
                Content = directionPanel,
                PrimaryButtonText = "Continue",
                CloseButtonText = "Cancel",
                DefaultButton = ContentDialogButton.Primary,
                XamlRoot = this.XamlRoot
            };
            if (await directionDialog.ShowAsync() != ContentDialogResult.Primary || direction.SelectedItem == survivor.SelectedItem)
            {
                StatusText.Text = "Merge cancelled: choose two different source and target identities.";
                return;
            }
            source = (PersonViewModel)direction.SelectedItem;
            target = (PersonViewModel)survivor.SelectedItem;

            try
            {
                StatusText.Text = $"Previewing merge {source.Name} into {target.Name}...";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 245, 158, 11));

                var preview = await _commandBus.SendAsync(new PreviewCompositeActionCommand(
                    "merge_persons", source.Id, target.Id));
                if (!preview.Allowed)
                {
                    StatusText.Text = $"Merge preview rejected: {preview.Message}";
                    return;
                }

                var previewDialog = new ContentDialog
                {
                    Title = "Review merge preview",
                    Content = new ScrollViewer
                    {
                        MaxHeight = 420,
                        Content = new TextBlock
                        {
                            Text = $"{preview.Message}\n\n{preview.PreviewJson}",
                            TextWrapping = TextWrapping.Wrap,
                            FontFamily = new Microsoft.UI.Xaml.Media.FontFamily("Consolas")
                        }
                    },
                    PrimaryButtonText = "Apply: move subclusters → merge person → audit",
                    CloseButtonText = "Cancel",
                    DefaultButton = ContentDialogButton.Close,
                    XamlRoot = this.XamlRoot
                };

                if (await previewDialog.ShowAsync() != ContentDialogResult.Primary)
                {
                    StatusText.Text = "Merge cancelled after preview.";
                    return;
                }

                StatusText.Text = $"Applying merge {source.Name} into {target.Name}...";
                var response = await _commandBus.SendAsync(new ApplyCompositeActionCommand(
                    "merge_persons", source.Id, target.Id, Guid.NewGuid().ToString("N")));
                if (response.Success)
                {
                    StatusText.Text = $"Merged {source.Name} -> {target.Name} successfully.";
                    StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 16, 185, 129));
                    await LoadPersonsAsync();
                    await LoadConsoleLogsAsync();
                }
                else
                {
                    StatusText.Text = $"Merge failed: {response.Message}";
                    StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 239, 68, 68));
                }
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error: {ex.Message}";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 239, 68, 68));
            }
        }

        private void PhotoItem_DoubleTapped(object sender, Microsoft.UI.Xaml.Input.DoubleTappedRoutedEventArgs e)
        {
            var border = sender as Border;
            var photo = border?.DataContext as PhotoItemViewModel;
            if (photo != null)
            {
                PreviewTitle.Text = photo.Name;
                PreviewOverlay.Visibility = Visibility.Visible;
                
                if (photo.IsVideo)
                {
                    LargePreviewImage.Visibility = Visibility.Collapsed;
                    LargePreviewVideo.Visibility = Visibility.Visible;
                    try
                    {
                        if (!LocalMediaUriPolicy.TryCreate(photo.FilePath, out var uri))
                        {
                            StatusText.Text = "Preview unavailable: source is missing.";
                            PreviewOverlay.Visibility = Visibility.Collapsed;
                            return;
                        }
                        LargePreviewVideo.Source = Windows.Media.Core.MediaSource.CreateFromUri(uri);
                        LargePreviewVideo.MediaPlayer.Play();
                    }
                    catch (Exception ex)
                    {
                        System.Diagnostics.Debug.WriteLine("Video preview error: " + ex.Message);
                    }
                }
                else
                {
                    LargePreviewVideo.Visibility = Visibility.Collapsed;
                    LargePreviewImage.Visibility = Visibility.Visible;
                    try
                    {
                        if (!LocalMediaUriPolicy.TryCreate(photo.FilePath, out var uri))
                        {
                            StatusText.Text = "Preview unavailable: source is missing.";
                            PreviewOverlay.Visibility = Visibility.Collapsed;
                            return;
                        }
                        LargePreviewImage.Source = new Microsoft.UI.Xaml.Media.Imaging.BitmapImage(uri);
                    }
                    catch (Exception ex)
                    {
                        System.Diagnostics.Debug.WriteLine("Image preview error: " + ex.Message);
                    }
                }
            }
        }

        private void ClosePreview_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                LargePreviewVideo.MediaPlayer?.Pause();
                LargePreviewVideo.Source = null;
            }
            catch {}
            PreviewOverlay.Visibility = Visibility.Collapsed;
        }
    }
}
