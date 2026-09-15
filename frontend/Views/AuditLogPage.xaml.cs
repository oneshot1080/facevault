// FaceVault/Views/AuditLogPage.xaml.cs
using System;
using System.Collections.ObjectModel;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using FaceVault.Services;

namespace FaceVault.Views
{
    public partial class AuditLogPage : Page
    {
        private readonly IBackendClient _backendClient;
        private readonly ObservableCollection<EventLogEntryDto> _logs = new();

        public AuditLogPage()
        {
            this.InitializeComponent();
            _backendClient = App.BackendClient;
            LogsListView.ItemsSource = _logs;
            MouseWheelScrollHelper.Attach(LogsListView);

            this.Loaded += AuditLogPage_Loaded;
        }

        private async void AuditLogPage_Loaded(object sender, RoutedEventArgs e)
        {
            await LoadLogsAsync();
        }

        private async void RefreshButton_Click(object sender, RoutedEventArgs e)
        {
            await LoadLogsAsync();
        }

        private async Task LoadLogsAsync()
        {
            try
            {
                StatusText.Text = "Loading audit logs...";
                _logs.Clear();

                var response = await _backendClient.GetAuditLogsAsync();
                foreach (var log in response.Items)
                {
                    _logs.Add(log);
                }

                LogCountText.Text = $"Showing {response.Items.Count} recent entries";
                StatusText.Text = "Audit logs loaded successfully.";
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error loading logs: {ex.Message}";
            }
        }
    }
}
