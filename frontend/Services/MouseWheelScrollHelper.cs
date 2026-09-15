using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.CompilerServices;
using Windows.Foundation;

namespace FaceVault.Services;

public static class MouseWheelScrollHelper
{
    private static readonly ConditionalWeakTable<ScrollViewer, SmoothScroller> _scrollers = new();
    private static ulong _lastProcessedTimestamp = 0;

    public static void EnableForWindow(Window window)
    {
        if (window.Content is UIElement root)
        {
            Attach(root);
        }
    }

    public static void Attach(UIElement element)
    {
        element.AddHandler(UIElement.PointerWheelChangedEvent, new PointerEventHandler(OnPointerWheelChanged), handledEventsToo: true);
    }

    public static void Scroll(ListView listView, int delta)
    {
        var sv = FindScrollViewer(listView);
        if (sv != null)
        {
            Scroll(sv, delta);
        }
    }

    public static void Scroll(ScrollViewer sv, int delta)
    {
        var scroller = _scrollers.GetValue(sv, s => new SmoothScroller(s));
        scroller.ScrollByDelta(delta);
    }

    private static void OnPointerWheelChanged(object sender, PointerRoutedEventArgs e)
    {
        if (sender is not UIElement root) return;

        var point = e.GetCurrentPoint(root);
        ulong timestamp = point.Timestamp;
        if (timestamp != 0 && timestamp == _lastProcessedTimestamp) return;

        int delta = point.Properties.MouseWheelDelta;
        if (delta == 0) return;

        var sv = FindTargetScrollViewer(root, e, point.Position, delta);
        if (sv == null) return;

        _lastProcessedTimestamp = timestamp;

        var scroller = _scrollers.GetValue(sv, s => new SmoothScroller(s));
        scroller.ScrollByDelta(delta);
        e.Handled = true;
    }

    private static ScrollViewer? FindTargetScrollViewer(UIElement root, PointerRoutedEventArgs e, Point position, int delta)
    {
        // 1. Try finding a scrollable ancestor directly from the hit element
        var hitElement = e.OriginalSource as DependencyObject;
        var ancestor = FindScrollableAncestor(hitElement, delta);
        if (ancestor != null)
        {
            return ancestor;
        }

        // 2. If the hit element is not scrollable (e.g. margin, header, text, button),
        //    find the best scrollable container relative to the cursor position
        return FindBestScrollViewerAtPosition(root, position, delta);
    }

    public static ScrollViewer? FindScrollableAncestor(DependencyObject? start, int delta = 0)
    {
        var current = start;
        while (current != null)
        {
            if (current is ScrollViewer sv && sv.VerticalScrollMode != ScrollMode.Disabled)
            {
                // If this is ContentDialog's outer ContentScrollViewer, check if it contains a child ScrollViewer (e.g. ListView)
                if (sv.Name == "ContentScrollViewer")
                {
                    var inner = FindScrollViewer(sv.Content as DependencyObject);
                    if (inner != null && inner.VerticalScrollMode != ScrollMode.Disabled)
                    {
                        return inner;
                    }
                }
                return sv;
            }
            try
            {
                current = VisualTreeHelper.GetParent(current);
            }
            catch
            {
                break;
            }
        }
        return null;
    }

    public static ScrollViewer? FindScrollViewer(DependencyObject? root)
    {
        if (root == null) return null;
        if (root is ScrollViewer sv) return sv;
        try
        {
            int count = VisualTreeHelper.GetChildrenCount(root);
            for (int i = 0; i < count; i++)
            {
                var child = VisualTreeHelper.GetChild(root, i);
                var result = FindScrollViewer(child);
                if (result != null) return result;
            }
        }
        catch { }
        return null;
    }

    private static ScrollViewer? FindBestScrollViewerAtPosition(UIElement root, Point position, int delta)
    {
        var candidates = new List<ScrollViewer>();
        CollectScrollViewers(root, candidates);
        if (candidates.Count == 0) return null;

        // Filter out the outer ContentScrollViewer if there is any other ScrollViewer
        if (candidates.Count > 1)
        {
            candidates = candidates.Where(sv => sv.Name != "ContentScrollViewer").ToList();
        }

        var scrollable = candidates.Where(sv => CanScroll(sv) && IsElementVisible(sv)).ToList();
        if (scrollable.Count == 0)
        {
            scrollable = candidates.Where(sv => CanScroll(sv)).ToList();
            if (scrollable.Count == 0) return candidates[0];
        }

        if (scrollable.Count == 1)
        {
            return scrollable[0];
        }

        ScrollViewer? best = null;
        double bestDist = double.MaxValue;

        foreach (var sv in scrollable)
        {
            try
            {
                var transform = sv.TransformToVisual(root);
                var bounds = transform.TransformBounds(new Rect(0, 0, sv.ActualWidth, sv.ActualHeight));
                if (bounds.Contains(position))
                {
                    return sv;
                }

                double dist = 0;
                if (position.X < bounds.Left) dist = bounds.Left - position.X;
                else if (position.X > bounds.Right) dist = position.X - bounds.Right;

                if (dist < bestDist)
                {
                    bestDist = dist;
                    best = sv;
                }
            }
            catch
            {
                if (best == null) best = sv;
            }
        }

        return best ?? scrollable[0];
    }

