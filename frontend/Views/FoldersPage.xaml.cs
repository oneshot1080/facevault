// FaceVault/Views/FoldersPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Services;

namespace FaceVault.Views
{
    public partial class FoldersPage : Page
    {
        private readonly IBackendClient _backendClient;
        private readonly ObservableCollection<string> _watchedFolders = new();
        private readonly ObservableCollection<string> _excludedFolders = new();

        public FoldersPage()
        {
            this.InitializeComponent();
            _backendClient = App.BackendClient;
            
            WatchedListView.ItemsSource = _watchedFolders;
            ExcludedListView.ItemsSource = _excludedFolders;
            MouseWheelScrollHelper.Attach(WatchedListView);
            MouseWheelScrollHelper.Attach(ExcludedListView);

            this.Loaded += FoldersPage_Loaded;
        }

        private async void FoldersPage_Loaded(object sender, RoutedEventArgs e)
        {
            await LoadFoldersAsync();
        }

        private async Task LoadFoldersAsync()
        {
            try
            {
                StatusText.Text = "Loading folders configuration...";
                var response = await _backendClient.GetFoldersAsync();
                
                _watchedFolders.Clear();
                foreach (var folder in response.WatchedFolders)
                {
                    _watchedFolders.Add(folder);
                }

                _excludedFolders.Clear();
                foreach (var folder in response.ExcludeFolders)
                {
                    _excludedFolders.Add(folder);
                }

                StatusText.Text = $"Loaded {response.WatchedFolders.Count} source and {response.ExcludeFolders.Count} excluded directories.";
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error loading folders: {ex.Message}";
            }
        }

        private async void AddWatchedButton_Click(object sender, RoutedEventArgs e)
        {
            var path = await PickFolderAsync();
            if (!string.IsNullOrEmpty(path) && !_watchedFolders.Contains(path))
            {
                _watchedFolders.Add(path);
                await SaveFoldersAsync();
            }
        }

        private async void RemoveWatchedButton_Click(object sender, RoutedEventArgs e)
        {
            var selected = WatchedListView.SelectedItem as string;
            if (selected != null)
            {
                _watchedFolders.Remove(selected);
                await SaveFoldersAsync();
            }
        }

        private async void AddExcludedButton_Click(object sender, RoutedEventArgs e)
        {
            var path = await PickFolderAsync();
            if (!string.IsNullOrEmpty(path) && !_excludedFolders.Contains(path))
            {
                _excludedFolders.Add(path);
                await SaveFoldersAsync();
            }
        }

        private async void RemoveExcludedButton_Click(object sender, RoutedEventArgs e)
        {
            var selected = ExcludedListView.SelectedItem as string;
            if (selected != null)
            {
                _excludedFolders.Remove(selected);
                await SaveFoldersAsync();
            }
        }

        private async Task<string?> PickFolderAsync()
        {
            try
            {
                var folderPicker = new Windows.Storage.Pickers.FolderPicker();
                var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(App.MainWindow);
                WinRT.Interop.InitializeWithWindow.Initialize(folderPicker, hwnd);
                folderPicker.FileTypeFilter.Add("*");
                folderPicker.SuggestedStartLocation = Windows.Storage.Pickers.PickerLocationId.PicturesLibrary;

                var folder = await folderPicker.PickSingleFolderAsync();
                return folder?.Path;
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error picking folder: {ex.Message}";
                return null;
            }
        }

        private async Task SaveFoldersAsync()
        {
            try
            {
                StatusText.Text = "Saving folders configuration...";
                var response = await _backendClient.UpdateFoldersAsync(
                    _watchedFolders.ToList(),
                    _excludedFolders.ToList()
                );

                if (response.Success)
                {
                    StatusText.Text = "Configuration saved successfully.";
                }
                else
                {
                    StatusText.Text = $"Failed to save: {response.Message}";
                }
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error saving: {ex.Message}";
            }
        }
    }
}
