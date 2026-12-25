// Copyright (c) Files Community
// Licensed under the MIT License.

using CommunityToolkit.WinUI;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Windows.Media.Playback;
using Windows.System;

namespace Files.App.Views.People
{
	// Needs your check: keyboard answers, delete, zoom, the video's controls and full screen.
	public sealed partial class TeachPage
	{
		// --- Keyboard ---------------------------------------------------------------

		// Listened for on the window, not the review panel: clicking an answer button (which is
		// disabled while it saves) otherwise takes focus off the panel and the keys stop working.
		private UIElement? keyRoot;
		private KeyEventHandler? windowKeyDown;

		private void Page_Loaded(object sender, RoutedEventArgs e)
		{
			Page_Unloaded(sender, e);
			keyRoot = MainWindow.Instance.Content;
			windowKeyDown ??= Window_KeyDown;
			keyRoot.AddHandler(KeyDownEvent, windowKeyDown, true);
		}

		private void Page_Unloaded(object sender, RoutedEventArgs e)
		{
			if (keyRoot is not null && windowKeyDown is not null)
				keyRoot.RemoveHandler(KeyDownEvent, windowKeyDown);
			keyRoot = null;
		}

		// Y = yes, N = no, 1-5 = one of the closest people, S = skip, D or Del = delete,
		// F = full screen, Esc = leave it, 0 = fit. Typing in a text box, Ctrl/Alt shortcuts and
		// anything typed while It's someone else is open (its list takes letters too) are left alone.
		private async void Window_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (appInstance is not { IsCurrentPane: true }
				|| ReviewElse.IsOpen
				|| HotKeyHelpers.GetCurrentKeyModifiers() is not KeyModifiers.None
				|| e.OriginalSource is DependencyObject source && (source.FindAscendantOrSelf<TextBox>() is not null || source.FindAscendantOrSelf<AutoSuggestBox>() is not null))
				return;
			if (ViewModel.Viewer.IsOpen)
			{
				e.Handled = ViewerKey(e.Key);
				return;
			}
			if (ViewModel.IsShowingNoFaces)
			{
				if (NoFaceKey(e.Key, e.Handled))
					e.Handled = true;
				return;
			}
			// Ignored files has no keys of its own; the faces' keys must not act on a hidden grid.
			if (ViewModel.IsShowingIgnored)
				return;
			if (ViewModel.IsPlacingGroups)
			{
				// The list moves its own selection with the arrows when it has focus.
				if (GroupKey(e.Key, e.Handled))
					e.Handled = true;
				return;
			}
			if (!ViewModel.IsReviewing)
				return;

			var review = ViewModel.Review;
			switch (e.Key)
			{
				case VirtualKey.Y when review.CanAnswer:
					e.Handled = true;
					await review.YesAsync();
					break;
				case VirtualKey.N when review.CanAnswer:
					e.Handled = true;
					await review.NoAsync();
					break;
				case VirtualKey.S:
					e.Handled = true;
					review.Skip();
					break;
				case VirtualKey.A when review.SelectAllVisibility == Visibility.Visible:
				case VirtualKey.Escape when review.IsChoosingMany:
					e.Handled = true;
					ToggleSamePerson();
					break;
				case VirtualKey.I when review.CanDecide:
					e.Handled = true;
					await review.IgnoreAsync();
					break;
				case VirtualKey.D or VirtualKey.Delete when review.CanDecide:
					e.Handled = true;
					await DeleteAsync();
					break;
				case VirtualKey.F:
					e.Handled = true;
					SetFocusMode(!focusMode);
					break;
				case VirtualKey.Escape when focusMode:
					e.Handled = true;
					SetFocusMode(false);
					break;
				case VirtualKey.Number0 or VirtualKey.NumberPad0:
					e.Handled = true;
					PreviewMedia.ResetZoom(false);
					break;
				default:
				{
					var index = ClosestKeyIndex(e.Key);
					if (index >= 0 && index < review.Closest.Count && review.CanDecide)
					{
						e.Handled = true;
						await review.PickAsync(review.Closest[index]);
					}
					break;
				}
			}
		}

		private void ReviewSelectAll_Click(object sender, RoutedEventArgs e)
		{
			ToggleSamePerson();
			FocusQueue();
		}

		// All the cards about the current card's person, or back to just the current one. The
		// list owns the selection; its SelectionChanged tells the view model.
		private void ToggleSamePerson()
		{
			var review = ViewModel.Review;
			if (review.IsChoosingMany)
			{
				foreach (var other in ReviewList.SelectedItems.OfType<TeachReviewItemViewModel>().Where(i => i != review.Current).ToList())
					ReviewList.SelectedItems.Remove(other);
				return;
			}
			foreach (var item in review.SamePerson)
				if (!ReviewList.SelectedItems.Contains(item))
					ReviewList.SelectedItems.Add(item);
		}

