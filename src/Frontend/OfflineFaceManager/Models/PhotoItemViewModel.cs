using System.IO;

namespace OfflineFaceManager.Views
{
    public class PhotoItemViewModel
    {
        public string FilePath { get; set; }
        public string Name => Path.GetFileName(FilePath);
    }
}
