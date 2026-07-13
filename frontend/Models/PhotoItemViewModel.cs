using System.IO;

namespace FaceVault.Views
{
    public class PhotoItemViewModel
    {
        public string FilePath { get; set; }
        public string Name => Path.GetFileName(FilePath);
    }
}
