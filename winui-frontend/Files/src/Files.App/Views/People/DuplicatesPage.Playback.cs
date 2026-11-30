// Copyright (c) Files Community
// Licensed under the MIT License.

using CommunityToolkit.WinUI;
using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.Media.Playback;

namespace Files.App.Views.People
{
	// One playback bar for all the video copies of a set: play or pause them together, jump them all
	// to the same moment to compare the copies there, and mute them all. GIF copies animate on their
	// cards; every copy restarts from the top together when another one opens.
	public sealed partial class DuplicatesPage
	{
		private readonly Dictionary<UIElement, (BitmapImage Bitmap, string Path)> gifs = [];
		private Microsoft.UI.Dispatching.DispatcherQueueTimer? playbackTimer;
		private bool updatingSlider;
		private bool muteAll;

		private async void StartGif(UIElement card, DuplicateMemberViewModel member)
		{
			if (card.FindDescendant("CopyGif") is not Image image || card.FindDescendant("CopyGifLayer") is not UIElement layer)
				return;
			if (gifs.TryGetValue(card, out var running) && running.Path == member.AbsPath)
				return;
			StopGif(card);
			try
			{
				var bitmap = await (await Task.Run(() => SystemIO.File.ReadAllBytesAsync(member.AbsPath))).ToBitmapAsync(640);
				// The card may show another copy by now (cards are re-prepared while the layout settles).
				if (bitmap is null || MemberOf(card)?.AbsPath != member.AbsPath)
					return;
				image.Source = bitmap;
				layer.Visibility = Visibility.Visible;
				gifs[card] = (bitmap, member.AbsPath);
				RestartAllFromTop();
			}
			// Offline drive or a GIF Windows can't decode: the still thumbnail stays.
			catch (Exception)
			{
			}
		}

		private void StopGif(UIElement card)
		{
			if (!gifs.Remove(card, out var entry))
				return;
			entry.Bitmap.Stop();
			if (card.FindDescendant("CopyGif") is Image image)
				image.Source = null;
			if (card.FindDescendant("CopyGifLayer") is UIElement layer)
				layer.Visibility = Visibility.Collapsed;
		}

		private void RestartAllFromTop()
		{
			foreach (var entry in players.Values)
				Seek(entry.Player.PlaybackSession, TimeSpan.Zero);
			foreach (var entry in gifs.Values)
			{
				entry.Bitmap.Stop();
				entry.Bitmap.Play();
			}
		}

		// Shown, with its clock running, only while the set has a video playing.
		private void UpdatePlaybackBar()
		{
			var any = players.Count > 0;
			PlaybackBar.Visibility = any ? Visibility.Visible : Visibility.Collapsed;
			if (any)
			{
				if (playbackTimer is null)
				{
					playbackTimer = DispatcherQueue.CreateTimer();
					playbackTimer.Interval = TimeSpan.FromMilliseconds(250);
					playbackTimer.Tick += (_, _) => RefreshPlaybackBar();
				}
				if (muteAll)
					foreach (var entry in players.Values)
						entry.Player.IsMuted = true;
				playbackTimer.Start();
				RefreshPlaybackBar();
			}
			else
			{
				playbackTimer?.Stop();
			}
		}

		// The first copy's clock stands for all of them; the bar is as long as the longest copy.
		private MediaPlaybackSession? LeadSession()
			=> players
				.OrderBy(pair => MemberOf(pair.Key)?.Number ?? int.MaxValue)
				.Select(pair => pair.Value.Player.PlaybackSession)
				.FirstOrDefault();

		private void RefreshPlaybackBar()
		{
			if (LeadSession() is not { } lead)
				return;
			var length = players.Values.Max(entry => entry.Player.PlaybackSession.NaturalDuration);
			updatingSlider = true;
			PlaybackSlider.Maximum = Math.Max(length.TotalSeconds, 0.1);
			PlaybackSlider.Value = Math.Min(lead.Position.TotalSeconds, PlaybackSlider.Maximum);
			updatingSlider = false;
			PlaybackPosition.Text = Clock(lead.Position);
			PlaybackLength.Text = Clock(length);
			var playing = lead.PlaybackState == MediaPlaybackState.Playing;
			PlayAllIcon.Glyph = playing ? "" : "";
			Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(PlayAllButton,
				(playing ? Strings.MediaMind_DupPauseAll : Strings.MediaMind_DupPlayAll).GetLocalizedResource());
		}

		private static string Clock(TimeSpan time)
			=> time.TotalHours >= 1 ? time.ToString(@"h\:mm\:ss") : time.ToString(@"m\:ss");

		// A click or drag anywhere on the bar sends every copy to that moment (a shorter copy to its end).
		private void PlaybackSlider_ValueChanged(object sender, Microsoft.UI.Xaml.Controls.Primitives.RangeBaseValueChangedEventArgs e)
		{
			if (updatingSlider)
				return;
			var target = TimeSpan.FromSeconds(e.NewValue);
			foreach (var entry in players.Values)
			{
				var session = entry.Player.PlaybackSession;
				var length = session.NaturalDuration;
				Seek(session, length > TimeSpan.Zero && target > length ? length : target);
			}
			PlaybackPosition.Text = Clock(target);
		}

		private void PlayAll_Click(object sender, RoutedEventArgs e)
		{
			var playing = LeadSession()?.PlaybackState == MediaPlaybackState.Playing;
			foreach (var entry in players.Values)
			{
				if (playing)
					entry.Player.Pause();
				else
					entry.Player.Play();
			}
			RefreshPlaybackBar();
		}

		private void MuteAll_Click(object sender, RoutedEventArgs e)
		{
			muteAll = MuteAllButton.IsChecked == true;
			if (muteAll)
				foreach (var entry in players.Values)
					entry.Player.IsMuted = true;
		}

		// A copy that is still opening can't take a position yet; it starts from the top anyway.
		private static void Seek(MediaPlaybackSession session, TimeSpan position)
		{
			try
			{
				session.Position = position;
			}
			catch (Exception)
			{
			}
		}
	}
}
