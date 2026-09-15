using System;
using System.Collections.Generic;
using System.IO;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using FaceVault.Services;

namespace FaceVault.Views
{
    public class PhotoItemViewModel
    {
        private static readonly HashSet<string> VideoExtensions = new(StringComparer.OrdinalIgnoreCase)
        {
            ".mp4", ".mov", ".avi", ".mkv", ".flv", ".webm", ".wmv", ".m4v", ".mpg", ".mpeg", ".3gp", ".ts"
        };

        public static bool IsVideoExtension(string? ext) => !string.IsNullOrEmpty(ext) && VideoExtensions.Contains(ext);

        public string FilePath { get; set; } = string.Empty;
        public string Name => Path.GetFileName(FilePath);
        public bool IsVideo => !string.IsNullOrEmpty(FilePath) && VideoExtensions.Contains(Path.GetExtension(FilePath));

        private bool _previewLoaded;
        private ImageSource? _previewSource;

        public ImageSource? PreviewSource
        {
            get
            {
                if (!_previewLoaded)
                {
                    _previewLoaded = true;
                    if (!IsVideo && !string.IsNullOrWhiteSpace(FilePath))
                    {
                        if (LocalMediaUriPolicy.TryCreate(FilePath, out var uri) && uri != null)
                        {
                            try
                            {
                                var bmp = new BitmapImage(uri)
                                {
                                    DecodePixelWidth = 240,
                                };
                                _previewSource = bmp;
                            }
                            catch { }
                        }
                    }
                }
                return _previewSource;
            }
        }

        public Visibility PhotoVisibility => (!IsVideo && PreviewSource != null) ? Visibility.Visible : Visibility.Collapsed;
        public Visibility VideoVisibility => IsVideo ? Visibility.Visible : Visibility.Collapsed;
        public Visibility FallbackVisibility => (!IsVideo && PreviewSource == null) ? Visibility.Visible : Visibility.Collapsed;
    }
}
