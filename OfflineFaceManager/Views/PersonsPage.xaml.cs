// OfflineFaceManager/Views/PersonsPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using OfflineFaceManager.Proto;
using OfflineFaceManager.Services;

namespace OfflineFaceManager.Views
{
    public class PersonViewModel : CommunityToolkit.Mvvm.ComponentModel.ObservableObject
    {
        private string _name;
        private bool _isSelected;

        public PersonViewModel(PersonItem item)
        {
            Item = item;
            _name = item.Name;
        }

        public PersonItem Item { get; }
        public int Id => Item.Id;

        public string Name
        {
            get => _name;
            set => SetProperty(ref _name, value);
        }

        public int SampleCount => Item.SampleCount;
        public double DynamicThreshold => Item.DynamicThreshold;

        public bool IsSelected
        {
            get => _isSelected;
            set => SetProperty(ref _isSelected, value);
        }

        public string DisplayText => $"ID: {Id} | Samples: {SampleCount} | Threshold: {DynamicThreshold:F3}";
    }

    public partial class PersonsPage : Page
    {
        private readonly IGrpcService _grpcService;
        private List<PersonViewModel> _allPersons = new List<PersonViewModel>();
        private ObservableCollection<PersonViewModel> _filteredPersons = new ObservableCollection<PersonViewModel>();

        public PersonsPage()
        {
            this.InitializeComponent();
            _grpcService = new GrpcService();
            PersonsListView.ItemsSource = _filteredPersons;
            this.Loaded += PersonsPage_Loaded;
        }

        private async void PersonsPage_Loaded(object sender, RoutedEventArgs e)
        {
            await LoadPersonsAsync();
        }

        private async Task LoadPersonsAsync()
        {
            try
            {
                var list = await _grpcService.GetPersonsAsync();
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
            UpdateMergeButtonState();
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
                
                var response = await _grpcService.RenamePersonAsync(vm.Id, newName);
                if (response.Success)
                {
                    vm.Name = newName;
                    StatusText.Text = $"Successfully renamed to {newName}";
                    StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 16, 185, 129));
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

            var source = selected[0];
            var target = selected[1];

            try
            {
                StatusText.Text = $"Merging {source.Name} into {target.Name}...";
                StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 245, 158, 11));

                var response = await _grpcService.MergePersonsAsync(source.Id, target.Id);
                if (response.Success)
                {
                    StatusText.Text = $"Merged {source.Name} -> {target.Name} successfully.";
                    StatusText.Foreground = new Microsoft.UI.Xaml.Media.SolidColorBrush(Windows.UI.Color.FromArgb(255, 16, 185, 129));
                    await LoadPersonsAsync();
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
    }
}
