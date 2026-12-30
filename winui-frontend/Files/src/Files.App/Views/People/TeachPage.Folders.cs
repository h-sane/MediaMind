// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Windows.Media.Playback;
using Windows.System;

namespace Files.App.Views.People
{
	// People folders: choosing a person's folder, moving their files from this folder there, and
	// placing group pictures.
	public sealed partial class TeachPage
	{
		private void ChooseFolder_Click(object sender, RoutedEventArgs e)
		{
			if (Utils.MediaMind.FolderPicker.Pick(out var folder, ViewModel.WorkingFolder))
				_ = ViewModel.SetPrimaryFolderAsync(folder);
		}

		// Create folder: named after the person, placed in the folder on screen; both can be changed.
		private bool reopeningNewFolder;

		private void CreateFolderFlyout_Opening(object sender, object e)
		{
			if (reopeningNewFolder)
				reopeningNewFolder = false;
			else
				_ = ViewModel.PrepareNewFolderAsync();
		}

		private void CreateFolderFlyout_Opened(object sender, object e)
		{
			NewFolderNameBox.Focus(FocusState.Programmatic);
			NewFolderNameBox.SelectAll();
		}

		// The folder picker is a window of its own and closes the flyout: it opens again on the new place.
		private void NewFolderPlace_Click(object sender, RoutedEventArgs e)
		{
			if (Utils.MediaMind.FolderPicker.Pick(out var parent, ViewModel.NewFolderParent, nearFirst: true))
				ViewModel.UseNewFolderPlace(parent);
			reopeningNewFolder = true;
			CreateFolderFlyout.ShowAt(CreateFolderButton);
		}

		private async void CreateFolder_Click(object sender, RoutedEventArgs e)
		{
			CreateFolderFlyout.Hide();
			await ViewModel.CreatePrimaryFolderAsync();
		}

		private async void NewFolderNameBox_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (e.Key != VirtualKey.Enter || !ViewModel.CanCreateFolder)
				return;
			e.Handled = true;
			CreateFolderFlyout.Hide();
			await ViewModel.CreatePrimaryFolderAsync();
		}

