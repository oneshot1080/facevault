// FaceVault/Views/HistoryPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Proto;
using FaceVault.Services;

namespace FaceVault.Views
{
    public partial class HistoryPage : Page
    {
        private readonly IGrpcService _grpcService;
        private List<EventLogEntry> _allEvents = new List<EventLogEntry>();
        private ObservableCollection<EventLogEntry> _filteredEvents = new ObservableCollection<EventLogEntry>();

        public HistoryPage()
        {
            this.InitializeComponent();
            _grpcService = new GrpcService();
            HistoryListView.ItemsSource = _filteredEvents;
            this.Loaded += HistoryPage_Loaded;
            this.Unloaded += HistoryPage_Unloaded;
        }

        private void HistoryPage_Unloaded(object sender, RoutedEventArgs e) =>
            AppDataChangeNotifier.ScanCompleted -= OnScanCompleted;

        private void OnScanCompleted(object? sender, EventArgs e)
        {
            if (IsLoaded)
                _ = LoadHistoryAsync();
        }

        private async void HistoryPage_Loaded(object sender, RoutedEventArgs e)
        {
            AppDataChangeNotifier.ScanCompleted += OnScanCompleted;
            await LoadHistoryAsync();
        }

        private async Task LoadHistoryAsync()
        {
            try
            {
                StatusText.Text = "Loading logs...";
                _allEvents.Clear();
                _filteredEvents.Clear();

                var selectedItem = ActorFilterComboBox.SelectedItem as ComboBoxItem;
                string filterActor = selectedItem?.Tag?.ToString() ?? "all";

                var eventsStream = _grpcService.GetEventLogAsync(filterActor);
                await foreach (var ev in eventsStream)
                {
                    _allEvents.Add(ev);
                }

                ApplyLocalFilters();
                StatusText.Text = $"Loaded {_allEvents.Count} log entries.";
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error: {ex.Message}";
            }
        }

        private void ApplyLocalFilters()
        {
            var targetFilter = TargetTypeFilterBox.Text ?? "";
            var filtered = _allEvents.Where(e => 
                string.IsNullOrEmpty(targetFilter) || 
                (e.TargetType != null && e.TargetType.Contains(targetFilter, StringComparison.OrdinalIgnoreCase))
            ).ToList();

            _filteredEvents.Clear();
            foreach (var ev in filtered)
            {
                _filteredEvents.Add(ev);
            }
        }

        private async void ActorFilterComboBox_SelectionChanged(object sender, SelectionChangedEventArgs e)
        {
            if (_grpcService != null)
            {
                await LoadHistoryAsync();
            }
        }

        private void TargetTypeFilterBox_TextChanged(object sender, TextChangedEventArgs e)
        {
            ApplyLocalFilters();
        }

        private async void RefreshButton_Click(object sender, RoutedEventArgs e)
        {
            await LoadHistoryAsync();
        }

        private async void UndoButton_Click(object sender, RoutedEventArgs e)
        {
            var selected = HistoryListView.SelectedItem as EventLogEntry;
            if (selected == null)
            {
                StatusText.Text = "Please select an event to undo.";
                return;
            }

            try
            {
                StatusText.Text = $"Undoing event ID {selected.EventId}...";
                var response = await _grpcService.UndoAsync(selected.EventId);
                if (response.Success)
                {
                    StatusText.Text = $"Successfully undid event ID {selected.EventId}.";
                    await LoadHistoryAsync();
                }
                else
                {
                    var detail = response.Message;
                    if (detail.Contains("filesystem_conflict", StringComparison.OrdinalIgnoreCase))
                        detail = "Undo blocked: the file was changed or moved outside FaceVault. " + detail;
                    else if (detail.Contains("already_reverted", StringComparison.OrdinalIgnoreCase))
                        detail = "Undo skipped: this event was already reverted. " + detail;
                    else if (detail.Contains("not_found", StringComparison.OrdinalIgnoreCase))
                        detail = "Undo failed: event no longer exists. " + detail;
                    StatusText.Text = $"Undo failed: {detail}";
                }
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error: {ex.Message}";
            }
        }
    }
}
