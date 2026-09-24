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

    public partial class PersonsPage : Page
    {
        private readonly IBackendClient _backendClient;
        private readonly UserActionCommandBus _commandBus;
        private List<PersonViewModel> _allPersons = new List<PersonViewModel>();
        private ObservableCollection<PersonViewModel> _filteredPersons = new ObservableCollection<PersonViewModel>();
        private readonly ObservableCollection<PhotoItemViewModel> _selectedPhotos = new();
        private Stream? _activeVideoStream;

        public PersonsPage()
        {
            this.InitializeComponent();
            _backendClient = App.BackendClient;
            _commandBus = new UserActionCommandBus(_backendClient);
            PersonsListView.ItemsSource = _filteredPersons;
            PersonPhotosGridView.ItemsSource = _selectedPhotos;
            MouseWheelScrollHelper.Attach(PersonsListView);
            MouseWheelScrollHelper.Attach(PersonPhotosGridView);
            this.Loaded += PersonsPage_Loaded;
            this.Unloaded += PersonsPage_Unloaded;
        }

        private void PersonsPage_Unloaded(object sender, RoutedEventArgs e)
        {
            AppDataChangeNotifier.ScanCompleted -= OnScanCompleted;
            CloseActiveMedia();
        }

        private async void OnScanCompleted(object? sender, EventArgs e)
        {
            if (IsLoaded)
            {
                await LoadPersonsAsync();
            }
        }

        private async void PersonsPage_Loaded(object sender, RoutedEventArgs e)
        {
            AppDataChangeNotifier.ScanCompleted += OnScanCompleted;
            await LoadPersonsAsync();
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

                Uri? avatarUri = null;
                foreach (var path in selected.Item.PhotoPaths)
                {
                    _selectedPhotos.Add(new PhotoItemViewModel { FilePath = path });

                    if (avatarUri == null)
                    {
                        var ext = Path.GetExtension(path);
                        if (!PhotoItemViewModel.IsVideoExtension(ext) && LocalMediaUriPolicy.TryCreate(path, out var u) && u != null)
                        {
                            avatarUri = u;
                        }
                    }
                }

                if (avatarUri != null)
                {
                    try
                    {
                        PersonAvatarImage.Source = new Microsoft.UI.Xaml.Media.Imaging.BitmapImage(avatarUri) { DecodePixelWidth = 160 };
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
            var selectedSamplePaths = new List<string>();
            var pathInput = new TextBox { PlaceholderText = "Sample photo path(s)...", Margin = new Thickness(0, 0, 0, 8), Width = 300 };
            var browseBtn = new Button { Content = "📁 Browse" };
            var samplesCountText = new TextBlock { Text = "0 sample(s) selected (1–5 recommended)", Margin = new Thickness(0, 4, 0, 4) };
            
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
                picker.FileTypeFilter.Add(".webp");
                picker.FileTypeFilter.Add(".bmp");
                picker.FileTypeFilter.Add(".tiff");
                picker.FileTypeFilter.Add(".tif");

                var files = await picker.PickMultipleFilesAsync();
                if (files != null && files.Count > 0)
                {
                    foreach (var file in files)
                    {
                        if (!selectedSamplePaths.Contains(file.Path, StringComparer.OrdinalIgnoreCase))
                        {
                            selectedSamplePaths.Add(file.Path);
                        }
                    }
                    pathInput.Text = string.Join("; ", selectedSamplePaths);
                    samplesCountText.Text = $"{selectedSamplePaths.Count} sample(s) selected (1–5 recommended)";
                }
            };

            var contentPanel = new StackPanel();
            contentPanel.Children.Add(new TextBlock { Text = "Name", Margin = new Thickness(0, 0, 0, 4) });
            contentPanel.Children.Add(nameInput);
            contentPanel.Children.Add(new TextBlock { Text = "Sample Photo(s) (1–5 multi-angle anchors recommended)", Margin = new Thickness(0, 0, 0, 4) });
            contentPanel.Children.Add(pathPanel);
            contentPanel.Children.Add(samplesCountText);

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
                var textPaths = pathInput.Text
                    .Split(new[] { ';', ',' }, StringSplitOptions.RemoveEmptyEntries)
                    .Select(p => p.Trim())
                    .Where(p => !string.IsNullOrEmpty(p));
                var allSamples = selectedSamplePaths.Union(textPaths, StringComparer.OrdinalIgnoreCase).ToList();

                if (!string.IsNullOrEmpty(name))
                {
                    try
                    {
                        LogToConsole($"Enrolling person '{name}' with {allSamples.Count} sample(s)...");
                        var response = allSamples.Count > 0
                            ? await _backendClient.EnrollPersonAsync(name, allSamples)
                            : await _backendClient.CreatePersonAsync(name, "");
                        if (response.Success)
                        {
                            LogToConsole($"Successfully enrolled person: {name}");
                            await LoadPersonsAsync();
                            await LoadConsoleLogsAsync();
                        }
                        else
                        {
                            LogToConsole($"Failed to enroll person: {response.Message}");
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

            var selectedSamplePaths = new List<string>();
            var pathInput = new TextBox { PlaceholderText = "Select sample image path(s)...", Margin = new Thickness(0, 0, 0, 8), Width = 300 };
            var browseBtn = new Button { Content = "📁 Browse" };
            var samplesCountText = new TextBlock { Text = "0 sample(s) selected", Margin = new Thickness(0, 4, 0, 4) };
            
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
                picker.FileTypeFilter.Add(".webp");
                picker.FileTypeFilter.Add(".bmp");
                picker.FileTypeFilter.Add(".tiff");
                picker.FileTypeFilter.Add(".tif");

                var files = await picker.PickMultipleFilesAsync();
                if (files != null && files.Count > 0)
                {
                    foreach (var file in files)
                    {
                        if (!selectedSamplePaths.Contains(file.Path, StringComparer.OrdinalIgnoreCase))
                        {
                            selectedSamplePaths.Add(file.Path);
                        }
                    }
                    pathInput.Text = string.Join("; ", selectedSamplePaths);
                    samplesCountText.Text = $"{selectedSamplePaths.Count} sample(s) selected";
                }
            };

            var contentPanel = new StackPanel();
            contentPanel.Children.Add(new TextBlock { Text = $"Add new sample photo(s) for {selected.Name}", Margin = new Thickness(0, 0, 0, 8) });
            contentPanel.Children.Add(pathPanel);
            contentPanel.Children.Add(samplesCountText);

            var dialog = new ContentDialog
            {
                Title = "Add Sample Images",
                Content = contentPanel,
                PrimaryButtonText = "Add",
                CloseButtonText = "Cancel",
                DefaultButton = ContentDialogButton.Primary,
                XamlRoot = this.XamlRoot
            };

            var result = await dialog.ShowAsync();
            if (result == ContentDialogResult.Primary)
            {
                var textPaths = pathInput.Text
                    .Split(new[] { ';', ',' }, StringSplitOptions.RemoveEmptyEntries)
                    .Select(p => p.Trim())
                    .Where(p => !string.IsNullOrEmpty(p));
                var allSamples = selectedSamplePaths.Union(textPaths, StringComparer.OrdinalIgnoreCase).ToList();

                if (allSamples.Count > 0)
                {
                    try
                    {
                        LogToConsole($"Adding {allSamples.Count} sample(s) to person ID {selected.Id} ({selected.Name})...");
                        var response = await _backendClient.EnrollPersonAsync(name: null, samplePaths: allSamples, personId: selected.Id);
                        if (response.Success)
                        {
                            LogToConsole($"Successfully added sample photo(s) to person ID {selected.Id}");
                            await LoadPersonsAsync();
                            await LoadConsoleLogsAsync();
                        }
                        else
                        {
                            LogToConsole($"Failed to add sample photo(s): {response.Message}");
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

        private async void PhotoItem_DoubleTapped(object sender, Microsoft.UI.Xaml.Input.DoubleTappedRoutedEventArgs e)
        {
            var border = sender as Border;
            var photo = border?.DataContext as PhotoItemViewModel;
            if (photo == null) return;

            CloseActiveMedia();
            PreviewTitle.Text = photo.Name;
            PreviewOverlay.Visibility = Visibility.Visible;

            if (photo.IsVideo)
            {
                LargePreviewImage.Visibility = Visibility.Collapsed;
                LargePreviewVideo.Visibility = Visibility.Visible;

                var cleanPath = LocalMediaUriPolicy.NormalizePath(photo.FilePath);
                if (string.IsNullOrWhiteSpace(cleanPath) || !File.Exists(cleanPath))
                {
                    StatusText.Text = $"Video unavailable: file not found ({photo.Name})";
                    PreviewOverlay.Visibility = Visibility.Collapsed;
                    return;
                }

                Windows.Media.Core.MediaSource? mediaSource = null;
                if (LocalMediaUriPolicy.TryCreate(cleanPath, out var videoUri) && videoUri != null)
                {
                    try
                    {
                        mediaSource = Windows.Media.Core.MediaSource.CreateFromUri(videoUri);
                    }
                    catch (Exception exUri)
                    {
                        System.Diagnostics.Debug.WriteLine($"[WARN] Uri loading failed: {exUri.Message}");
                    }
                }

                if (mediaSource == null)
                {
                    try
                    {
                        _activeVideoStream = File.Open(cleanPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
                        var randomStream = _activeVideoStream.AsRandomAccessStream();
                        var mime = cleanPath.EndsWith(".webm", StringComparison.OrdinalIgnoreCase) ? "video/webm"
                            : cleanPath.EndsWith(".mkv", StringComparison.OrdinalIgnoreCase) ? "video/x-matroska"
                            : "video/mp4";
                        mediaSource = Windows.Media.Core.MediaSource.CreateFromStream(randomStream, mime);
                    }
                    catch (Exception exStream)
                    {
                        System.Diagnostics.Debug.WriteLine($"[WARN] Stream loading failed: {exStream.Message}");
                        try
                        {
                            var storageFile = await Windows.Storage.StorageFile.GetFileFromPathAsync(cleanPath);
                            mediaSource = Windows.Media.Core.MediaSource.CreateFromStorageFile(storageFile);
                        }
                        catch (Exception exStorage)
                        {
                            System.Diagnostics.Debug.WriteLine($"[WARN] StorageFile loading failed: {exStorage.Message}");
                        }
                    }
                }

                if (mediaSource == null)
                {
                    StatusText.Text = $"Cannot load video source: {photo.Name}";
                    CloseActiveMedia();
                    PreviewOverlay.Visibility = Visibility.Collapsed;
                    return;
                }

                LargePreviewVideo.Source = mediaSource;
                try
                {
                    LargePreviewVideo.MediaPlayer?.Play();
                }
                catch { }
            }
            else
            {
                LargePreviewVideo.Visibility = Visibility.Collapsed;
                LargePreviewImage.Visibility = Visibility.Visible;

                var cleanPath = LocalMediaUriPolicy.NormalizePath(photo.FilePath);
                if (!LocalMediaUriPolicy.TryCreate(cleanPath, out var uri) || uri == null)
                {
                    StatusText.Text = $"Image unavailable: file not found ({photo.Name})";
                    PreviewOverlay.Visibility = Visibility.Collapsed;
                    return;
                }

                try
                {
                    LargePreviewImage.Source = new Microsoft.UI.Xaml.Media.Imaging.BitmapImage(uri) { DecodePixelWidth = 1600 };
                }
                catch (Exception ex)
                {
                    System.Diagnostics.Debug.WriteLine("Image preview error: " + ex.Message);
                    StatusText.Text = $"Failed to load image: {ex.Message}";
                    PreviewOverlay.Visibility = Visibility.Collapsed;
                }
            }
        }

        private void CloseActiveMedia()
        {
            try
            {
                LargePreviewVideo.MediaPlayer?.Pause();
                LargePreviewVideo.Source = null;
            }
            catch { }

            if (_activeVideoStream != null)
            {
                try { _activeVideoStream.Dispose(); } catch { }
                _activeVideoStream = null;
            }

            LargePreviewImage.Source = null;
        }

        private void ClosePreview_Click(object sender, RoutedEventArgs e)
        {
            CloseActiveMedia();
            PreviewOverlay.Visibility = Visibility.Collapsed;
        }

        private void PreviewOverlay_Tapped(object sender, Microsoft.UI.Xaml.Input.TappedRoutedEventArgs e)
        {
            if (ReferenceEquals(e.OriginalSource, PreviewOverlay))
            {
                ClosePreview_Click(sender, e);
            }
        }
    }
}