		// Moves only this person's ready files from the folder on screen, never from other folders.
		private async void MoveFiles_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.SelectedPersonName is { } name)
				await MoveInboxAsync(name);
		}

		private void GroupList_ContainerContentChanging(ListViewBase sender, ContainerContentChangingEventArgs args)
		{
			if (!args.InRecycleQueue && args.Item is TeachGroupItem item)
				item.EnsureThumbnail();
		}

		private async void GroupFolder_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.CurrentGroup is { } item && (sender as FrameworkElement)?.Tag is string person)
				await PlaceGroupAsync(item, "person", person, null, null);
		}

		private async void GroupStay_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.CurrentGroup is { } item)
				await PlaceGroupAsync(item, "stay", null, null, null);
		}

		// The folder list opens on the search box, so typing filters it (or names a new folder).
		private void GroupFolderFlyout_Opened(object sender, object e)
			=> GroupFolderBox.Focus(FocusState.Programmatic);

		private async void GroupExistingFolder_ItemClick(object sender, ItemClickEventArgs e)
		{
			if (ViewModel.CurrentGroup is { } item && e.ClickedItem is GroupExistingFolder folder)
				await PlaceGroupAsync(item, "existing", null, null, folder.Path);
		}

		private async void GroupCreate_Click(object sender, RoutedEventArgs e)
		{
			GroupFolderFlyout.Hide();
			StopGroupVideo();
			await ViewModel.SubmitGroupFolderAsync();
		}

		private async void GroupFolderBox_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (e.Key != VirtualKey.Enter)
				return;
			e.Handled = true;
			GroupFolderFlyout.Hide();
			StopGroupVideo();
			await ViewModel.SubmitGroupFolderAsync();
		}

		// A playing file can't be moved: the player lets go of it first.
		private Task PlaceGroupAsync(TeachGroupItem item, string choice, string? person, string? folderName, string? folderPath)
		{
			GroupFolderFlyout.Hide();
			StopGroupVideo();
			return ViewModel.PlaceGroupAsync(item, choice, person, folderName, ViewModel.GroupRemember, folderPath);
		}

		private async void GroupOpen_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.CurrentGroup is not { } item)
				return;
			StopGroupVideo();
			try
			{
				await Launcher.LaunchFileAsync(await Utils.MediaMind.MediaMindPaths.FileAsync(item.Question.AbsPath));
			}
			// The drive may be offline; the page already shows what it can.
			catch (Exception)
			{
			}
		}

		private async void GroupDelete_Click(object sender, RoutedEventArgs e)
			=> await DeleteGroupAsync();

		// The same confirmation and delete as Needs your check: the Recycle Bin where the drive has one.
		private async Task DeleteGroupAsync()
		{
			if (ViewModel.CurrentGroup is not { } item)
				return;
			string[] paths = [item.Question.AbsPath];
			if (await AskDeleteAsync(paths) is not { } delete)
				return;
			StopGroupVideo();
			await ViewModel.DeleteGroupAsync(item, delete);
		}

		private void GroupFullScreen_Click(object sender, RoutedEventArgs e)
			=> SetFocusMode(!focusMode);

		// A group video plays by itself (looping, with the video bar), streamed from the file.
		private void PlayGroupVideo()
		{
			var vm = ViewModel;
			if (vm.CurrentGroup is not { IsVideo: true } item)
			{
				StopGroupVideo();
				return;
			}
			if (GroupMedia.PlayingPath == item.Question.AbsPath)
				return;
			StopGroupVideo();
			try
			{
				var player = new MediaPlayer { AutoPlay = true, IsLoopingEnabled = true };
				vm.ReportGroupVideo(true);
				player.PlaybackSession.PlaybackStateChanged += (session, _) =>
				{
					var loading = session.PlaybackState is MediaPlaybackState.Opening or MediaPlaybackState.Buffering;
					DispatcherQueue.TryEnqueue(() => { if (GroupMedia.Player == player) vm.ReportGroupVideo(loading); });
				};
				player.MediaFailed += (_, _) => DispatcherQueue.TryEnqueue(() =>
				{
					// A replaced player reports a failure as it is disposed; only the live one counts.
					if (GroupMedia.Player != player)
						return;
					StopGroupVideo();
					vm.ReportGroupVideoFailed();
				});
				player.Source = Windows.Media.Core.MediaSource.CreateFromUri(Utils.MediaMind.MediaMindPaths.FileUri(item.Question.AbsPath));
				GroupMedia.SetPlayer(player, item.Question.AbsPath);
			}
			catch (Exception)
			{
				StopGroupVideo();
				vm.ReportGroupVideoFailed();
			}
		}

		private void StopGroupVideo()
		{
			var old = GroupMedia.Player;
			if (old is null)
				return;
			GroupMedia.SetPlayer(null);
			old.Pause();
			(old.Source as IDisposable)?.Dispose();
			old.Dispose();
		}

		// The picture on screen changed (a click in the list, an answer, a reload).
		private TeachGroupItem? zoomedGroup;

		// Also runs on every refresh of the page, so only another item resets the view.
		private void OnCurrentGroupChanged()
		{
			var moved = zoomedGroup != ViewModel.CurrentGroup;
			zoomedGroup = ViewModel.CurrentGroup;
			if (moved)
				GroupMedia.ResetZoom(true);
			if (ViewModel.IsPlacingGroups)
				PlayGroupVideo();
			else
				StopGroupVideo();
			if (moved && ViewModel.CurrentGroup is { } item)
				Utils.MediaMind.ListSync.AfterSettled(GroupList, () => GroupList.ScrollIntoView(item));
		}

		// Up/Down walk the list, F = full screen, Esc = leave it, 0 = fit the picture again, Del = delete (asks first).
		private bool GroupKey(VirtualKey key, bool handledByList)
		{
			switch (key)
			{
				case VirtualKey.Up when !handledByList:
					ViewModel.SelectNextGroup(-1);
					return true;
				case VirtualKey.Down when !handledByList:
					ViewModel.SelectNextGroup(1);
					return true;
				case VirtualKey.F:
					SetFocusMode(!focusMode);
					return true;
				case VirtualKey.Escape when focusMode:
					SetFocusMode(false);
					return true;
				case VirtualKey.Number0 or VirtualKey.NumberPad0:
					GroupMedia.ResetZoom(false);
					return true;
				case VirtualKey.Delete:
					_ = DeleteGroupAsync();
					return true;
			}
			return false;
		}
	}
}
