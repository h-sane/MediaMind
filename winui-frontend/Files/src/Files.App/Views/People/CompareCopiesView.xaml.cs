// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.Media.Playback;
using Windows.System;

namespace Files.App.Views.People
{
	// Exact copies side by side: look at both, then choose which stays (POST /copies/resolve).
	public sealed partial class CompareCopiesView : UserControl
	{
		private readonly string libraryId;
		private readonly List<CopyPair> pairs;
		private readonly List<MediaPlayer> players = [];
		private int shown = -1;
		// A choice that deletes for good acts on its second click (a dialog can't open a second one).
		private Button? armed;
		private object? armedContent;
		private bool working;

		private CompareCopiesView(string libraryId)
		{
			InitializeComponent();
			this.libraryId = libraryId;
			pairs = FoundCopies.Of(libraryId).ToList();
			foreach (var pair in pairs)
				PairList.Items.Add(new TextBlock { Text = SystemIO.Path.GetFileName(pair.Path), TextTrimming = TextTrimming.CharacterEllipsis });
		}

		public static async Task ShowAsync(XamlRoot xamlRoot, string libraryId)
		{
			// A file gone by other means is no longer a pair. Off the page: a network drive is slow.
			await Task.Run(() =>
			{
				foreach (var pair in FoundCopies.Of(libraryId))
					if (!SystemIO.File.Exists(pair.AbsPath) || !SystemIO.File.Exists(pair.Existing))
						FoundCopies.Remove(libraryId, pair);
			});
			var view = new CompareCopiesView(libraryId)
			{
				Width = Math.Max(640, xamlRoot.Size.Width - 120),
				Height = Math.Max(360, xamlRoot.Size.Height - 220),
			};
			if (view.pairs.Count == 0)
				return;
			if (view.Width < 1100)
			{
				view.ListColumn.Width = new GridLength(120);
				view.SideColumn.Width = new GridLength(190);
			}
			var dialog = new ContentDialog
			{
				XamlRoot = xamlRoot,
				Title = Strings.MediaMind_CopiesTitle.GetLocalizedResource(),
				Content = view,
				CloseButtonText = "Close".GetLocalizedResource(),
			};
			dialog.Resources["ContentDialogMaxWidth"] = view.Width + 64;
			dialog.Resources["ContentDialogMaxHeight"] = view.Height + 220;
			dialog.Opened += (_, _) => view.PairList.SelectedIndex = 0;
			try
			{
				await dialog.ShowAsync();
			}
			finally
			{
				view.StopMedia();
			}
		}

		private CopyPair? Current => shown >= 0 && shown < pairs.Count ? pairs[shown] : null;

		private void PairList_SelectionChanged(object sender, SelectionChangedEventArgs e)
		{
			shown = PairList.SelectedIndex;
			Disarm();
			StopMedia();
			NoteText.Text = string.Empty;
			if (Current is not { } pair)
				return;
			CountText.Text = Counts.Format(Strings.MediaMind_CopiesCount.GetLocalizedResource(), shown + 1, pairs.Count);
			ThereTitle.Text = Counts.Format(Strings.MediaMind_CopiesThere.GetLocalizedResource(), SystemIO.Path.GetFileName(pair.Folder.TrimEnd('\\')));
			Show(WaitingMedia, WaitingFacts, pair.AbsPath, Strings.MediaMind_CopiesWaiting);
			Show(ThereMedia, ThereFacts, pair.Existing, Strings.MediaMind_CopiesThereShort);
		}

