// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using System.ComponentModel;
using Windows.Media.Playback;
using Windows.System;

namespace Files.App.Views.People
{
	// One picture or video at full height, the answers beside it. Left and Right walk, Y and N answer
	// a face, F fills the screen, Esc goes back.
	public sealed partial class PersonPage
	{
		private bool maximized;

		private void Page_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (e.OriginalSource is TextBox)
				return;
			if (ViewModel.Viewer.IsOpen)
				e.Handled = ViewerKey(e.Key);
			else if (e.Key == VirtualKey.Enter && ViewModel.Tab == PersonPageViewModel.FilesTab && PickedFiles.FirstOrDefault() is PersonFileViewModel file)
			{
				e.Handled = true;
				ViewModel.View(file);
			}
		}

		private bool ViewerKey(VirtualKey key)
		{
			switch (key)
			{
				case VirtualKey.Escape:
					CloseViewer();
					return true;
				case VirtualKey.Left:
					ViewModel.Viewer.Previous();
					return true;
				case VirtualKey.Right:
					ViewModel.Viewer.Next();
					return true;
				case VirtualKey.F:
					SetFullScreen(!maximized);
					return true;
				case VirtualKey.Y when ViewModel.Viewer.Current?.Face is not null:
					ViewerFirst_Click(this, new RoutedEventArgs());
					return true;
				case VirtualKey.N when ViewModel.Viewer.Current?.Face is not null:
					ViewerNo_Click(this, new RoutedEventArgs());
					return true;
				case VirtualKey.Number0 or VirtualKey.NumberPad0:
					ViewerMedia.ResetZoom(false);
					return true;
				default:
					return false;
			}
		}

		private void CloseViewer()
		{
			SetFullScreen(false);
			ViewModel.Viewer.Close();
		}

		// The viewer covers the page already; this gives it the whole screen.
		private void SetFullScreen(bool on)
		{
			if (on == maximized || MainWindow.Instance.AppWindow.Presenter is not OverlappedPresenter presenter)
				return;
			if (on && presenter.State is OverlappedPresenterState.Maximized)
				return;
			maximized = on;
			if (on)
				presenter.Maximize();
			else if (presenter.State is OverlappedPresenterState.Maximized)
				presenter.Restore();
		}

		private void Viewer_PropertyChanged(object? sender, PropertyChangedEventArgs e)
		{
			if (e.PropertyName != nameof(PersonViewerViewModel.Current))
				return;
			ViewerMedia.ResetZoom(true);
			PlayVideo();
			if (ViewModel.Viewer.IsOpen)
				DispatcherQueue.TryEnqueue(() => ViewerBackButton.Focus(FocusState.Programmatic));
		}

		// Streamed from the file, looping; one Windows cannot decode shows a frame instead.
		private void PlayVideo()
		{
			StopVideo();
			var viewer = ViewModel.Viewer;
			if (!viewer.IsPlaying || viewer.Current?.Path is not string path)
				return;
			try
			{
				var player = new MediaPlayer { AutoPlay = true, IsLoopingEnabled = true };
				player.MediaFailed += (_, _) => DispatcherQueue.TryEnqueue(() =>
				{
					// A replaced player reports a failure as it is disposed; only the live one counts.
					if (ViewerMedia.Player != player)
						return;
					StopVideo();
					viewer.PlayFailed();
				});
				player.Source = Windows.Media.Core.MediaSource.CreateFromUri(MediaMindPaths.FileUri(path));
				ViewerMedia.SetPlayer(player);
			}
			catch (Exception)
			{
				StopVideo();
				viewer.PlayFailed();
			}
		}

		private void StopVideo()
		{
			if (ViewerMedia.Player is not MediaPlayer old)
				return;
			ViewerMedia.SetPlayer(null);
			old.Pause();
			(old.Source as IDisposable)?.Dispose();
			old.Dispose();
		}

		private void ViewerBack_Click(object sender, RoutedEventArgs e)
			=> CloseViewer();

		private void ViewerPrevious_Click(object sender, RoutedEventArgs e)
			=> ViewModel.Viewer.Previous();

		private void ViewerNext_Click(object sender, RoutedEventArgs e)
			=> ViewModel.Viewer.Next();

		private void ViewerPlay_Click(object sender, RoutedEventArgs e)
			=> ViewModel.Viewer.Play();

		private async void ViewerFirst_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Viewer.Current?.Face is PersonFaceViewModel face)
				await ViewerSaysAsync(face, face.FirstAnswer);
		}

		private async void ViewerNo_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Viewer.Current?.Face is PersonFaceViewModel face)
				await ViewerSaysAsync(face, "no");
		}

		private async void ViewerSomeone_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Viewer.Current?.Face is PersonFaceViewModel face && await AskNameAsync(Loc("MediaMind_PP_WhoTitle"), null, Loc("Save")) is string name)
				await ViewerSaysAsync(face, "someone", name);
		}

		// The next face is up at once; a failed answer is said on the page and the face keeps its place there.
		private async Task ViewerSaysAsync(PersonFaceViewModel face, string say, string? name = null)
		{
			ViewModel.Viewer.TakeOut();
			await ViewModel.AnswerAsync([face], say, name);
		}

		private void ViewerFace_Clicked(object? sender, FileFaceViewModel face)
		{
			ViewModel.Viewer.FileFaces.Select(face);
			if (ViewerMedia.Player is MediaPlayer player && face.Face.At is double at)
				FileFacesStrip.Seek(player, at);
		}

		private async void ViewerOpen_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Viewer.Current?.Path is not string path)
				return;
			ViewerMedia.Player?.Pause();
			await OpenFileAsync(path);
		}

		private async void ViewerFolder_Click(object sender, RoutedEventArgs e)
		{
			if (System.IO.Path.GetDirectoryName(ViewModel.Viewer.Current?.Path) is string folder)
				await OpenFolderAsync(folder);
		}
	}
}
