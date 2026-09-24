using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using FaceVault.Services;

namespace FaceVault.Views
{
    public sealed class StagingCard : INotifyPropertyChanged
    {
        public event PropertyChangedEventHandler? PropertyChanged;
        private bool _isSelected;
        public bool IsSelected
        {
            get => _isSelected;
            set
            {
                if (_isSelected != value)
                {
                    _isSelected = value;
                    PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(IsSelected)));
                }
            }
        }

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
                "merge_suggestion" => (
                    string.IsNullOrEmpty(GetString("target_person_name"))
                        ? "Smart merge suggestion"
                        : $"Smart merge suggestion: {GetString("target_person_name")}",
                    $"Cluster with {GetInt("member_count")} photo(s) matches {GetString("target_person_name")}. Merge into person?",
                    "Gộp ngay",
                    ""),
                _ => ("Review item", "This item requires a manual decision.", "Accept", ""),
            };
            if (item.SourceState is "missing" or "replacement_pending")
            {
                PrimaryAction = "Provide source";
                Description = "The original file is unavailable. Choose a replacement image to continue this identity decision.";
            }
            var metrics = new List<string>();
            foreach (var key in new[] { "target_person_name", "similarity_percentage", "member_count", "quality_score", "detection_confidence", "distance", "confidence", "signal", "occurrence_count" })
                if (Payload.TryGetProperty(key, out var value)) metrics.Add($"{key.Replace('_', ' ')}: {value}");
            Metrics = string.Join(" • ", metrics);
            var previewUri = StagingPreview.GetFileUri(item);
            if (previewUri is null && !IsVideo && HasOriginalFile)
            {
                previewUri = StagingPreview.GetFileUri(OriginalPath);
            }
            if (previewUri is not null)
            {
                Preview = new BitmapImage(previewUri)
                {
                    DecodePixelWidth = 320,
                };
            }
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
        public string OriginalPath => GetString("original_path");
        public bool HasOriginalFile => !string.IsNullOrWhiteSpace(OriginalPath) && File.Exists(OriginalPath);
        public bool IsVideo => (Payload.TryGetProperty("is_video", out var v) && v.GetBoolean())
            || VideoExtensions.Contains(Path.GetExtension(OriginalPath))
            || VideoExtensions.Contains(Path.GetExtension(Item.PreviewPath))
            || Item.Tags.Contains("video");
        public Visibility VideoBadgeVisibility => IsVideo ? Visibility.Visible : Visibility.Collapsed;
        public string PreviewHint => IsVideo
            ? "Double-click to preview video"
            : (HasPreview || HasOriginalFile ? "Double-click to view full original image" : "Original image is unavailable");
        public string SourceState => Item.SourceState;
        private static readonly HashSet<string> VideoExtensions = new(StringComparer.OrdinalIgnoreCase)
        { ".mp4", ".mov", ".avi", ".mkv", ".flv", ".webm", ".wmv", ".m4v", ".mpg", ".mpeg", ".3gp" };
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
        private bool _isBatchUpdatingSelection;

        public StagingPage()
        {
            InitializeComponent();
            ItemTypeFilter.ItemsSource = StagingFilterPolicy.RecognizedFilterTypes;
            ItemTypeFilter.SelectedIndex = 0;
            SourceStateFilter.ItemsSource = new[] { "", "missing", "replacement_pending", "data_error", "scan_result_changed" };
            SystemTagFilter.ItemsSource = new[] { "unidentified", "low_quality", "ambiguous_match", "missing_source", "replacement_pending", "preview_unavailable", "video", "data_error", "scan_result_changed" };
            _backendClient = App.BackendClient;
            _commandBus = new UserActionCommandBus(_backendClient);
            StagingListView.ItemsSource = _items;
            MouseWheelScrollHelper.Attach(StagingListView);
            Unloaded += StagingPage_Unloaded;
        }
        private void StagingPage_Unloaded(object sender, RoutedEventArgs e) =>
            AppDataChangeNotifier.ScanCompleted -= OnScanCompleted;
        private void OnScanCompleted(object? sender, EventArgs e)
        {
            if (IsLoaded)
                _ = LoadItemsAsync();
        }
        protected override async void OnNavigatedTo(Microsoft.UI.Xaml.Navigation.NavigationEventArgs e)
        {
            base.OnNavigatedTo(e);
            await LoadItemsAsync();
        }
        private async void Page_Loaded(object sender, RoutedEventArgs e)
        {
            AppDataChangeNotifier.ScanCompleted += OnScanCompleted;
            await LoadItemsAsync();
        }
        private async void ReloadButton_Click(object sender, RoutedEventArgs e)
        {
            await LoadItemsAsync();
        }
        private async void AutoClassifyButton_Click(object sender, RoutedEventArgs e)
        {
            var originalContent = AutoClassifyButton.Content;
            AutoClassifyButton.IsEnabled = false;
            AutoClassifyButton.Content = "Classifying...";
            try
            {
                var result = await _commandBus.ExecuteAsync(new AutoClassifyStagingCommand());
                await LoadItemsAsync();
                if (result.ClassifiedCount > 0)
                {
                    await new ContentDialog
                    {
                        Title = "Auto-classification complete",
                        Content = $"Successfully auto-classified {result.ClassifiedCount} item(s) to known persons.\n\n{result.RemainingCount} item(s) remaining for manual review.",
                        CloseButtonText = "Close",
                        XamlRoot = XamlRoot
                    }.ShowAsync();
                }
                else
                {
                    await new ContentDialog
                    {
                        Title = "Auto-classification complete",
                        Content = "No staging items matched current persons closely enough. You can continue reviewing them manually.",
                        CloseButtonText = "Close",
                        XamlRoot = XamlRoot
                    }.ShowAsync();
                }
            }
            catch (Exception ex)
            {
                await new ContentDialog
                {
                    Title = "Auto-classify failed",
                    Content = ex.Message,
                    CloseButtonText = "Close",
                    XamlRoot = XamlRoot
                }.ShowAsync();
            }
            finally
            {
                AutoClassifyButton.Content = originalContent;
                AutoClassifyButton.IsEnabled = true;
            }
        }
        private async void ApproveAllSuggestionsButton_Click(object sender, RoutedEventArgs e)
        {
            var originalContent = ApproveAllSuggestionsButton.Content;
            ApproveAllSuggestionsButton.IsEnabled = false;
            ApproveAllSuggestionsButton.Content = "Approving...";
            try
            {
                var result = await _backendClient.ApproveAllMergeSuggestionsAsync();
                await LoadItemsAsync();
                if (result.Success)
                {
                    await ShowMessageAsync("Suggestions approved", "All pending smart merge suggestions were successfully approved.");
                }
                else
                {
                    await ShowMessageAsync("Operation failed", result.Message);
                }
            }
            catch (Exception ex)
            {
                await ShowMessageAsync("Operation failed", ex.Message);
            }
            finally
            {
                ApproveAllSuggestionsButton.IsEnabled = true;
                ApproveAllSuggestionsButton.Content = originalContent;
            }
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
                        Content = "Add an existing source folder in Scan Sources before repairing staging paths.",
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
            if (sender is not FrameworkElement { DataContext: StagingCard card }) return;

            if (card.IsVideo)
            {
                var videoPath = card.OriginalPath;
                if (!File.Exists(videoPath) && !string.IsNullOrWhiteSpace(videoPath))
                {
                    if (videoPath.Contains(@"\Downloads\TONG_HOP_ANH\", StringComparison.OrdinalIgnoreCase))
                    {
                        var alt = videoPath.Replace(@"\Downloads\TONG_HOP_ANH\", @"\TONG_HOP_ANH\", StringComparison.OrdinalIgnoreCase);
                        if (File.Exists(alt)) videoPath = alt;
                    }
                }

                if (string.IsNullOrWhiteSpace(videoPath) || !File.Exists(videoPath))
                {
                    var missingDialog = new ContentDialog
                    {
                        Title = "Video preview unavailable",
                        Content = new TextBlock
                        {
                            Text = $"Original video file could not be found on disk:\n\n{card.OriginalPath}",
                            TextWrapping = TextWrapping.Wrap
                        },
                        CloseButtonText = "Close",
                        XamlRoot = XamlRoot
                    };
                    await missingDialog.ShowAsync();
                    return;
                }

                var cleanPath = videoPath.StartsWith(@"\\?\") ? videoPath.Substring(4) : videoPath;

                var mediaElement = new MediaPlayerElement
                {
                    AreTransportControlsEnabled = true,
                    AutoPlay = true,
                    Stretch = Stretch.Uniform,
                    MaxWidth = 1100,
                    MaxHeight = 650,
                    HorizontalAlignment = HorizontalAlignment.Stretch,
                    VerticalAlignment = VerticalAlignment.Stretch,
                };

                var errorInfoBar = new InfoBar
                {
                    Severity = InfoBarSeverity.Error,
                    IsOpen = false,
                    Margin = new Thickness(0, 4, 0, 4),
                };

                Stream? openedStream = null;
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
                        openedStream = File.Open(cleanPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
                        var randomStream = openedStream.AsRandomAccessStream();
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
                    await ShowMessageAsync("Video preview error", "Cannot load video source for: " + cleanPath);
                    openedStream?.Dispose();
                    return;
                }

                mediaElement.Source = mediaSource;

                mediaElement.Loaded += (s, e) =>
                {
                    try
                    {
                        mediaElement.MediaPlayer?.Play();
                    }
                    catch { }
                };

                mediaElement.MediaPlayer.MediaOpened += (sender, args) =>
                {
                    App.MainWindow?.DispatcherQueue?.TryEnqueue(() =>
                    {
                        try
                        {
                            mediaElement.MediaPlayer?.Play();
                        }
                        catch { }
                    });
                };

                mediaElement.MediaPlayer.MediaFailed += (sender, args) =>
                {
                    App.MainWindow?.DispatcherQueue?.TryEnqueue(() =>
                    {
                        errorInfoBar.Title = "Playback issue";
                        var detail = string.IsNullOrWhiteSpace(args.ErrorMessage)
                            ? $"Cannot play this video format ({args.Error})"
                            : $"{args.ErrorMessage} ({args.Error})";
                        errorInfoBar.Message = $"{detail}. You can click 'Open in default media player' below to play with an external player.";
                        errorInfoBar.IsOpen = true;
                    });
                };

                var videoContainer = new Grid
                {
                    MinWidth = 720,
                    MinHeight = 440,
                    MaxWidth = 1100,
                    MaxHeight = 700
                };
                videoContainer.Children.Add(mediaElement);

                var toolbar = new StackPanel
                {
                    Orientation = Orientation.Horizontal,
                    Spacing = 10,
                    HorizontalAlignment = HorizontalAlignment.Left
                };

                var playButton = new Button
                {
                    Content = new StackPanel
                    {
                        Orientation = Orientation.Horizontal,
                        Spacing = 6,
                        Children =
                        {
                            new FontIcon { Glyph = "\uE768", FontSize = 14 },
                            new TextBlock { Text = "Play" }
                        }
                    }
                };
                playButton.Click += (s, e) => mediaElement.MediaPlayer?.Play();

                var pauseButton = new Button
                {
                    Content = new StackPanel
                    {
                        Orientation = Orientation.Horizontal,
                        Spacing = 6,
                        Children =
                        {
                            new FontIcon { Glyph = "\uE769", FontSize = 14 },
                            new TextBlock { Text = "Pause" }
                        }
                    }
                };
                pauseButton.Click += (s, e) => mediaElement.MediaPlayer?.Pause();

                var externalButton = new Button
                {
                    Content = new StackPanel
                    {
                        Orientation = Orientation.Horizontal,
                        Spacing = 6,
                        Children =
                        {
                            new FontIcon { Glyph = "\uE7AC", FontSize = 14 },
                            new TextBlock { Text = "Open in default media player" }
                        }
                    }
                };
                externalButton.Click += (s, e) =>
                {
                    try
                    {
                        System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo
                        {
                            FileName = cleanPath,
                            UseShellExecute = true
                        });
                    }
                    catch { }
                };

                toolbar.Children.Add(playButton);
                toolbar.Children.Add(pauseButton);
                toolbar.Children.Add(externalButton);

                var rootStack = new StackPanel { Spacing = 8, MinWidth = 720, MaxWidth = 1100 };
                rootStack.Children.Add(errorInfoBar);
                rootStack.Children.Add(videoContainer);
                rootStack.Children.Add(toolbar);
                rootStack.Children.Add(new TextBlock
                {
                    Text = cleanPath,
                    FontSize = 11,
                    Foreground = (Brush)Application.Current.Resources["TextSecondaryBrush"],
                    TextWrapping = TextWrapping.Wrap
                });

                var videoDialog = new ContentDialog
                {
                    Title = $"{card.Title} — {Path.GetFileName(cleanPath)}",
                    Content = rootStack,
                    PrimaryButtonText = "Open file location",
                    CloseButtonText = "Close",
                    XamlRoot = XamlRoot
                };

                videoDialog.Closed += (s, args) =>
                {
                    try
                    {
                        mediaElement.MediaPlayer?.Pause();
                        mediaElement.Source = null;
                        openedStream?.Dispose();
                    }
                    catch { }
                };

                var dialogResult = await videoDialog.ShowAsync();
                if (dialogResult == ContentDialogResult.Primary)
                {
                    try
                    {
                        System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo
                        {
                            FileName = "explorer.exe",
                            Arguments = $"/select,\"{videoPath}\"",
                            UseShellExecute = true
                        });
                    }
                    catch { }
                }
            }
            else
            {
                var originalPath = card.HasOriginalFile ? card.OriginalPath : null;
                var hasOriginal = !string.IsNullOrWhiteSpace(originalPath) && File.Exists(originalPath);

                BitmapImage? fullImageSource = null;
                if (hasOriginal && !string.IsNullOrEmpty(originalPath) && LocalMediaUriPolicy.TryCreate(originalPath, out var fullUri))
                {
                    try
                    {
                        fullImageSource = new BitmapImage(fullUri) { DecodePixelWidth = 1600 };
                    }
                    catch { }
                }

                var cropSource = card.Preview;

                if (fullImageSource == null && cropSource == null)
                {
                    var noImgDialog = new ContentDialog
                    {
                        Title = "Image unavailable",
                        Content = new TextBlock
                        {
                            Text = $"Original image cannot be found on disk:\n\n{card.OriginalPath}",
                            TextWrapping = TextWrapping.Wrap
                        },
                        CloseButtonText = "Close",
                        XamlRoot = XamlRoot
                    };
                    await noImgDialog.ShowAsync();
                    return;
                }

                var previewImage = new Image
                {
                    Source = fullImageSource ?? cropSource,
                    Stretch = Stretch.Uniform,
                    MaxWidth = 1100,
                    MaxHeight = 650
                };

                var scrollViewer = new ScrollViewer
                {
                    Content = previewImage,
                    HorizontalScrollBarVisibility = ScrollBarVisibility.Auto,
                    VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                    MinZoomFactor = 0.5f,
                    MaxZoomFactor = 4.0f,
                    ZoomMode = ZoomMode.Enabled,
                    HorizontalAlignment = HorizontalAlignment.Center,
                    VerticalAlignment = VerticalAlignment.Center,
                    MaxHeight = 650,
                    MaxWidth = 1100
                };

                var rootPanel = new StackPanel
                {
                    Spacing = 10,
                    MinWidth = 600,
                    MaxWidth = 1100
                };

                if (fullImageSource != null && cropSource != null)
                {
                    var modeBar = new StackPanel
                    {
                        Orientation = Orientation.Horizontal,
                        Spacing = 16,
                        HorizontalAlignment = HorizontalAlignment.Left
                    };

                    var fullRadio = new RadioButton
                    {
                        Content = "Full photo (Ảnh gốc toàn cảnh)",
                        IsChecked = true
                    };
                    var cropRadio = new RadioButton
                    {
                        Content = "Face crop (Khuôn mặt cắt)",
                        IsChecked = false
                    };

                    fullRadio.Checked += (s, args) => { previewImage.Source = fullImageSource; };
                    cropRadio.Checked += (s, args) => { previewImage.Source = cropSource; };

                    modeBar.Children.Add(fullRadio);
                    modeBar.Children.Add(cropRadio);
                    rootPanel.Children.Add(modeBar);
                }

                rootPanel.Children.Add(scrollViewer);

                if (hasOriginal)
                {
                    rootPanel.Children.Add(new TextBlock
                    {
                        Text = originalPath,
                        FontSize = 11,
                        Foreground = (Brush)Application.Current.Resources["TextSecondaryBrush"],
                        TextWrapping = TextWrapping.Wrap
                    });
                }

                var imageDialog = new ContentDialog
                {
                    Title = $"{card.Title} — {(hasOriginal ? Path.GetFileName(originalPath) : "Preview")}",
                    Content = rootPanel,
                    PrimaryButtonText = hasOriginal ? "Open file location" : "",
                    CloseButtonText = "Close",
                    XamlRoot = XamlRoot
                };

                var res = await imageDialog.ShowAsync();
                if (res == ContentDialogResult.Primary && hasOriginal && !string.IsNullOrEmpty(originalPath))
                {
                    try
                    {
                        System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo
                        {
                            FileName = "explorer.exe",
                            Arguments = $"/select,\"{originalPath}\"",
                            UseShellExecute = true
                        });
                    }
                    catch { }
                }
            }
        }
        private async Task LoadItemsAsync()
        {
            if (LoadingRing != null)
            {
                LoadingRing.IsActive = true;
                LoadingRing.Visibility = Visibility.Visible;
            }
            if (ReloadButton != null)
            {
                ReloadButton.IsEnabled = false;
            }
            if (EmptyStatePanel != null)
            {
                EmptyStatePanel.Visibility = Visibility.Collapsed;
            }

            try
            {
                _items.Clear();
                _page = 0;
                _persons = (await _backendClient.GetPersonsAsync()).Items.ToList();
                var tags = SystemTagFilter.SelectedItems.Cast<object>().Select(item => item.ToString() ?? "").Where(tag => tag.Length > 0).ToArray();
                var filterType = ItemTypeFilter?.SelectedItem?.ToString();
                if (string.IsNullOrWhiteSpace(filterType) || !StagingFilterPolicy.IsRecognizedFilterType(filterType))
                {
                    filterType = "all";
                }
                var response = await _backendClient.GetStagingItemsAsync(
                    filterType,
                    tags,
                    TagModeToggle.IsOn ? "any" : "all",
                    SourceStateFilter.SelectedItem?.ToString() ?? "",
                    50,
                    _page * 50);
                foreach (var item in response.Items) _items.Add(new StagingCard(item));
                UpdateBatchSelectionState();

                if (EmptyStatePanel != null)
                {
                    EmptyStatePanel.Visibility = _items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
                }
            }
            catch (Exception ex)
            {
                System.Diagnostics.Debug.WriteLine($"[ERROR] Failed to load staging items: {ex.Message}");
                if (EmptyStatePanel != null)
                {
                    EmptyStatePanel.Visibility = _items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
                }
            }
            finally
            {
                if (LoadingRing != null)
                {
                    LoadingRing.IsActive = false;
                    LoadingRing.Visibility = Visibility.Collapsed;
                }
                if (ReloadButton != null)
                {
                    ReloadButton.IsEnabled = true;
                }
            }
        }
        private async void LoadMoreButton_Click(object sender, RoutedEventArgs e)
        {
            try
            {
                _page++;
                var tags = SystemTagFilter.SelectedItems.Cast<object>().Select(item => item.ToString() ?? "").Where(tag => tag.Length > 0).ToArray();
                var filterType = ItemTypeFilter?.SelectedItem?.ToString();
                if (string.IsNullOrWhiteSpace(filterType) || !StagingFilterPolicy.IsRecognizedFilterType(filterType))
                {
                    filterType = "all";
                }
                var response = await _backendClient.GetStagingItemsAsync(
                    filterType,
                    tags,
                    TagModeToggle.IsOn ? "any" : "all",
                    SourceStateFilter.SelectedItem?.ToString() ?? "",
                    50,
                    _page * 50);
                foreach (var item in response.Items) _items.Add(new StagingCard(item));
                UpdateBatchSelectionState();

                if (EmptyStatePanel != null)
                {
                    EmptyStatePanel.Visibility = _items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
                }
            }
            catch (Exception ex)
            {
                System.Diagnostics.Debug.WriteLine($"[ERROR] Failed to load more staging items: {ex.Message}");
            }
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
            try
            {
                if (action == "dismiss")
                {
                    if (card.Item.ItemType == "merge_suggestion")
                    {
                        var res = await _backendClient.DismissMergeSuggestionAsync(card.Item.Id);
                        if (res.Success)
                        {
                            _items.Remove(card);
                            UpdateBatchSelectionState();
                            if (EmptyStatePanel != null)
                            {
                                EmptyStatePanel.Visibility = _items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
                            }
                        }
                        else
                        {
                            await ShowMessageAsync("Dismiss failed", res.Message);
                        }
                    }
                    else
                    {
                        await ResolveAsync(card, "ignored");
                    }
                }
                else if (action == "primary" && card.Item.ItemType == "merge_suggestion")
                {
                    var res = await _backendClient.ApproveMergeSuggestionAsync(card.Item.Id);
                    if (res.Success)
                    {
                        _items.Remove(card);
                        UpdateBatchSelectionState();
                        if (EmptyStatePanel != null)
                        {
                            EmptyStatePanel.Visibility = _items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
                        }
                    }
                    else
                    {
                        await ShowMessageAsync("Merge failed", res.Message);
                    }
                }
                else if (action == "primary" && card.PrimaryAction == "Provide source") await ProvideSourceAsync(card);
                else if (action == "primary" && card.Item.ItemType == "suggested_split") await ShowSplitDialogAsync(card);
                else if (action == "primary" && card.Item.ItemType == "suggested_person_merge") await ApplyMergeAsync(card);
                else if ((action == "primary" || action == "secondary") && (card.PrimaryAction == "Assign person" || card.SecondaryAction == "Create person"))
                    await ShowPersonDialogAsync(card, action == "secondary");
                else await ResolveAsync(card, "accepted");
            }
            catch (Exception ex)
            {
                await ShowMessageAsync("Operation failed", ex.Message);
            }
        }
        private async Task ProvideSourceAsync(StagingCard card)
        {
            var picker = new Windows.Storage.Pickers.FileOpenPicker();
            var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(App.MainWindow);
            WinRT.Interop.InitializeWithWindow.Initialize(picker, hwnd);
            picker.ViewMode = Windows.Storage.Pickers.PickerViewMode.Thumbnail;
            picker.FileTypeFilter.Add(".jpg");
            picker.FileTypeFilter.Add(".jpeg");
            picker.FileTypeFilter.Add(".png");
            picker.FileTypeFilter.Add(".webp");
            picker.FileTypeFilter.Add(".bmp");
            picker.FileTypeFilter.Add(".tiff");
            picker.FileTypeFilter.Add(".tif");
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
        private async Task ShowMessageAsync(string title, string message)
        {
            try
            {
                if (XamlRoot == null) return;
                await new ContentDialog
                {
                    Title = title,
                    Content = message,
                    CloseButtonText = "Close",
                    XamlRoot = XamlRoot
                }.ShowAsync();
            }
            catch
            {
                // Ignore dialog presentation errors (e.g. concurrent dialogs)
            }
        }
        private async Task ShowPersonDialogAsync(StagingCard card, bool create)
        {
            if (create)
            {
                var input = new TextBox
                {
                    PlaceholderText = "Person name",
                    Margin = new Thickness(0, 8, 0, 8),
                    HorizontalAlignment = HorizontalAlignment.Stretch,
                    MinWidth = 340
                };
                var createDialog = new ContentDialog
                {
                    Title = "Create person",
                    Content = input,
                    PrimaryButtonText = "Confirm",
                    CloseButtonText = "Cancel",
                    XamlRoot = XamlRoot
                };
                if (await createDialog.ShowAsync() != ContentDialogResult.Primary) return;
                if (!StagingResolutionPolicy.TryBuildPersonResolution(
                        create: true,
                        input.Text,
                        null,
                        out var resolution,
                        out var validationError))
                {
                    await ShowMessageAsync("Cannot confirm assignment", validationError);
                    return;
                }
                await ResolveAsync(card, resolution);
                return;
            }

            // Assign existing person
            var selectedPerson = await PromptSelectPersonAsync();
            if (selectedPerson == null) return;

            if (!StagingResolutionPolicy.TryBuildPersonResolution(
                    create: false,
                    "",
                    selectedPerson,
                    out var assignResolution,
                    out var assignError))
            {
                await ShowMessageAsync("Cannot confirm assignment", assignError);
                return;
            }

            if (card.Item.ItemType == "bulk_import_onboarding" && selectedPerson is PersonDto target)
            {
                var faceIds = card.Payload.TryGetProperty("face_ids", out var faces)
                    ? faces.EnumerateArray().Where(face => face.TryGetInt32(out _)).Select(face => face.GetInt32())
                    : Enumerable.Empty<int>();
                var assigned = await _backendClient.AssignFacesAsync(faceIds, target.Id);
                if (!assigned.Success)
                {
                    await ShowMessageAsync("Assignment failed", StagingResolutionPolicy.FailureMessage(assigned));
                    return;
                }
                await ResolveAsync(card, "accepted");
                return;
            }

            await ResolveAsync(card, assignResolution);
        }
        private async Task<PersonDto?> PromptSelectPersonAsync()
        {
            if (_persons.Count == 0)
            {
                try
                {
                    _persons = (await _backendClient.GetPersonsAsync()).Items.ToList();
                }
                catch { }
            }

            var searchBox = new TextBox
            {
                PlaceholderText = "Search person by name...",
                Margin = new Thickness(0, 0, 0, 10),
                HorizontalAlignment = HorizontalAlignment.Stretch,
            };

            var filteredPersons = new ObservableCollection<PersonDto>(_persons);
            searchBox.TextChanged += (s, e) =>
            {
                var q = searchBox.Text?.Trim().ToLowerInvariant() ?? "";
                filteredPersons.Clear();
                foreach (var p in _persons)
                {
                    if (string.IsNullOrEmpty(q) || (!string.IsNullOrEmpty(p.Name) && p.Name.ToLowerInvariant().Contains(q)))
                    {
                        filteredPersons.Add(p);
                    }
                }
            };

            var listView = new ListView
            {
                ItemsSource = filteredPersons,
                DisplayMemberPath = "Name",
                Height = 320,
                Width = 420,
                HorizontalAlignment = HorizontalAlignment.Stretch,
                SelectionMode = ListViewSelectionMode.Single,
                BorderThickness = new Thickness(1),
                BorderBrush = (Microsoft.UI.Xaml.Media.Brush)Application.Current.Resources["BorderBrush"],
                Background = (Microsoft.UI.Xaml.Media.Brush)Application.Current.Resources["PanelBackgroundBrush"],
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(4),
            };

            ScrollViewer.SetVerticalScrollBarVisibility(listView, ScrollBarVisibility.Auto);
            ScrollViewer.SetVerticalScrollMode(listView, ScrollMode.Enabled);

            var itemStyle = new Style(typeof(ListViewItem));
            itemStyle.Setters.Add(new Setter(FrameworkElement.MinHeightProperty, 38.0));
            itemStyle.Setters.Add(new Setter(Control.PaddingProperty, new Thickness(12, 6, 12, 6)));
            listView.ItemContainerStyle = itemStyle;

            var container = new Grid
            {
                Width = 420,
                Height = 375,
                RowDefinitions =
                {
                    new RowDefinition { Height = GridLength.Auto },
                    new RowDefinition { Height = new GridLength(1, GridUnitType.Star) }
                }
            };
            Grid.SetRow(searchBox, 0);
            Grid.SetRow(listView, 1);
            container.Children.Add(searchBox);
            container.Children.Add(listView);

            var assignDialog = new ContentDialog
            {
                Title = "Assign person",
                Content = container,
                PrimaryButtonText = "Confirm",
                CloseButtonText = "Cancel",
                XamlRoot = XamlRoot,
            };

            ScrollViewer.SetVerticalScrollBarVisibility(assignDialog, ScrollBarVisibility.Disabled);
            ScrollViewer.SetVerticalScrollMode(assignDialog, ScrollMode.Disabled);

            void OnDialogWheel(object s, PointerRoutedEventArgs e)
            {
                var point = e.GetCurrentPoint(listView);
                int delta = point.Properties.MouseWheelDelta;
                if (delta == 0) return;
                MouseWheelScrollHelper.Scroll(listView, delta);
                e.Handled = true;
            }

            assignDialog.AddHandler(UIElement.PointerWheelChangedEvent, new PointerEventHandler(OnDialogWheel), handledEventsToo: true);
            container.AddHandler(UIElement.PointerWheelChangedEvent, new PointerEventHandler(OnDialogWheel), handledEventsToo: true);
            listView.AddHandler(UIElement.PointerWheelChangedEvent, new PointerEventHandler(OnDialogWheel), handledEventsToo: true);
            searchBox.AddHandler(UIElement.PointerWheelChangedEvent, new PointerEventHandler(OnDialogWheel), handledEventsToo: true);

            bool doubleClicked = false;
            listView.DoubleTapped += (s, e) =>
            {
                if (listView.SelectedItem is PersonDto)
                {
                    doubleClicked = true;
                    assignDialog.Hide();
                }
            };

            var result = await assignDialog.ShowAsync();
            if (result != ContentDialogResult.Primary && !doubleClicked) return null;

            return listView.SelectedItem as PersonDto;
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
            var first = new ComboBox { ItemsSource = _persons, DisplayMemberPath = "Name", PlaceholderText = "Group 1: choose known person (or leave blank for new)", HorizontalAlignment = HorizontalAlignment.Stretch };
            var second = new ComboBox { ItemsSource = _persons, DisplayMemberPath = "Name", PlaceholderText = "Group 2: choose known person (or leave blank for new)", HorizontalAlignment = HorizontalAlignment.Stretch };
            var firstName = new TextBox { PlaceholderText = "Group 1 new-person name", HorizontalAlignment = HorizontalAlignment.Stretch };
            var secondName = new TextBox { PlaceholderText = "Group 2 new-person name", HorizontalAlignment = HorizontalAlignment.Stretch };
            var panel = new StackPanel { Spacing = 8, Width = 420 };
            foreach (var control in new Control[] { first, firstName, second, secondName }) panel.Children.Add(control);
            var dialog = new ContentDialog { Title = "Split into two people", Content = panel, PrimaryButtonText = "Apply split", CloseButtonText = "Cancel", XamlRoot = XamlRoot };
            if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
            object Destination(ComboBox choice, TextBox name) => choice.SelectedItem is PersonDto person ? new { type = "existing", person_id = person.Id } : new { type = "new", name = name.Text.Trim() };
            var resolution = "split:" + JsonSerializer.Serialize(new { destinations = new[] { Destination(first, firstName), Destination(second, secondName) } });
            await ResolveAsync(card, resolution);
        }
        private async Task ResolveAsync(StagingCard card, string resolution)
        {
            try
            {
                var response = await _commandBus.ExecuteAsync(new ResolveStagingCommand(card.Item.Id, resolution));
                if (!StagingResolutionPolicy.ShouldRemoveCard(response))
                {
                    await ShowMessageAsync("Could not resolve staging item", StagingResolutionPolicy.FailureMessage(response));
                    return;
                }

                _items.Remove(card);
                await LoadItemsAsync();
            }
            catch (Exception ex)
            {
                await ShowMessageAsync("Error resolving staging item", ex.Message);
            }
        }

        private void CardCheckBox_Changed(object sender, RoutedEventArgs e)
        {
            if (_isBatchUpdatingSelection) return;
            UpdateBatchSelectionState();
        }

        private void SelectAllCheckBox_Click(object sender, RoutedEventArgs e)
        {
            bool targetState = _items.Any(i => !i.IsSelected);
            _isBatchUpdatingSelection = true;
            try
            {
                foreach (var item in _items)
                {
                    item.IsSelected = targetState;
                }
            }
            finally
            {
                _isBatchUpdatingSelection = false;
            }
            UpdateBatchSelectionState();
        }

        private void DeselectAllButton_Click(object sender, RoutedEventArgs e)
        {
            _isBatchUpdatingSelection = true;
            try
            {
                foreach (var item in _items)
                {
                    item.IsSelected = false;
                }
            }
            finally
            {
                _isBatchUpdatingSelection = false;
            }
            UpdateBatchSelectionState();
        }

        private void UpdateBatchSelectionState()
        {
            var selectedCount = _items.Count(i => i.IsSelected);
            var totalCount = _items.Count;

            SelectedCountTextBlock.Text = selectedCount == 1 ? "1 item selected" : $"{selectedCount} items selected";

            if (totalCount == 0)
            {
                SelectAllCheckBox.IsChecked = false;
                SelectAllCheckBox.IsEnabled = false;
            }
            else
            {
                SelectAllCheckBox.IsEnabled = true;
                if (selectedCount == 0)
                    SelectAllCheckBox.IsChecked = false;
                else if (selectedCount == totalCount)
                    SelectAllCheckBox.IsChecked = true;
                else
                    SelectAllCheckBox.IsChecked = null;
            }

            var hasSelection = selectedCount > 0;
            BatchAssignButton.IsEnabled = hasSelection;
            BatchCreateButton.IsEnabled = hasSelection;
            BatchDismissButton.IsEnabled = hasSelection;
            DeselectAllButton.IsEnabled = hasSelection;
        }

        private async void BatchAssignButton_Click(object sender, RoutedEventArgs e)
        {
            var selectedCards = _items.Where(c => c.IsSelected).ToList();
            if (selectedCards.Count == 0) return;

            var selectedPerson = await PromptSelectPersonAsync();
            if (selectedPerson == null) return;

            if (!StagingResolutionPolicy.TryBuildPersonResolution(
                    create: false,
                    "",
                    selectedPerson,
                    out var assignResolution,
                    out var assignError))
            {
                await ShowMessageAsync("Cannot confirm assignment", assignError);
                return;
            }

            await ResolveBatchAsync(selectedCards, assignResolution);
        }

        private async void BatchCreateButton_Click(object sender, RoutedEventArgs e)
        {
            var selectedCards = _items.Where(c => c.IsSelected).ToList();
            if (selectedCards.Count == 0) return;

            var input = new TextBox
            {
                PlaceholderText = "Person name",
                Margin = new Thickness(0, 8, 0, 8),
                HorizontalAlignment = HorizontalAlignment.Stretch,
                MinWidth = 340
            };
            var createDialog = new ContentDialog
            {
                Title = $"Create person for {selectedCards.Count} selected item(s)",
                Content = input,
                PrimaryButtonText = "Confirm",
                CloseButtonText = "Cancel",
                XamlRoot = XamlRoot
            };
            if (await createDialog.ShowAsync() != ContentDialogResult.Primary) return;
            if (!StagingResolutionPolicy.TryBuildPersonResolution(
                    create: true,
                    input.Text,
                    null,
                    out var resolution,
                    out var validationError))
            {
                await ShowMessageAsync("Cannot confirm assignment", validationError);
                return;
            }

            await ResolveBatchAsync(selectedCards, resolution);
        }

        private async void BatchDismissButton_Click(object sender, RoutedEventArgs e)
        {
            var selectedCards = _items.Where(c => c.IsSelected).ToList();
            if (selectedCards.Count == 0) return;

            var confirm = new ContentDialog
            {
                Title = "Dismiss selected items",
                Content = $"Are you sure you want to dismiss {selectedCards.Count} staging item(s)?",
                PrimaryButtonText = "Dismiss",
                CloseButtonText = "Cancel",
                XamlRoot = XamlRoot
            };
            if (await confirm.ShowAsync() != ContentDialogResult.Primary) return;

            await ResolveBatchAsync(selectedCards, "ignored");
        }

        private async Task ResolveBatchAsync(IReadOnlyList<StagingCard> cards, string resolution)
        {
            try
            {
                var stagingIds = cards.Select(c => c.Item.Id).ToList();
                var response = await _commandBus.ExecuteAsync(new ResolveStagingBatchCommand(stagingIds, resolution));
                if (!StagingResolutionPolicy.ShouldRemoveCard(response))
                {
                    await ShowMessageAsync("Could not resolve staging items", StagingResolutionPolicy.FailureMessage(response));
                    return;
                }

                foreach (var card in cards)
                {
                    _items.Remove(card);
                }
                await LoadItemsAsync();
            }
            catch (Exception ex)
            {
                await ShowMessageAsync("Error resolving staging items", ex.Message);
            }
        }
    }
}