		// The file itself with its name, size, date and pixel size, so the two can be told apart.
		private void Show(MediaZoomView view, TextBlock facts, string path, string labelResource)
		{
			var label = labelResource.GetLocalizedResource();
			var name = SystemIO.Path.GetFileName(path);
			view.ResetZoom(true);
			view.ImageName = name;
			facts.Text = label + Environment.NewLine + name;
			try
			{
				var info = new SystemIO.FileInfo(path);
				var about = info.Length.ToSizeString() + ", " + info.LastWriteTime.ToString("g");
				facts.Text += Environment.NewLine + about;
				var text = facts.Text;
				var video = Files.Shared.Helpers.FileExtensionHelpers.IsVideoFile(info.Extension);
				view.ImageVisibility = video ? Visibility.Collapsed : Visibility.Visible;
				view.PlayerVisibility = video ? Visibility.Visible : Visibility.Collapsed;
				var pair = Current;
				void Size(uint width, uint height) => DispatcherQueue.TryEnqueue(() =>
				{
					if (Current == pair && width > 0)
						facts.Text = text + Environment.NewLine + width + " x " + height;
				});
				if (video)
				{
					// Muted: two videos at once would talk over each other; the speaker button unmutes one.
					var player = new MediaPlayer { AutoPlay = true, IsLoopingEnabled = true, IsMuted = true };
					player.MediaOpened += (p, _) => Size(p.PlaybackSession.NaturalVideoWidth, p.PlaybackSession.NaturalVideoHeight);
					player.Source = Windows.Media.Core.MediaSource.CreateFromUri(MediaMindPaths.FileUri(path));
					players.Add(player);
					view.SetPlayer(player);
					return;
				}
				var picture = new BitmapImage();
				picture.ImageOpened += (_, _) => Size((uint)picture.PixelWidth, (uint)picture.PixelHeight);
				picture.UriSource = MediaMindPaths.FileUri(path);
				view.ImageSource = picture;
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not show a copy");
				facts.Text += Environment.NewLine + Strings.MediaMind_ReviewPreviewFailed.GetLocalizedResource();
			}
		}

		private void StopMedia()
		{
			foreach (var view in new[] { WaitingMedia, ThereMedia })
			{
				view.SetPlayer(null);
				view.ImageSource = null;
			}
			foreach (var player in players)
			{
				player.Pause();
				(player.Source as IDisposable)?.Dispose();
				player.Dispose();
			}
			players.Clear();
		}

		private async void Media_OpenRequested(object sender, RoutedEventArgs e)
		{
			if (Current is not { } pair)
				return;
			try
			{
				await Launcher.LaunchFileAsync(await MediaMindPaths.FileAsync(sender == WaitingMedia ? pair.AbsPath : pair.Existing));
			}
			// The drive may be offline; the view already says what it can.
			catch (Exception)
			{
			}
		}

		private void Disarm()
		{
			if (armed is not null)
				armed.Content = armedContent;
			armed = null;
		}

		private async void Answer_Click(object sender, RoutedEventArgs e)
		{
			if (working || sender is not Button { Tag: string action } button || Current is not { } pair)
				return;
			var trash = Ioc.Default.GetRequiredService<IStorageTrashBinService>();
			// Every file that goes: one of them on a drive with no Recycle Bin makes it for good.
			string[] goes = action switch { "keep_existing" => [pair.AbsPath], "keep_new" => [pair.Existing], "delete_both" => [pair.AbsPath, pair.Existing], _ => [] };
			var permanent = false;
			foreach (var path in goes)
				permanent |= !await trash.CanGoTrashBin(path);
			if ((permanent || action == "delete_both") && armed != button)
			{
				Disarm();
				armed = button;
				armedContent = button.Content;
				button.Content = (permanent ? Strings.MediaMind_CopiesConfirmForGood : Strings.MediaMind_CopiesConfirm).GetLocalizedResource();
				NoteText.Text = (permanent ? Strings.MediaMind_ReviewDeletePermanent : Strings.MediaMind_ReviewDeleteToBin).GetLocalizedResource();
				return;
			}
			Disarm();
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (engine.Api is null)
			{
				NoteText.Text = Strings.MediaMind_TeachEngineDown.GetLocalizedResource();
				return;
			}
			working = true;
			Ring.IsActive = true;
			Answers.IsHitTestVisible = PairList.IsEnabled = false;
			// A playing file can't be moved or deleted.
			StopMedia();
			try
			{
				await engine.Api.Teach.ResolveCopyAsync(pair.LibraryId, new(pair.Path, pair.Existing, action, permanent));
				FoundCopies.Remove(libraryId, pair);
				var at = shown;
				pairs.RemoveAt(at);
				PairList.Items.RemoveAt(at);
				if (pairs.Count == 0)
				{
					CountText.Text = Strings.MediaMind_CopiesDone.GetLocalizedResource();
					Answers.Visibility = Visibility.Collapsed;
				}
				else
					PairList.SelectedIndex = Math.Min(at, pairs.Count - 1);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not resolve a copy");
				PairList_SelectionChanged(PairList, null!);
				NoteText.Text = ex.Message;
			}
			finally
			{
				working = false;
				Ring.IsActive = false;
				Answers.IsHitTestVisible = PairList.IsEnabled = true;
			}
		}
	}
}
