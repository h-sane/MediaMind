// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Windows.Media.Playback;
using Windows.System;

namespace Files.App.Views.People
{
	// The full-size viewer over the face grid: open, walk, name, and its video.
	public sealed partial class TeachPage
	{
		private void OpenViewer(TeachFaceTileViewModel tile)
		{
			// The grid's selection would otherwise keep the selection bar (Name as, for the grid) up.
			FaceGrid.SelectedItems.Clear();
			ViewModel.OpenViewer(tile);
			DispatcherQueue.TryEnqueue(() => ViewerBackButton.Focus(FocusState.Programmatic));
		}

		private void FaceGrid_DoubleTapped(object sender, DoubleTappedRoutedEventArgs e)
		{
			if ((e.OriginalSource as FrameworkElement)?.DataContext is TeachFaceTileViewModel tile)
				OpenViewer(tile);
		}

		private void ViewButton_Click(object sender, RoutedEventArgs e)
		{
			if (FaceGrid.SelectedItems.OfType<TeachFaceTileViewModel>().FirstOrDefault() is { } tile)
				OpenViewer(tile);
		}

		private void ViewerBack_Click(object sender, RoutedEventArgs e)
			=> ViewModel.Viewer.Close();

		private void ViewerPrevious_Click(object sender, RoutedEventArgs e)
			=> ViewModel.Viewer.Previous();

		private void ViewerNext_Click(object sender, RoutedEventArgs e)
			=> ViewModel.Viewer.Next();

		private async void ViewerClosest_Picked(object? sender, TeachPickPerson person)
			=> await ViewModel.Viewer.NameAsync(person.Name);

		private async void ViewerElse_NewName(object? sender, string name)
			=> await ViewModel.Viewer.NameAsync(name);

		private async void ViewerYesSuggested_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.Viewer.YesSuggestedAsync();

