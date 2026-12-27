// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Microsoft.UI.Xaml.Input;
using System.ComponentModel;
using Windows.Media.Playback;
using Windows.System;

namespace Files.App.Views.People
{
	// One picture or video at full height, the answers beside it. Left and Right walk, Y and N answer
	// "Is this X?", 1-5 name the picked face as one of the top matches, F fills the screen, Esc goes back.
	public sealed partial class PersonPage
	{
		// Full screen: the viewer and the message line, lifted out of the page over the whole window.
		private Popup? screen;
		private bool screenWasMaximized;
		private AppWindowPresenterKind screenWasKind;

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
					if (screen is null)
						CloseViewer();
					else
						SetFullScreen(false);
					return true;
				case VirtualKey.Left:
					ViewModel.Viewer.Previous();
					return true;
				case VirtualKey.Right:
					ViewModel.Viewer.Next();
					return true;
				case VirtualKey.F:
					SetFullScreen(screen is null);
					return true;
				case >= VirtualKey.Number1 and <= VirtualKey.Number5:
					_ = ViewModel.Viewer.FileFaces.PickClosestAsync(key - VirtualKey.Number1);
					return true;
				case >= VirtualKey.NumberPad1 and <= VirtualKey.NumberPad5:
					_ = ViewModel.Viewer.FileFaces.PickClosestAsync(key - VirtualKey.NumberPad1);
					return true;
				case VirtualKey.Y when ViewModel.Viewer.Current?.Face is not null:
					ViewerFirst_Click(this, new RoutedEventArgs());
					return true;
				case VirtualKey.N when ViewModel.Viewer.Current?.Face is not null:
					ViewerNo_Click(this, new RoutedEventArgs());
					return true;
				case VirtualKey.Y or VirtualKey.N when ViewModel.Viewer.FileFaces is { AnswerKeys: true, Question.Count: > 0 } faces:
					_ = faces.AnswerAsync(key == VirtualKey.Y);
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

		// The picture gets the whole screen, past the app's own tabs, bars and sidebar; the answers
		// keep their column on the right. A page cannot grow past its frame, so the viewer leaves it.
		private void SetFullScreen(bool on)
		{
			if (on == (screen is not null))
				return;
			var window = MainWindow.Instance.AppWindow;
			if (on)
			{
				var home = (Panel)ViewerPanel.Parent;
				var at = home.Children.IndexOf(ViewerPanel);
				var host = new Grid { RequestedTheme = ActualTheme, Tag = (home, at) };
				foreach (FrameworkElement part in new FrameworkElement[] { ViewerPanel, MessageBar })
				{
					home.Children.Remove(part);
					host.Children.Add(part);
				}
				// Outside the page its key handler is not reached by itself.
				ViewerPanel.KeyDown += Page_KeyDown;
				screenWasKind = window.Presenter.Kind;
				screenWasMaximized = window.Presenter is OverlappedPresenter { State: OverlappedPresenterState.Maximized };
				screen = new Popup { XamlRoot = XamlRoot, Child = host };
				window.SetPresenter(AppWindowPresenterKind.FullScreen);
				XamlRoot.Changed += Screen_Changed;
				FitScreen();
				screen.IsOpen = true;
			}
			else
			{
				var host = (Grid)screen!.Child;
				var (home, at) = ((Panel, int))host.Tag;
				XamlRoot.Changed -= Screen_Changed;
				screen.IsOpen = false;
				screen = null;
				ViewerPanel.KeyDown -= Page_KeyDown;
				host.Children.Clear();
				home.Children.Insert(at, ViewerPanel);
				home.Children.Insert(at + 1, MessageBar);
				window.SetPresenter(screenWasKind);
				if (screenWasMaximized && window.Presenter is OverlappedPresenter { State: not OverlappedPresenterState.Maximized } presenter)
					presenter.Maximize();
			}
			ViewerFullScreenIcon.Glyph = ((char)(on ? 0xE73F : 0xE740)).ToString();
			var label = (on ? Strings.MediaMind_ReviewExitFullScreen : Strings.MediaMind_ReviewFullScreen).GetLocalizedResource();
			AutomationProperties.SetName(ViewerFullScreenButton, label);
			ToolTipService.SetToolTip(ViewerFullScreenButton, label);
			if (ViewModel.Viewer.IsOpen)
				DispatcherQueue.TryEnqueue(() => ViewerFullScreenButton.Focus(FocusState.Programmatic));
		}

		private void Screen_Changed(XamlRoot sender, XamlRootChangedEventArgs args)
			=> FitScreen();

		private void FitScreen()
		{
			if (screen?.Child is FrameworkElement host)
				(host.Width, host.Height) = (XamlRoot.Size.Width, XamlRoot.Size.Height);
		}

		private void Viewer_PropertyChanged(object? sender, PropertyChangedEventArgs e)
		{
			if (e.PropertyName != nameof(PersonViewerViewModel.Current))
				return;
			ViewerMedia.ResetZoom(true);
			PlayVideo();
			ShowAskAgain();
			if (!ViewModel.Viewer.IsOpen)
				SetFullScreen(false);
			else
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
				player.MediaFailed += (_, args) => DispatcherQueue.TryEnqueue(() =>
				{
					App.Logger.LogWarning("MediaMind: a video would not play: {Error} {Detail}", args.Error, args.ErrorMessage);
					// A replaced player reports a failure as it is disposed; only the live one counts.
					if (ViewerMedia.Player != player)
						return;
					StopVideo();
					viewer.PlayFailed();
				});
				player.Source = Windows.Media.Core.MediaSource.CreateFromUri(MediaMindPaths.FileUri(path));
				ViewerMedia.SetPlayer(player);
				// A face being judged: from the moment it was seen.
				if (viewer.Current?.Face?.Face.At is double at)
					FileFacesStrip.Seek(player, at);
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

		private void ViewerFullScreen_Click(object sender, RoutedEventArgs e)
			=> SetFullScreen(screen is null);

		private void ShowAskAgain()
			=> ViewerAskAgainLink.Visibility = ViewerDelete.Unasked ? Visibility.Visible : Visibility.Collapsed;

		private void ViewerAskAgain_Click(object sender, RoutedEventArgs e)
		{
			ViewerDelete.AskAgain();
			ShowAskAgain();
		}

		private async void ViewerDelete_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Viewer.Current?.Path is not string path || appInstance is null)
				return;
			var deleted = await ViewerDelete.DeleteAsync(appInstance, XamlRoot, path, StopVideo);
			ShowAskAgain();
			switch (deleted)
			{
				case true:
					ViewModel.Viewer.TakeOutFile(path);
					ViewModel.TakeOut([path]);
					await ViewModel.LoadAsync();
					break;
				case false:
					PlayVideo();
					break;
			}
		}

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

		private async void ViewerExampleStop_Click(object sender, RoutedEventArgs e)
			=> await ViewerExampleAsync("leave_out");

		private async void ViewerExampleNot_Click(object sender, RoutedEventArgs e)
			=> await ViewerExampleAsync("no");

		// The example the face is compared with, dealt with from beside it. The face on screen stays
		// to be answered, now against the closest of the examples that are left.
		private async Task ViewerExampleAsync(string say)
		{
			if (ViewModel.Viewer.Current?.Near is PersonFaceViewModel example && await ViewModel.AnswerAsync([example], say))
			{
				await ViewModel.LoadAsync();
				ViewModel.RelinkViewer();
			}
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
