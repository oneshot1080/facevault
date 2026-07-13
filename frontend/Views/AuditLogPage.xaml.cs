// OfflineFaceManager/Views/AuditLogPage.xaml.cs
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using OfflineFaceManager.Proto;
using OfflineFaceManager.Services;

namespace OfflineFaceManager.Views
{
    public partial class AuditLogPage : Page
    {
        private readonly IGrpcService _grpcService;
        private readonly ObservableCollection<EventLogEntry> _logs = new();

        public AuditLogPage()
        {
            this.InitializeComponent();
            _grpcService = new GrpcService();
            LogsListView.ItemsSource = _logs;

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

                var logStream = _grpcService.GetAuditLogsAsync();
                int count = 0;
                await foreach (var log in logStream)
                {
                    _logs.Add(log);
                    count++;
                }

                LogCountText.Text = $"Showing {count} recent entries";
                StatusText.Text = "Audit logs loaded successfully.";
            }
            catch (Exception ex)
            {
                StatusText.Text = $"Error loading logs: {ex.Message}";
            }
        }
    }
}