		private async void ViewerNotThem_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Viewer.FaceName is not null)
				await ViewModel.NotThemAsync(ViewModel.Viewer.FaceIds, ViewModel.Viewer.NotThemText);
		}

		// A face nobody cares about leaves the people data; the file is untouched.
		private async void ViewerIgnore_Click(object sender, RoutedEventArgs e)
		{
			var faces = ViewModel.Viewer.FileFaces;
			var ids = ViewModel.Viewer.FaceIds;
			if (faces.Faces.FirstOrDefault(f => f.Face.FaceIds.Any(ids.Contains)) is { } face)
				await faces.RemoveAsync(face);
		}

		private async void ViewerDelete_Click(object sender, RoutedEventArgs e)
			=> await DeleteViewedAsync();

		private async Task DeleteViewedAsync()
		{
			if (ViewModel.Viewer.Current is not { } tile)
				return;
			string[] paths = [tile.Face.AbsPath];
			if (await AskDeleteAsync(paths) is not { } delete)
				return;
			// A file that is playing cannot be deleted.
			StopViewerVideo();
			await ViewModel.DeleteFilesAsync(paths, delete);
		}

		private async void ViewerOpen_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Viewer.Current is not { } tile)
				return;
			StopViewerVideo();
			try
			{
				await Launcher.LaunchFileAsync(await Utils.MediaMind.MediaMindPaths.FileAsync(tile.Face.AbsPath));
			}
			// The drive may be offline; the viewer already shows what it can.
			catch (Exception)
			{
			}
		}

		private void ViewerFullScreen_Click(object sender, RoutedEventArgs e)
			=> SetFocusMode(!focusMode);

		// Left/Right walk, 1-9 name as the person with that number, Y = yes to the suggested name, F = full screen,
		// Esc leaves full screen first, then goes back to the faces.
		private bool ViewerKey(VirtualKey key)
		{
			var viewer = ViewModel.Viewer;
			switch (key)
			{
				case VirtualKey.F:
					SetFocusMode(!focusMode);
					return true;
				case VirtualKey.Escape when focusMode:
					SetFocusMode(false);
					return true;
				case VirtualKey.Escape:
					viewer.Close();
					return true;
				case VirtualKey.Left:
					viewer.Previous();
					return true;
				case VirtualKey.Right:
					viewer.Next();
					return true;
				case VirtualKey.Delete:
					_ = DeleteViewedAsync();
					return true;
				case VirtualKey.I:
					ViewerIgnore_Click(this, new RoutedEventArgs());
					return true;
				case VirtualKey.Y when viewer.Suggested is not null:
					_ = viewer.YesSuggestedAsync();
					return true;
				case VirtualKey.Number0 or VirtualKey.NumberPad0:
					ViewerMedia.ResetZoom(false);
					return true;
			}
			var digit = key is >= VirtualKey.Number1 and <= VirtualKey.Number9 ? key - VirtualKey.Number1
				: key is >= VirtualKey.NumberPad1 and <= VirtualKey.NumberPad9 ? key - VirtualKey.NumberPad1
				: -1;
			if (digit < 0 || digit >= viewer.Finder.Items.Count)
				return false;
			_ = viewer.NameAsync(viewer.Finder.Items[digit].Name);
			return true;
		}

		private void Viewer_PropertyChanged(object? sender, System.ComponentModel.PropertyChangedEventArgs e)
		{
			// The page header steps aside while the viewer is open, so the picture gets the height.
			if (e.PropertyName == nameof(TeachViewerViewModel.IsOpen))
			{
				HeaderGrid.Visibility = ViewModel.Viewer.IsOpen || focusMode ? Visibility.Collapsed : Visibility.Visible;
				// The picture gets the whole height: the folder, person and section rows step aside.
				ScopeRows.Visibility = ViewModel.Viewer.IsOpen ? Visibility.Collapsed : Visibility.Visible;
				if (!ViewModel.Viewer.IsOpen)
					SetFocusMode(false);
			}
			if (e.PropertyName == nameof(TeachViewerViewModel.Current))
			{
				ViewerMedia.ResetZoom(true);
				PlayViewerVideo();
			}
		}

		// A video plays by itself, looping, streamed from the file; if Windows can't decode it the
		// viewer shows the frame the face was found in.
		private void PlayViewerVideo()
		{
			var viewer = ViewModel.Viewer;
			if (viewer.Current is not { } tile || !viewer.IsVideo)
			{
				StopViewerVideo();
				return;
			}
			if (ViewerMedia.PlayingPath == tile.Face.AbsPath)
				return;
			StopViewerVideo();
			try
			{
				var player = new MediaPlayer { AutoPlay = true, IsLoopingEnabled = true };
				viewer.ReportVideo(true);
				player.PlaybackSession.PlaybackStateChanged += (session, _) =>
				{
					var loading = session.PlaybackState is MediaPlaybackState.Opening or MediaPlaybackState.Buffering;
					DispatcherQueue.TryEnqueue(() => { if (ViewerMedia.Player == player) viewer.ReportVideo(loading); });
				};
				player.MediaFailed += (_, _) => DispatcherQueue.TryEnqueue(() =>
				{
					// A replaced player reports a failure as it is disposed; only the live one counts.
					if (ViewerMedia.Player != player)
						return;
					StopViewerVideo();
					viewer.ReportVideoFailed();
				});
				player.Source = Windows.Media.Core.MediaSource.CreateFromUri(Utils.MediaMind.MediaMindPaths.FileUri(tile.Face.AbsPath));
				ViewerMedia.SetPlayer(player, tile.Face.AbsPath);
			}
			catch (Exception)
			{
				StopViewerVideo();
				viewer.ReportVideoFailed();
			}
		}

		private void StopViewerVideo()
		{
			var old = ViewerMedia.Player;
			if (old is null)
				return;
			ViewerMedia.SetPlayer(null);
			old.Pause();
			(old.Source as IDisposable)?.Dispose();
			old.Dispose();
		}
	}
}
