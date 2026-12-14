// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Files.App.ViewModels.People;
using Files.App.ViewModels.UserControls.MediaMind;
using Files.App.Views.People;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.Media.Playback;
using Windows.System;

namespace Files.App.Views.MediaMind
{
	// One picture of the row full height: the whole picture with zoom, or the video playing with
	// sound (MediaZoomView, as in Who's who); for a copy, the one already there beside it. Its own
	// answers sit in the column on the right; Left/Right walk the row. Full screen hides the rows
	// and maximizes the window this page is in (the main window or the tray's Suggestions window).
	public sealed partial class SuggestionsView
	{
		private int viewerIndex = -1;
		private bool fullScreen;
		private bool maximizedForFullScreen;
		private readonly List<MediaPlayer> players = [];
		private readonly FileFacesViewModel fileFaces = new();
		private FileFaceViewModel? pickedFace;

		private bool IsViewerOpen => ViewerPanel.Visibility == Visibility.Visible;

		private SuggestionEntry? CurrentEntry
			=> shownGroup is { } group && viewerIndex >= 0 && viewerIndex < group.Entries.Count ? group.Entries[viewerIndex] : null;

		private void ViewEntry_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.DataContext is SuggestionEntry entry)
				OpenViewer(entry);
		}

		private void EntryGrid_DoubleTapped(object sender, DoubleTappedRoutedEventArgs e)
		{
			if ((e.OriginalSource as FrameworkElement)?.DataContext is SuggestionEntry entry)
				OpenViewer(entry);
		}

		private void OpenViewer(SuggestionEntry entry)
		{
			if (shownGroup is not { } group)
				return;
			var index = group.Entries.IndexOf(entry);
			if (index < 0)
				return;
			var kind = group.Kind;
			ViewerCopyAnswers.Visibility = Show(kind == SuggestionKind.Copy);
			ViewerDupAnswers.Visibility = Show(kind == SuggestionKind.Duplicate);
			ViewerQuestionAnswers.Visibility = Show(kind == SuggestionKind.Question);
			ViewerUnknownAnswers.Visibility = Show(kind == SuggestionKind.Unknown);
			ViewerSameAnswers.Visibility = Show(kind == SuggestionKind.SamePerson);
			ViewerFiledAnswers.Visibility = Show(kind == SuggestionKind.Filed && group.CanUndo);
			ViewerCheckAnswers.Visibility = Show(kind == SuggestionKind.Consistency);
			ViewerWrongAnswers.Visibility = Show(kind == SuggestionKind.WrongFolder);
			ViewerPerson.Visibility = Show(kind == SuggestionKind.Question);
			ViewerPerson.DisplayName = group.PersonName;
			ViewerPerson.ProfilePicture = AnswersPerson.ProfilePicture;
			ViewerQuestion.Text = AnswersTitle.Text;
			ViewerYesButton.Content = F(Strings.MediaMindSugg_YesOne, group.PersonName);
			ViewerNoButton.Content = F(Strings.MediaMindSugg_NoOne, group.PersonName);
			ViewerPutBackButton.Content = group.PersonName.Length > 0
				? F(Strings.MediaMindSugg_NotPerson, group.PersonName)
				: T(Strings.MediaMindSugg_PutBackOne);

			ViewerPanel.Visibility = Visibility.Visible;
			MiddlePanel.Visibility = Visibility.Collapsed;
			AnswersScroller.Visibility = Visibility.Collapsed;
			ShowEntry(index);
			Focus(FocusState.Programmatic);
		}

		private void CloseViewer()
		{
			if (!IsViewerOpen)
				return;
			StopMedia();
			SetFullScreen(false);
			ViewerPanel.Visibility = Visibility.Collapsed;
			MiddlePanel.Visibility = Visibility.Visible;
			AnswersScroller.Visibility = Visibility.Visible;
			viewerIndex = -1;
			if (narrow)
				ShowNarrowDetail(true);
		}

		private void ShowEntry(int index)
		{
			if (shownGroup is not { } group || group.Entries.Count == 0)
			{
				CloseViewer();
				return;
			}
			viewerIndex = Math.Clamp(index, 0, group.Entries.Count - 1);
			var entry = group.Entries[viewerIndex];
			ViewerTitle.Text = entry.FileName;
			ToolTipService.SetToolTip(ViewerTitle, entry.Path);
			ViewerNote.Text = entry.IsPair ? entry.OtherPath : entry.Note;
			ViewerPosition.Text = F(Strings.MediaMindSugg_Position, viewerIndex + 1, group.Entries.Count);
			ViewerPreviousButton.IsEnabled = viewerIndex > 0;
			ViewerNextButton.IsEnabled = viewerIndex < group.Entries.Count - 1;
			ViewerFacts.Text = Facts(entry);
			ViewerMoveRightButton.Content = MoveRightLabel([entry]);
			ViewerMoveRightButton.IsEnabled = entry.MoveTo.Length > 0;
			ViewerYesAllButton.Content = F(Strings.MediaMindSugg_YesAllRow, group.Entries.Count, group.PersonName);
			ViewerYesAllButton.Visibility = Show(group.Kind == SuggestionKind.Question && group.Entries.Count > 1);

			ViewerOtherColumn.Width = entry.IsPair ? new GridLength(1, GridUnitType.Star) : new GridLength(0);
			ViewerOtherFrame.Visibility = Show(entry.IsPair);
			ViewerNewLabel.Visibility = Show(entry.IsPair);
			ViewerNewLabelText.Text = T(group.Kind == SuggestionKind.Duplicate ? Strings.MediaMindSugg_ThisOne : Strings.MediaMindSugg_JustArrived);
			var canKeepSide = entry.IsPair && group.Kind is SuggestionKind.Copy or SuggestionKind.Duplicate;
			ViewerKeepNewButton.Visibility = ViewerKeepOtherButton.Visibility = Show(canKeepSide);
			ViewerKeepNewButton.IsEnabled = ViewerKeepOtherButton.IsEnabled = group.CanAct;
			ViewerNewFacts.Text = entry.IsPair ? Describe(entry.Path) : string.Empty;
			ViewerOtherFacts.Text = entry.IsPair ? Describe(entry.OtherPath) : string.Empty;

			StopMedia();
			ShowMedia(ViewerMedia, ViewerMediaError, entry.Path, entry, entry.IsPair ? ViewerNewFacts : null);
			if (entry.IsPair)
				ShowMedia(ViewerOtherMedia, ViewerOtherError, entry.OtherPath, entry, ViewerOtherFacts);
			ShowFileFaces(group.Kind, entry);
			_ = ShowClosestAsync(ViewerClosestPanel, ViewerClosestTitle, group.Kind == SuggestionKind.Question ? entry : null, viewer: true);
		}

		// ---- The people in the file ----

		// Copies and duplicates ask about the files, not about who is in them.
		private void ShowFileFaces(SuggestionKind kind, SuggestionEntry entry)
		{
			PickFace(null);
			if (entry.IsPair || kind is SuggestionKind.Copy or SuggestionKind.Duplicate || entry.Path.Length == 0)
				fileFaces.Clear();
			else if (entry.FaceId > 0 && entry.FaceLibraryId.Length > 0)
				_ = fileFaces.LoadAsync(entry.FaceLibraryId, entry.FaceId);
			else
				_ = fileFaces.LoadByPathAsync(entry.Path);
		}

		// While a face other than the asked one is picked, the answers wait: they are not about it.
		private void PickFace(FileFaceViewModel? face)
		{
			pickedFace = face;
			fileFaces.Select(face);
			ViewerYesButton.IsEnabled = ViewerYesAllButton.IsEnabled = ViewerNoButton.IsEnabled = ViewerElseButton.IsEnabled = face is null;
			EnableViewerClosest(face is null);
		}

		// A face was renamed or un-named from the strip: the lists follow, the answers come back.
		private void FileFace_Corrected(FaceCorrection correction)
		{
			PickFace(null);
			_ = ViewModel.RefreshAsync();
		}

		// A video goes to where the face was seen; a picture outlines it.
		private async void ViewerFace_Clicked(object? sender, FileFaceViewModel face)
		{
			if (CurrentEntry is not { } entry)
				return;
			var unpick = pickedFace == face || face.IsAsked && shownGroup?.Kind == SuggestionKind.Question;
			var wasPicture = pickedFace is not null && !entry.IsVideo;
			PickFace(unpick ? null : face);
			if (face.Face.At is double at && ViewerMedia.Player is { } player)
				FileFacesStrip.Seek(player, at);
			if (entry.IsVideo)
				return;
			if (unpick)
			{
				if (wasPicture)
					ShowMedia(ViewerMedia, ViewerMediaError, entry.Path, entry);
				return;
			}
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				var outlined = await (await engine.Api.Teach.FrameAsync(face.LibraryId, face.Face.FaceId)).ToBitmapAsync();
				if (CurrentEntry == entry && pickedFace == face && outlined is not null)
					ViewerMedia.ImageSource = outlined;
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not outline a face in a suggestion");
			}
		}

		// Size and date of a file, so two copies can be told apart.
		private static string Describe(string path)
		{
			try
			{
				var info = new SystemIO.FileInfo(path);
				return info.Exists
					? Counts.Format(Strings.MediaMindSugg_Facts.GetLocalizedResource(), info.Length.ToSizeString(), info.LastWriteTime.ToString("g"))
					: Strings.MediaMindSugg_Unreadable.GetLocalizedResource();
			}
			catch (Exception)
			{
				return Strings.MediaMindSugg_Unreadable.GetLocalizedResource();
			}
		}

		// Size and date of the picture (and of the one already there), so two copies can be told apart.
		private static string Facts(SuggestionEntry entry)
		{
			if (entry.Path.Length == 0)
				return string.Empty;
			if (!entry.IsPair)
				return Describe(entry.Path);
			return Counts.Format(Strings.MediaMindSugg_PairFacts.GetLocalizedResource(), Describe(entry.Path)) + Environment.NewLine
				+ Counts.Format(Strings.MediaMindSugg_ThereFacts.GetLocalizedResource(), Describe(entry.OtherPath));
		}

		// The whole picture from the file itself (full resolution); the engine's thumbnail when Windows
		// can't decode it; a video plays looping with sound.
		// facts: the side's label, which gets the picture's width and height once it has opened.
		private void ShowMedia(MediaZoomView view, TextBlock error, string path, SuggestionEntry entry, TextBlock? facts = null)
		{
			error.Visibility = Visibility.Collapsed;
			view.ResetZoom(true);
			view.ImageSource = null;
			view.ImageName = SystemIO.Path.GetFileName(path);
			if (path.Length == 0)
			{
				ShowMediaError(view, error);
				return;
			}
			var isVideo = Files.Shared.Helpers.FileExtensionHelpers.IsVideoFile(SystemIO.Path.GetExtension(path));
			view.ImageVisibility = Show(!isVideo);
			view.PlayerVisibility = Show(isVideo);
			try
			{
				if (isVideo)
				{
					var player = new MediaPlayer { AutoPlay = true, IsLoopingEnabled = true };
					player.MediaFailed += (_, _) => DispatcherQueue.TryEnqueue(() =>
					{
						if (players.Contains(player))
							ShowMediaError(view, error);
					});
					player.Source = Windows.Media.Core.MediaSource.CreateFromUri(MediaMindPaths.FileUri(path));
					players.Add(player);
					view.SetPlayer(player);
					return;
				}
				var picture = new BitmapImage();
				if (facts is not null)
					picture.ImageOpened += (_, _) =>
					{
						if (CurrentEntry == entry && picture.PixelWidth > 0)
							facts.Text = F(Strings.MediaMindSugg_SideFacts, Describe(path), picture.PixelWidth, picture.PixelHeight);
					};
				picture.ImageFailed += async (_, _) =>
				{
					var fallback = await ThumbnailAsync(path);
					if (CurrentEntry != entry)
						return;
					if (fallback is null)
						ShowMediaError(view, error);
					else
						view.ImageSource = fallback;
				};
				picture.UriSource = MediaMindPaths.FileUri(path);
				view.ImageSource = picture;
			}
			catch (Exception)
			{
				ShowMediaError(view, error);
			}
		}

		private static async Task<BitmapImage?> ThumbnailAsync(string path)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				return engine.Api is null ? null : await (await engine.Api.Fs.ThumbnailAsync(path, 1024)).ToBitmapAsync();
			}
			catch (Exception)
			{
				return null;
			}
		}

		private static void ShowMediaError(MediaZoomView view, TextBlock error)
		{
			view.ImageVisibility = Visibility.Collapsed;
			view.PlayerVisibility = Visibility.Collapsed;
			error.Text = Strings.MediaMindSugg_CantShow.GetLocalizedResource();
			error.Visibility = Visibility.Visible;
		}

		private void StopMedia()
		{
			ViewerMedia.SetPlayer(null);
			ViewerOtherMedia.SetPlayer(null);
			ViewerMedia.ImageSource = null;
			ViewerOtherMedia.ImageSource = null;
			foreach (var player in players)
			{
				player.Pause();
				(player.Source as IDisposable)?.Dispose();
				player.Dispose();
			}
			players.Clear();
		}

		private void ViewerBack_Click(object sender, RoutedEventArgs e)
			=> CloseViewer();

		private void ViewerPrevious_Click(object sender, RoutedEventArgs e)
			=> ShowEntry(viewerIndex - 1);

		private void ViewerNext_Click(object sender, RoutedEventArgs e)
			=> ShowEntry(viewerIndex + 1);

		private void ViewerFullScreen_Click(object sender, RoutedEventArgs e)
			=> SetFullScreen(!fullScreen);

		private string? ViewerPath(object sender)
			=> CurrentEntry is not { } entry ? null : (sender as FrameworkElement)?.Tag as string == "other" ? entry.OtherPath : entry.Path;

		private async void ViewerOpen_Click(object sender, RoutedEventArgs e)
		{
			if (ViewerPath(sender) is not { Length: > 0 } path)
				return;
			StopMedia();
			try
			{
				await Launcher.LaunchFileAsync(await MediaMindPaths.FileAsync(path));
			}
			// The drive may be offline; the viewer already says when it can't show the picture.
			catch (Exception)
			{
			}
		}

		// Deletes the file on screen (either side of a pair), after asking.
		private async void ViewerDelete_Click(object sender, RoutedEventArgs e)
			=> await DeleteShownAsync(sender);

		private async Task DeleteShownAsync(object sender)
		{
			if (shownGroup is not { } group || ViewerPath(sender) is not { Length: > 0 } path)
				return;
			// A copy or a duplicate has its own record: removing it through that keeps the card right.
			if (group.Kind is SuggestionKind.Copy or SuggestionKind.Duplicate)
			{
				_ = RemoveCopiesAsync(One(), (sender as FrameworkElement)?.Tag as string == "other" ? "there" : "new");
				return;
			}
			if (await DeleteConfirmation.ConfirmRemoveAsync(XamlRoot, path, RemoveAskKey) is not { } permanent)
				return;
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (engine.Api is null)
				return;
			// A file that is playing cannot be deleted.
			StopMedia();
			try
			{
				var report = await engine.Api.FsOps.DeleteAsync([path], permanent);
				if (!report.Ok)
					ShowMediaError(ViewerMedia, ViewerMediaError);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not delete a suggested file");
			}
			await ViewModel.RefreshAsync();
			ShowEntry(viewerIndex);
		}

		private async void ViewerShowInFolder_Click(object sender, RoutedEventArgs e)
		{
			if (ViewerPath(sender) is { Length: > 0 } path)
				await MediaMindWindows.ShowFileInFolderAsync(path);
		}

		// ---- Answers for the picture on screen ----

		private IReadOnlyList<SuggestionEntry> One()
			=> CurrentEntry is { } entry ? new[] { entry } : Array.Empty<SuggestionEntry>();

		private void ViewerRemoveNew_Click(object sender, RoutedEventArgs e)
			=> _ = RemoveCopiesAsync(One(), "new");

		private void ViewerRemoveOther_Click(object sender, RoutedEventArgs e)
			=> _ = RemoveCopiesAsync(One(), "there");

		private void ViewerDeleteBoth_Click(object sender, RoutedEventArgs e)
			=> _ = RemoveCopiesAsync(One(), "both");

		private void ViewerKeepBoth_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.KeepCopiesAsync(group, One());
		}

		private void ViewerRemoveFlagged_Click(object sender, RoutedEventArgs e)
			=> _ = RemoveCopiesAsync(One(), "new");

		// "Keep this one" on either side of a pair: the other side goes, after asking.
		private void ViewerKeepSide_Click(object sender, RoutedEventArgs e)
			=> _ = RemoveCopiesAsync(One(), (sender as FrameworkElement)?.Tag as string == "other" ? "new" : "there");

		private void ViewerNotDuplicate_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.NotDuplicatesAsync(group, One());
		}

		private void ViewerYes_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.AnswerQuestionsAsync(group, One(), true);
		}

		private void ViewerNo_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.AnswerQuestionsAsync(group, One(), false);
		}

		private void ViewerElseBox_QuerySubmitted(AutoSuggestBox sender, AutoSuggestBoxQuerySubmittedEventArgs args)
		{
			var name = (args.ChosenSuggestion as string ?? sender.Text).Trim();
			ViewerElseFlyout.Hide();
			sender.Text = string.Empty;
			if (name.Length > 0 && shownGroup is { } group)
				_ = ViewModel.AnswerQuestionsAsync(group, One(), false, name);
		}

		private void ViewerNotThisOne_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.NotThisOneAsync(group, One());
		}

		private void ViewerPutBack_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.PutBackAsync(group, One());
		}

		private void ViewerMoveOut_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.MoveOutAsync(group, One());
		}

		private void ViewerKeepHere_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				ViewModel.KeepHere(group, One());
		}

		private void ViewerMoveRight_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.MoveMisplacedAsync(group, One());
		}

		private void ViewerBelongsHere_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.KeepMisplacedAsync(group, One());
		}

		// ---- Keys and full screen ----

		// Left/Right walk, F full screen, Esc leaves full screen then the viewer, Delete removes (asks
		// first), Y/N answer "is this …?". Typing in a name box is left alone.
		private void Root_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (!IsViewerOpen || e.OriginalSource is TextBox or AutoSuggestBox)
				return;
			var kind = shownGroup?.Kind;
			switch (e.Key)
			{
				case VirtualKey.Left:
					ShowEntry(viewerIndex - 1);
					break;
				case VirtualKey.Right:
					ShowEntry(viewerIndex + 1);
					break;
				case VirtualKey.F:
					SetFullScreen(!fullScreen);
					break;
				case VirtualKey.Escape when fullScreen:
					SetFullScreen(false);
					break;
				case VirtualKey.Escape:
					CloseViewer();
					break;
				case VirtualKey.Delete when kind == SuggestionKind.Copy:
					ViewerRemoveNew_Click(this, new RoutedEventArgs());
					break;
				case VirtualKey.Delete when kind == SuggestionKind.Duplicate:
					ViewerRemoveFlagged_Click(this, new RoutedEventArgs());
					break;
				case VirtualKey.Y when kind == SuggestionKind.Question && pickedFace is null:
					ViewerYes_Click(this, new RoutedEventArgs());
					break;
				case VirtualKey.N when kind == SuggestionKind.Question && pickedFace is null:
					ViewerNo_Click(this, new RoutedEventArgs());
					break;
				default:
					return;
			}
			e.Handled = true;
		}

		private void SetFullScreen(bool on)
		{
			if (on == fullScreen)
				return;
			fullScreen = on;
			HeaderGrid.Visibility = Show(!on);
			GroupList.Visibility = Show(!on && !(narrow && !showingList));
			ListColumn.Width = on ? new GridLength(0) : narrow ? ListColumn.Width : new GridLength(300);
			ViewerFullScreenIcon.Glyph = on ? "" : "";

			if (XamlRoot?.ContentIslandEnvironment?.AppWindowId is not { } id
				|| AppWindow.GetFromWindowId(id)?.Presenter is not OverlappedPresenter presenter)
				return;
			if (on && presenter.State is not OverlappedPresenterState.Maximized)
			{
				presenter.Maximize();
				maximizedForFullScreen = true;
			}
			else if (!on && maximizedForFullScreen)
			{
				if (presenter.State is OverlappedPresenterState.Maximized)
					presenter.Restore();
				maximizedForFullScreen = false;
			}
			if (!on && narrow)
				ShowNarrowDetail(!showingList);
		}
	}
}
