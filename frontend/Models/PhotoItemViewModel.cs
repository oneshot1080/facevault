using System.IO;
using Microsoft.UI.Xaml;

namespace FaceVault.Views
{
    public class PhotoItemViewModel
    {
        public string FilePath { get; set; } = string.Empty;
        public string Name => Path.GetFileName(FilePath);
        public bool IsVideo => FilePath != null && (FilePath.EndsWith(".mp4") || FilePath.EndsWith(".avi") || FilePath.EndsWith(".mov") || FilePath.EndsWith(".mkv") || FilePath.EndsWith(".flv"));
        public Visibility PhotoVisibility => IsVideo ? Visibility.Collapsed : Visibility.Visible;
        public Visibility VideoVisibility => IsVideo ? Visibility.Visible : Visibility.Collapsed;
    }
}