		private void ChosenGrid_ContainerContentChanging(ListViewBase sender, ContainerContentChangingEventArgs args)
		{
			if (args.InRecycleQueue || args.Item is not TeachReviewItemViewModel item)
				return;
			item.EnsureThumbnail();
			AutomationProperties.SetName(args.ItemContainer, Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewLeaveOut.GetLocalizedResource(), item.ToString()));
		}

		private void ChosenGrid_ItemClick(object sender, ItemClickEventArgs e)
		{
			ReviewList.SelectedItems.Remove(e.ClickedItem);
			FocusQueue();
		}

		// 1-5 on the number row or the number pad: the closest row's first to fifth name; -1 otherwise.
		private static int ClosestKeyIndex(VirtualKey key)
		{
			if (key >= VirtualKey.Number1 && key <= VirtualKey.Number5)
				return (int)key - (int)VirtualKey.Number1;
			if (key >= VirtualKey.NumberPad1 && key <= VirtualKey.NumberPad5)
				return (int)key - (int)VirtualKey.NumberPad1;
			return -1;
		}

		// A face of "People in this video": the video goes to where it was seen.
		private void ReviewFace_Clicked(object? sender, ViewModels.People.FileFaceViewModel face)
		{
			ViewModel.Review.PickFace(face);
			if (face.Face.At is double at && PreviewMedia.Player is { } player)
				FileFacesStrip.Seek(player, at);
			FocusQueue();
		}

		private void ViewerFace_Clicked(object? sender, ViewModels.People.FileFaceViewModel face)
		{
			ViewModel.Viewer.PickFace(face);
			if (face.Face.At is double at && ViewerMedia.Player is { } player)
				FileFacesStrip.Seek(player, at);
		}

		private async void GroupFace_Clicked(object? sender, ViewModels.People.FileFaceViewModel face)
		{
			if (face.Face.At is double at && GroupMedia.Player is { } player)
				FileFacesStrip.Seek(player, at);
			await ViewModel.ShowGroupFaceAsync(face);
		}

		private async void ReviewIgnore_Click(object sender, RoutedEventArgs e)
		{
			await ViewModel.Review.IgnoreAsync();
			FocusQueue();
		}

		// The current person's colour: a soft diagonal wash over the review area and a matching
		// edge on the picture. Kept faint so photos read true; it only has to register.
		private void ApplyPersonTint()
		{
			if (ViewModel.Review.Current is not { } item)
			{
				ReviewPanel.Background = null;
				PreviewFrame.BorderBrush = null;
				return;
			}
			var c = item.TintColor;
			ReviewPanel.Background = new LinearGradientBrush
			{
				StartPoint = new(0, 0),
				EndPoint = new(1, 1),
				GradientStops =
				{
					new GradientStop { Color = Windows.UI.Color.FromArgb(0x40, c.R, c.G, c.B), Offset = 0 },
					new GradientStop { Color = Windows.UI.Color.FromArgb(0x14, c.R, c.G, c.B), Offset = 0.55 },
					new GradientStop { Color = Windows.UI.Color.FromArgb(0x00, c.R, c.G, c.B), Offset = 1 },
				},
			};
			PreviewFrame.BorderBrush = new SolidColorBrush(Windows.UI.Color.FromArgb(0x80, c.R, c.G, c.B));
		}

		// --- Copies ---------------------------------------------------------------------

		private void UpdateCopiesButton()
		{
			var copies = ViewModel.Review.Current is { } item ? ViewModel.CopiesOf(item.Match.Path) : null;
			ReviewCopiesButton.Visibility = copies is null ? Visibility.Collapsed : Visibility.Visible;
			if (copies is not { } c)
				return;
			ReviewCopiesText.Text = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewCopies.GetLocalizedResource(), c.Count);
			Label(ReviewCopiesButton, Strings.MediaMind_ReviewCopiesTip);
		}

		private void ReviewCopies_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Review.Current is { } item && ViewModel.CopiesOf(item.Match.Path) is { } c)
				AppInstance.NavigateToPath($"duplicates:{ViewModel.LibraryId}:{c.GroupId}:", typeof(DuplicatesPage));
		}

		// After a click the answer buttons are briefly disabled; put focus back on the queue.
		private void FocusQueue()
			=> ReviewList.Focus(FocusState.Programmatic);

		// --- Delete -----------------------------------------------------------------

		private async void ReviewDelete_Click(object sender, RoutedEventArgs e)
		{
			await DeleteAsync();
			FocusQueue();
		}

		private Task DeleteAsync()
			=> ViewModel.Review.DeleteSelectedFilesAsync(ConfirmDeleteAsync, DeleteFilesAsync);

		private const string DeleteWithoutAskingKey = "MediaMind.Review.DeleteWithoutAsking";

		private void UpdateAskAgainLink()
			=> ReviewAskAgainLink.Visibility = Utils.MediaMind.DeleteConfirmation.IsSkippedAny(DeleteWithoutAskingKey) ? Visibility.Visible : Visibility.Collapsed;

		private void ReviewAskAgain_Click(object sender, RoutedEventArgs e)
		{
			Utils.MediaMind.DeleteConfirmation.SetSkipped(DeleteWithoutAskingKey, false);
			UpdateAskAgainLink();
		}

		private async Task<bool> ConfirmDeleteAsync(IReadOnlyList<string> paths)
		{
			var toBin = Utils.MediaMind.DeleteConfirmation.IsSkipped(DeleteWithoutAskingKey)
				|| await Ioc.Default.GetRequiredService<IStorageTrashBinService>().CanGoTrashBin(paths[0]);
			var ok = await Utils.MediaMind.DeleteConfirmation.ConfirmAsync(XamlRoot, paths, toBin, DeleteWithoutAskingKey);
			UpdateAskAgainLink();
			return ok;
		}

		// The app's own delete, run after the card is already gone: files go to the Recycle Bin
		// where the drive has one (and land in undo history), otherwise they are deleted permanently.
		private async Task<bool> DeleteFilesAsync(IReadOnlyList<string> paths)
		{
			// A file that is playing cannot be deleted.
			if (ViewModel.Review.Current is { } current && paths.Contains(current.Match.AbsPath, StringComparer.OrdinalIgnoreCase))
				StopVideo();
			var items = paths.Select(p => StorageHelpers.FromPathAndType(p, FilesystemItemType.File));
			var result = await AppInstance.FilesystemHelpers.DeleteItemsAsync(items, DeleteConfirmationPolicies.Never, false, true);
			// The disk is the truth: a permanent delete on a network drive can report InProgress,
			// and a mounted vault can show the file for a moment after it is gone.
			var deleted = false;
			for (var i = 0; result != ReturnResult.Cancelled && i < 15 && !(deleted = paths.All(p => !SystemIO.File.Exists(p))); i++)
				await Task.Delay(200);
			return deleted;
		}

		private static void Label(FrameworkElement element, string resource)
		{
			var text = resource.GetLocalizedResource();
			AutomationProperties.SetName(element, text);
			ToolTipService.SetToolTip(element, text);
		}

		// --- Full screen ----------------------------------------------------------------

		// Full screen: the window is maximized (not the full-screen presenter, which hides the
		// minimize/maximize/close buttons), the page header and people list step aside, and the
		// picture takes all the room the list and the answers column leave.
		private bool focusMode;
		private bool focusMaximizedWindow;

		private void ReviewFullScreen_Click(object sender, RoutedEventArgs e)
			=> SetFocusMode(!focusMode);

		private static void ShowFullScreenState(Button button, FontIcon icon, bool on)
		{
			icon.Glyph = on ? "" : "";
			Label(button, on ? Strings.MediaMind_ReviewExitFullScreen : Strings.MediaMind_ReviewFullScreen);
		}

		private void SetFocusMode(bool on)
		{
			if (on == focusMode)
				return;
			focusMode = on;
			HeaderGrid.Visibility = on || ViewModel.Viewer.IsOpen ? Visibility.Collapsed : Visibility.Visible;
			FilterList.Visibility = on ? Visibility.Collapsed : Visibility.Visible;
			ApplyColumns(ContainerGrid.ActualWidth);

			// The same full screen in Needs your check, No one named yet and Group pictures.
			ShowFullScreenState(ReviewFullScreenButton, FullScreenIcon, on);
			ShowFullScreenState(ViewerFullScreenButton, ViewerFullScreenIcon, on);
			ShowFullScreenState(GroupFullScreenButton, GroupFullScreenIcon, on);
			ShowFullScreenState(NoFaceFullScreenButton, NoFaceFullScreenIcon, on);

			if (MainWindow.Instance.AppWindow.Presenter is not OverlappedPresenter presenter)
				return;
			if (on && presenter.State is not OverlappedPresenterState.Maximized)
			{
				presenter.Maximize();
				focusMaximizedWindow = true;
			}
			else if (!on && focusMaximizedWindow)
			{
				if (presenter.State is OverlappedPresenterState.Maximized)
					presenter.Restore();
				focusMaximizedWindow = false;
			}
		}

		// Below this page width the lists beside the picture shrink to their thumbnails, so the
		// picture keeps its room; the answers stay in their column on the right.
		private const double NarrowPageWidth = 1100;

		private void PersonBar_SizeChanged(object sender, SizeChangedEventArgs e)
			=> LayoutPersonBar();

		// The person bar on one row when everything fits with room for the folder line; else the
		// folder line drops to its own row; on a very narrow page every control gets its own row,
		// so no button is ever cut off. Measured from the controls, whose text changes per person.
		private void LayoutPersonBar()
		{
			const double gap = 12, folderRoom = 200;
			var available = PersonBar.ActualWidth - PersonBar.Padding.Left - PersonBar.Padding.Right - 2;
			if (available <= 0)
				return;
			// The grid keeps its three column gaps even around a hidden switch.
			var row = (MembershipSwitch.Visibility == Visibility.Visible ? MembershipSwitch.ActualWidth : 0)
				+ FolderButtons.ActualWidth + MoveFilesButton.ActualWidth + 3 * gap;
			var mode = row + folderRoom <= available ? 0 : row <= available ? 1 : 2;
			void Place(FrameworkElement e, int row, int column, int span)
			{
				Grid.SetRow(e, row);
				Grid.SetColumn(e, column);
				Grid.SetColumnSpan(e, span);
				e.HorizontalAlignment = mode == 2 ? HorizontalAlignment.Left : HorizontalAlignment.Stretch;
			}
			Place(MembershipSwitch, 0, 0, mode == 2 ? 4 : 1);
			Place(PersonFolderPanel, mode == 0 ? 0 : mode == 1 ? 1 : 3, mode == 0 ? 1 : 0, mode == 0 ? 1 : 4);
			Place(FolderButtons, mode == 2 ? 2 : 0, mode == 2 ? 0 : 2, mode == 2 ? 4 : 1);
			Place(MoveFilesButton, mode == 2 ? 1 : 0, mode == 2 ? 0 : 3, mode == 2 ? 4 : 1);
		}

		private void ApplyColumns(double width)
		{
			var narrow = width < NarrowPageWidth;
			FilterColumn.Width = new GridLength(focusMode ? 0 : narrow ? 200 : 248);
			BodyGrid.ColumnSpacing = focusMode ? 0 : 16;
			// Full screen gives the room to the picture: the queue keeps its width, it doesn't grow.
			QueueColumn.Width = new GridLength(narrow ? 104 : 300);
			// The thumbnail strip has room for the icon only; the tooltip says the rest.
			ReviewSelectAllLabel.Visibility = narrow ? Visibility.Collapsed : Visibility.Visible;
			PreviewColumn.Width = new GridLength(1, GridUnitType.Star);
			ReviewAnswersColumn.Width = new GridLength(width < 1400 ? 220 : 300);
			// The viewer's names column gives the picture more room on smaller windows.
			ViewerAnswersColumn.Width = new GridLength(width < 1400 ? 220 : 300);
			GroupAnswersColumn.Width = new GridLength(width < 1400 ? 220 : 300);
			GroupListColumn.Width = new GridLength(narrow ? 96 : 300);
			// A thumbnail strip has no room for the explanation; it would push the pictures off the bottom.
			GroupsIntroText.Visibility = narrow ? Visibility.Collapsed : Visibility.Visible;
			NoFaceListColumn.Width = new GridLength(narrow ? 96 : 300);
			NoFacesIntroText.Visibility = narrow ? Visibility.Collapsed : Visibility.Visible;
			// The two lists' tabs do not fit above a thumbnail strip: they go across the page, the buttons beside them.
			Grid.SetColumnSpan(NoFaceHeader, narrow ? 2 : 1);
			Grid.SetRow(NoFaceListButtons, narrow ? 0 : 2);
			Grid.SetColumn(NoFaceListButtons, narrow ? 1 : 0);
			Grid.SetColumnSpan(NoFaceListButtons, narrow ? 1 : 2);
			Grid.SetRow(NoFaceBody, narrow ? 1 : 0);
			Grid.SetRowSpan(NoFaceBody, narrow ? 1 : 2);
			NoFaceAnswersColumn.Width = new GridLength(width < 1400 ? 220 : 300);
			LayoutPersonBar();
			// The header's buttons go under the title when they would squeeze it (an inbox has three).
			var under = HeaderActions.ActualWidth + 340 > width;
			Grid.SetRow(HeaderActions, under ? 1 : 0);
			Grid.SetColumn(HeaderActions, under ? 0 : 1);
			Grid.SetColumnSpan(HeaderActions, under ? 2 : 1);
			HeaderActions.HorizontalAlignment = under ? HorizontalAlignment.Left : HorizontalAlignment.Stretch;
			HeaderActions.Margin = new Thickness(0, under ? 12 : 0, 0, 0);
			// The inbox question's answers go under it when they would squeeze the question.
			Grid.SetRow(RoleAnswers, narrow ? 1 : 0);
			Grid.SetColumn(RoleAnswers, narrow ? 0 : 1);
		}
	}
}
