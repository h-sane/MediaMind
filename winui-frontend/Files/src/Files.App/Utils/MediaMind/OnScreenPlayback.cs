// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.UI.Dispatching;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Windows.Foundation;
using Windows.Media.Playback;

namespace Files.App.Utils.MediaMind
{
	// MediaMind: a video plays only while it can be seen. Leaving a page stops its videos, but a page
	// in another tab, a section switched away inside a page, or a hidden or minimised window stays
	// alive, and its video went on playing unseen (2026-10-11: sound with no video anywhere on
	// screen). Every MediaMind player is watched here: paused while its picture is not on screen,
	// and resumed when it is back, if this paused it.
	internal static class OnScreenPlayback
	{
		private sealed class Entry
		{
			public required WeakReference<MediaPlayerElement> Element { get; init; }
			public required WeakReference<MediaPlayer> Player { get; init; }
			public bool PausedHere { get; set; }

			// AutoPlay as the page set it, held off while paused here: a player paused while still
			// opening would otherwise start by itself once open, unseen.
			public bool AutoPlay { get; set; }
		}

		private static readonly List<Entry> entries = [];
		private static DispatcherQueueTimer? timer;

		public static void Watch(MediaPlayerElement element, MediaPlayer player)
		{
			entries.RemoveAll(e => !e.Element.TryGetTarget(out var el) || el == element);
			entries.Add(new() { Element = new(element), Player = new(player) });
			if (timer is null)
			{
				timer = DispatcherQueue.GetForCurrentThread().CreateTimer();
				timer.Interval = TimeSpan.FromMilliseconds(400);
				timer.Tick += (_, _) => Check();
			}
			timer.Start();
		}

		private static void Check()
		{
			foreach (var entry in entries.ToList())
			{
				// Gone, or the element shows another player (or none) now: no longer this entry's business
				if (!entry.Element.TryGetTarget(out var element) || !entry.Player.TryGetTarget(out var player)
					|| element.MediaPlayer != player)
				{
					entries.Remove(entry);
					continue;
				}
				try
				{
					var playing = player.PlaybackSession.PlaybackState is MediaPlaybackState.Playing or MediaPlaybackState.Buffering or MediaPlaybackState.Opening;
					if (!IsOnScreen(element))
					{
						if (playing)
						{
							entry.AutoPlay = player.AutoPlay;
							player.AutoPlay = false;
							player.Pause();
							entry.PausedHere = true;
						}
					}
					else if (entry.PausedHere)
					{
						entry.PausedHere = false;
						player.AutoPlay = entry.AutoPlay;
						player.Play();
					}
				}
				// Disposed by its page meanwhile
				catch (Exception)
				{
					entries.Remove(entry);
				}
			}
			if (entries.Count == 0)
				timer?.Stop();
		}

		private static bool IsOnScreen(FrameworkElement element)
		{
			if (element.XamlRoot is not { IsHostVisible: true } root || root.Content is null || element.ActualWidth <= 0)
				return false;
			if (root == MainWindow.Instance.Content?.XamlRoot
				&& MainWindow.Instance.AppWindow.Presenter is OverlappedPresenter { State: OverlappedPresenterState.Minimized })
				return false;
			DependencyObject? node = element;
			while (node is not null)
			{
				if (node is UIElement ui && (ui.Visibility != Visibility.Visible || ui.Opacity == 0))
					return false;
				// Scrolled out of a list's view (a set of copies taller than the page)
				if (node is ScrollViewer viewer && node != element)
				{
					var box = element.TransformToVisual(viewer).TransformBounds(new Rect(0, 0, element.ActualWidth, element.ActualHeight));
					if (box.Bottom <= 0 || box.Right <= 0 || box.Top >= viewer.ActualHeight || box.Left >= viewer.ActualWidth)
						return false;
				}
				if (node == root.Content)
					return true;
				node = VisualTreeHelper.GetParent(node);
			}
			// Not attached to the window's tree: another tab's page
			return false;
		}
	}
}
