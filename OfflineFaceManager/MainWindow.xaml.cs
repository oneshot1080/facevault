// OfflineFaceManager/MainWindow.xaml.cs
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using OfflineFaceManager.Views;

namespace OfflineFaceManager
{
    public partial class MainWindow : Window
    {
        public MainWindow()
        {
            this.InitializeComponent();
            NavView.SelectionChanged += NavView_SelectionChanged;
            ContentFrame.Navigate(typeof(DashboardPage));
        }

        private void NavView_SelectionChanged(NavigationView sender, NavigationViewSelectionChangedEventArgs args)
        {
            if (args.SelectedItemContainer is NavigationViewItem item)
            {
                switch (item.Tag.ToString())
                {
                    case "Dashboard":
                        ContentFrame.Navigate(typeof(DashboardPage));
                        break;
                    case "Staging":
                        ContentFrame.Navigate(typeof(StagingPage));
                        break;
                    case "Persons":
                        ContentFrame.Navigate(typeof(PersonsPage));
                        break;
                    case "History":
                        ContentFrame.Navigate(typeof(HistoryPage));
                        break;
                    case "Settings":
                        ContentFrame.Navigate(typeof(SettingsPage));
                        break;
                }
            }
        }
    }
}
