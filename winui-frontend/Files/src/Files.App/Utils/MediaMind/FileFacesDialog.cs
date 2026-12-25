// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.ViewModels.People;
using Files.App.Views.People;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;

namespace Files.App.Utils.MediaMind
{
	// "People in this file" for any picture or video in a folder: who MediaMind says is in it, and
	// the way to put a wrong name right without going through Who's who.
	public static class FileFacesDialog
	{
		public static async Task ShowAsync(string path)
		{
			var root = MainWindow.Instance.Content.XamlRoot;
			// Beside a 240 wide column, and no bigger than the window leaves room for.
			var size = Math.Clamp(Math.Min(root.Size.Width - 360, root.Size.Height - 260), 200, 440);
			var faces = new FileFacesViewModel { Suggests = true };
			var picture = new Image { Width = size, Height = size, Stretch = Stretch.Uniform };
			var note = new TextBlock
			{
				TextWrapping = TextWrapping.Wrap,
				Visibility = Visibility.Collapsed,
			};
			var strip = new FileFacesStrip { Model = faces, CanName = true };
			var side = new ScrollViewer
			{
				Width = 240,
				Height = size,
				Content = new StackPanel { Spacing = 8, Children = { note, strip } },
			};
			var dialog = new ContentDialog
			{
				XamlRoot = root,
				Title = SystemIO.Path.GetFileName(path),
				Content = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 16, Children = { picture, side } },
				CloseButtonText = "Close".GetLocalizedResource(),
			};
			dialog.Resources["ContentDialogMaxWidth"] = 760d;

			// The picked face, outlined in the picture (or the video frame) it was found in.
			async Task OutlineAsync(FileFaceViewModel? face)
			{
				if (face is null)
					return;
				faces.Select(face);
				try
				{
					var api = Ioc.Default.GetRequiredService<IMediaMindEngineService>().Api;
					if (api is null)
						return;
					var bitmap = await (await api.Teach.FrameAsync(face.LibraryId, face.Face.FaceId)).ToBitmapAsync();
					if (faces.Selected is null || faces.Selected == face)
						picture.Source = bitmap;
				}
				catch (Exception ex)
				{
					App.Logger.LogWarning(ex, "MediaMind: could not outline a face");
				}
			}

			strip.FaceClicked += async (_, face) => await OutlineAsync(face);

			var showing = dialog.ShowOrSkipAsync();
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (await engine.EnsureStartedAsync(CancellationToken.None))
				await faces.LoadByPathAsync(MediaMindPaths.Canonical(path));
			if (faces.Faces.Count == 0)
			{
				note.Text = Strings.MediaMind_FileFacesNone.GetLocalizedResource();
				note.Visibility = Visibility.Visible;
			}
			else
				await OutlineAsync(faces.Faces[0]);
			await showing;
		}
	}
}
