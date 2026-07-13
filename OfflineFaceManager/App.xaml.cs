// OfflineFaceManager/App.xaml.cs
using Microsoft.UI.Xaml;

namespace OfflineFaceManager
{
    public partial class App : Application
    {
        public static Window? MainWindow { get; private set; }
        private Window? m_window;

        public App()
        {
            this.InitializeComponent();
        }

        protected override void OnLaunched(LaunchActivatedEventArgs args)
        {
            m_window = new MainWindow();
            MainWindow = m_window;
            m_window.Activate();
        }
    }
}
