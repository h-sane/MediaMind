// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.Media.Playback;
using Windows.System;

namespace Files.App.Views.People
{
	// No faces found: look at each file, then keep it where it is, move it into a folder, or delete it.
	public sealed partial class TeachPage
	{
		private void NoFaceList_ContainerContentChanging(ListViewBase sender, ContainerContentChangingEventArgs args)
		{
			if (!args.InRecycleQueue && args.Item is TeachNoFaceItem item)
				item.EnsureThumbnail();
		}

		private void NoFaceSectionBar_SelectionChanged(SelectorBar sender, SelectorBarSelectionChangedEventArgs args)
		{
			var at = sender.Items.IndexOf(sender.SelectedItem);
			if (at >= 0 && at != ViewModel.NoFaceSection)
				ViewModel.NoFaceSection = at;
		}

		// Ctrl or Shift picks several; the file on screen is the first of them.
		private void NoFaceList_SelectionChanged(object sender, SelectionChangedEventArgs e)
			=> ViewModel.SelectedNoFaces = NoFaceList.SelectedItems.OfType<TeachNoFaceItem>().ToList();

		private void NoFaceSelectAll_Click(object sender, RoutedEventArgs e)
			=> NoFaceList.SelectAll();

		private async void NoFaceScan_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.ScanNoFacesAsync(all: false);

		private async void NoFaceScanAll_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.ScanNoFacesAsync(all: true);

		private void NoFaceFullScreen_Click(object sender, RoutedEventArgs e)
			=> SetFocusMode(!focusMode);

		private async void NoFaceOpen_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.CurrentNoFace is not { } item)
				return;
			StopNoFaceVideo();
			try
			{
				await Launcher.LaunchFileAsync(await Utils.MediaMind.MediaMindPaths.FileAsync(item.File.AbsPath));
			}
			// The drive may be offline; the page already shows what it can.
			catch (Exception)
			{
			}
		}

		// Keep it where it is: nothing changes on disk, it leaves the list and the next one shows.
		private async void NoFaceKeep_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.KeepNoFaceAsync();

		private async void NoFaceAdd_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.AddNoFaceToPersonAsync(false);

		private async void NoFaceAddAll_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.AddNoFaceToPersonAsync(true);

		private async void NoFaceMove_Click(object sender, RoutedEventArgs e)
		{
			var items = ViewModel.SelectedNoFaces.ToList();
			if (items.Count == 0)
				return;
			if (!Utils.MediaMind.FolderPicker.Pick(out var folder, ViewModel.WorkingFolder))
				return;
			// A playing file can't be moved.
			StopNoFaceVideo();
			await ViewModel.MoveNoFacesAsync(items, folder);
		}

		// One click into a person's folder: it moves there and is added to them.
		private async void NoFacePersonFolder_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.DataContext is not GroupFolderOption folder)
				return;
			var items = ViewModel.SelectedNoFaces.ToList();
			StopNoFaceVideo();
			await ViewModel.MoveNoFacesAsync(items, folder.Path, folder.Name);
		}

		private async void NoFaceDelete_Click(object sender, RoutedEventArgs e)
			=> await DeleteNoFaceAsync();

		// The same confirmation and delete as Needs your check: the Recycle Bin where the drive has one.
		private async Task DeleteNoFaceAsync()
		{
			var items = ViewModel.SelectedNoFaces.ToList();
			if (items.Count == 0)
				return;
			var paths = items.Select(i => i.File.AbsPath).ToArray();
			if (await AskDeleteAsync(paths) is not { } delete)
				return;
			StopNoFaceVideo();
			await ViewModel.DeleteNoFacesAsync(items, delete);
		}

		// A video plays by itself (looping, with the video bar), streamed from the file.
		private void PlayNoFaceVideo()
		{
			var vm = ViewModel;
			if (vm.CurrentNoFace is not { IsVideo: true } item)
			{
				StopNoFaceVideo();
				return;
			}
			if (NoFaceMedia.PlayingPath == item.File.AbsPath)
				return;
			StopNoFaceVideo();
			try
			{
				var player = new MediaPlayer { AutoPlay = true, IsLoopingEnabled = true };
				vm.ReportNoFaceVideo(true);
				player.PlaybackSession.PlaybackStateChanged += (session, _) =>
				{
					var loading = session.PlaybackState is MediaPlaybackState.Opening or MediaPlaybackState.Buffering;
					DispatcherQueue.TryEnqueue(() => { if (NoFaceMedia.Player == player) vm.ReportNoFaceVideo(loading); });
				};
				player.MediaFailed += (_, _) => DispatcherQueue.TryEnqueue(() =>
				{
					// A replaced player reports a failure as it is disposed; only the live one counts.
					if (NoFaceMedia.Player != player)
						return;
					StopNoFaceVideo();
					vm.ReportNoFaceVideoFailed();
				});
				player.Source = Windows.Media.Core.MediaSource.CreateFromUri(Utils.MediaMind.MediaMindPaths.FileUri(item.File.AbsPath));
				NoFaceMedia.SetPlayer(player, item.File.AbsPath);
			}
			catch (Exception)
			{
				StopNoFaceVideo();
				vm.ReportNoFaceVideoFailed();
			}
		}

		private void StopNoFaceVideo()
		{
			var old = NoFaceMedia.Player;
			if (old is null)
				return;
			NoFaceMedia.SetPlayer(null);
			old.Pause();
			(old.Source as IDisposable)?.Dispose();
			old.Dispose();
		}

		private TeachNoFaceItem? zoomedNoFace;

		// Also runs on every refresh of the page, so only another item resets the view.
		private void OnCurrentNoFaceChanged()
		{
			var moved = zoomedNoFace != ViewModel.CurrentNoFace;
			zoomedNoFace = ViewModel.CurrentNoFace;
			if (moved)
				NoFaceMedia.ResetZoom(true);
			if (ViewModel.IsShowingNoFaces)
				PlayNoFaceVideo();
			else
				StopNoFaceVideo();
			if (moved && ViewModel.CurrentNoFace is { } item)
				Utils.MediaMind.ListSync.AfterSettled(NoFaceList, () => NoFaceList.ScrollIntoView(item));
		}

		// Up/Down walk the list, A = add to the folder's person, K = keep, F = full screen, Esc = leave it,
		// 0 = fit, Del = delete (asks first).
		private bool NoFaceKey(VirtualKey key, bool handledByList)
		{
			switch (key)
			{
				case VirtualKey.Up when !handledByList:
					ViewModel.SelectNextNoFace(-1);
					return true;
				case VirtualKey.Down when !handledByList:
					ViewModel.SelectNextNoFace(1);
					return true;
				case VirtualKey.F:
					SetFocusMode(!focusMode);
					return true;
				case VirtualKey.Escape when focusMode:
					SetFocusMode(false);
					return true;
				case VirtualKey.Number0 or VirtualKey.NumberPad0:
					NoFaceMedia.ResetZoom(false);
					return true;
				case VirtualKey.Delete:
					_ = DeleteNoFaceAsync();
					return true;
				case VirtualKey.K:
					_ = ViewModel.KeepNoFaceAsync();
					return true;
				case VirtualKey.A:
					_ = ViewModel.AddNoFaceToPersonAsync(false);
					return true;
			}
			return false;
		}
	}
}