    private static void CollectScrollViewers(DependencyObject parent, List<ScrollViewer> list)
    {
        if (parent is ScrollViewer sv)
        {
            list.Add(sv);
        }
        try
        {
            int count = VisualTreeHelper.GetChildrenCount(parent);
            for (int i = 0; i < count; i++)
            {
                CollectScrollViewers(VisualTreeHelper.GetChild(parent, i), list);
            }
        }
        catch { }
    }

    private static bool CanScroll(ScrollViewer sv)
    {
        if (sv.VerticalScrollMode == ScrollMode.Disabled) return false;
        if (sv.Visibility != Visibility.Visible) return false;
        return true;
    }

    private static bool IsElementVisible(UIElement element)
    {
        if (element.Visibility != Visibility.Visible) return false;
        if (element is FrameworkElement fe)
        {
            return fe.ActualHeight > 5 && fe.ActualWidth > 5;
        }
        return element.ActualSize.Y > 5 && element.ActualSize.X > 5;
    }

    private sealed class SmoothScroller
    {
        private readonly ScrollViewer _sv;
        private double _targetOffset;
        private double _currentOffset;
        private DateTime _lastWheelTime = DateTime.MinValue;
        private readonly DispatcherTimer _timer;

        public SmoothScroller(ScrollViewer sv)
        {
            _sv = sv;
            _targetOffset = sv.VerticalOffset;
            _currentOffset = sv.VerticalOffset;
            _timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(15) };
            _timer.Tick += Timer_Tick;
            _sv.ViewChanged += Sv_ViewChanged;
            _sv.Unloaded += (s, e) => _timer.Stop();
        }

        private void Sv_ViewChanged(object? sender, ScrollViewerViewChangedEventArgs e)
        {
            if (!_timer.IsEnabled)
            {
                _targetOffset = _sv.VerticalOffset;
                _currentOffset = _sv.VerticalOffset;
            }
            else if (e.IsIntermediate)
            {
                _timer.Stop();
                _targetOffset = _sv.VerticalOffset;
                _currentOffset = _sv.VerticalOffset;
            }
        }

        public void ScrollByDelta(int delta)
        {
            var now = DateTime.UtcNow;
            var elapsed = (now - _lastWheelTime).TotalMilliseconds;
            if (elapsed > 350)
            {
                _targetOffset = _sv.VerticalOffset;
                _currentOffset = _sv.VerticalOffset;
            }
            _lastWheelTime = now;

            double notch = -delta / 120.0;
            double step = notch * 180.0;

            if (elapsed < 35)
            {
                step *= 1.5;
            }
            else if (elapsed < 70)
            {
                step *= 1.2;
            }

            double maxScroll = Math.Max(_sv.ScrollableHeight, _sv.ExtentHeight - _sv.ViewportHeight);

            _targetOffset = Math.Max(0, _targetOffset + step);
            if (maxScroll > 1.0 && _targetOffset > maxScroll)
            {
                _targetOffset = maxScroll;
            }

            if (!_timer.IsEnabled)
            {
                _timer.Start();
            }
        }

        private void Timer_Tick(object? sender, object e)
        {
            double maxScroll = Math.Max(_sv.ScrollableHeight, _sv.ExtentHeight - _sv.ViewportHeight);
            if (maxScroll > 1.0 && _targetOffset > maxScroll)
            {
                _targetOffset = maxScroll;
            }

            double diff = _targetOffset - _currentOffset;
            if (Math.Abs(diff) < 1.0)
            {
                _currentOffset = _targetOffset;
                _sv.ChangeView(null, _targetOffset, null, disableAnimation: true);
                _timer.Stop();
                return;
            }

            double move = diff * 0.35;
            if (Math.Abs(move) < 2.0)
            {
                move = Math.Sign(diff) * Math.Min(Math.Abs(diff), 2.0);
            }

            _currentOffset += move;
            _sv.ChangeView(null, _currentOffset, null, disableAnimation: true);
        }
    }
}
