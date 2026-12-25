// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Utils.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// What the viewer of a person's page walks through: their files, or the faces of the Faces tab.
	public sealed record PersonViewerItem(string Name, string? Path, bool IsVideo, PersonFileViewModel? File, PersonFaceViewModel? Face, string? NearFace, string Where, string About);

	// One picture or video, full height, with everyone in it and where it lies beside it. A face shows
	// the frame it was found in with the face outlined; its video plays on request.
	public sealed partial class PersonViewerViewModel : ObservableObject
	{
		private IReadOnlyList<PersonViewerItem> items = [];
		private int index = -1;
		private int load;
		private bool playing;

		public FileFacesViewModel FileFaces { get; } = new();

		public PersonViewerItem? Current => index >= 0 && index < items.Count ? items[index] : null;

		public bool IsOpen => Current is not null;

		public Visibility Visibility => IsOpen ? Visibility.Visible : Visibility.Collapsed;

		public string Name => Current?.Name ?? string.Empty;

		public string Where => Current?.Where ?? string.Empty;

		public string About => Current?.About ?? string.Empty;

		public Visibility AboutVisibility => About.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string PositionText => Current is null ? string.Empty
			: Counts.Format("MediaMind_ViewerPosition".GetLocalizedResource(), index + 1, items.Count);

		public bool CanGoBack => index > 0;

		public bool CanGoForward => index < items.Count - 1;

		public Visibility FaceVisibility => Current?.Face is null ? Visibility.Collapsed : Visibility.Visible;

		public Visibility FileVisibility => Current?.Path is null ? Visibility.Collapsed : Visibility.Visible;

		public string FirstText => Current?.Face?.FirstText ?? string.Empty;

		public string NoText => Current?.Face?.NoText ?? string.Empty;

		// A video plays at once, except when a face in it is being judged.
		public bool IsPlaying => Current is { IsVideo: true, Path: not null } && playing;

		public Visibility PlayVisibility => Current is { IsVideo: true, Path: not null } && !playing ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ImageVisibility => IsPlaying ? Visibility.Collapsed : Visibility.Visible;

		public Visibility PlayerVisibility => IsPlaying ? Visibility.Visible : Visibility.Collapsed;

		private bool isLoading;
		public bool IsLoading
		{
			get => isLoading;
			private set => SetProperty(ref isLoading, value);
		}

		private string error = string.Empty;
		public string Error
		{
			get => error;
			private set
			{
				if (SetProperty(ref error, value))
					OnPropertyChanged(nameof(ErrorVisibility));
			}
		}

		public Visibility ErrorVisibility => Error.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private BitmapImage? image;
		public BitmapImage? Image
		{
			get => image;
			private set => SetProperty(ref image, value);
		}

		// The example the face on screen is closest to, to compare it with.
		private BitmapImage? nearImage;
		public BitmapImage? NearImage
		{
			get => nearImage;
			private set
			{
				if (SetProperty(ref nearImage, value))
					OnPropertyChanged(nameof(NearVisibility));
			}
		}

		public Visibility NearVisibility => NearImage is null ? Visibility.Collapsed : Visibility.Visible;

		public void Open(IReadOnlyList<PersonViewerItem> all, int at)
		{
			items = all;
			GoTo(at);
		}

		public void Close()
		{
			items = [];
			GoTo(-1);
		}

		public void Next()
		{
			if (CanGoForward)
				GoTo(index + 1);
		}

		public void Previous()
		{
			if (CanGoBack)
				GoTo(index - 1);
		}

		// The one on screen was answered: the next takes its place, and after the last it closes.
		public void TakeOut()
		{
			if (Current is not PersonViewerItem gone)
				return;
			items = items.Where(i => i != gone).ToList();
			GoTo(items.Count == 0 ? -1 : Math.Min(index, items.Count - 1));
		}

		public void Play()
		{
			playing = true;
			PlayingChanged();
			OnPropertyChanged(nameof(Current));
		}

		// Windows has no codec for it: a frame of it shows instead.
		public void PlayFailed()
		{
			playing = false;
			PlayingChanged();
			_ = ShowImageAsync();
		}

		private void PlayingChanged()
		{
			OnPropertyChanged(nameof(IsPlaying));
			OnPropertyChanged(nameof(PlayVisibility));
			OnPropertyChanged(nameof(ImageVisibility));
			OnPropertyChanged(nameof(PlayerVisibility));
		}

		private void GoTo(int at)
		{
			index = at;
			playing = Current?.Face is null;
			load++;
			Image = null;
			NearImage = null;
			Error = string.Empty;
			IsLoading = false;
			foreach (var name in new[] { nameof(IsOpen), nameof(Visibility), nameof(Name), nameof(Where), nameof(About), nameof(AboutVisibility),
				nameof(PositionText), nameof(CanGoBack), nameof(CanGoForward), nameof(FaceVisibility), nameof(FileVisibility), nameof(FirstText), nameof(NoText) })
				OnPropertyChanged(name);
			PlayingChanged();
			OnPropertyChanged(nameof(Current));

			FileFaces.Select(null);
			if (Current is not PersonViewerItem item)
			{
				FileFaces.Clear();
				return;
			}
			_ = item.Face is PersonFaceViewModel face ? FileFaces.LoadAsync(face.LibraryId, face.Face.FaceId) : FileFaces.LoadByPathAsync(item.Path!);
			if (!IsPlaying)
				_ = ShowImageAsync();
			if (item.NearFace is string near)
				_ = ShowNearAsync(near, load);
		}

		private async Task ShowNearAsync(string near, int mine)
		{
			var found = await FaceCrops.LoadAsync(near, 192);
			if (mine == load)
				NearImage = found;
		}

		private async Task ShowImageAsync()
		{
			if (Current is not PersonViewerItem item)
				return;
			var mine = load;
			IsLoading = true;
			try
			{
				if (item.Face is null && !item.IsVideo)
				{
					// The file itself, at full quality; the viewer zooms into it.
					var bitmap = new BitmapImage();
					bitmap.ImageOpened += (_, _) => { if (mine == load) IsLoading = false; };
					bitmap.ImageFailed += (_, _) =>
					{
						if (mine != load)
							return;
						IsLoading = false;
						Error = "MediaMind_PP_CantShow".GetLocalizedResource();
					};
					bitmap.UriSource = MediaMindPaths.FileUri(item.Path!);
					Image = bitmap;
					return;
				}

				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					throw new InvalidOperationException("The engine is not running.");
				var bytes = item.Face is PersonFaceViewModel face
					? await engine.Api.Teach.FrameAsync(face.LibraryId, face.Face.FaceId)
					: await engine.Api.Fs.ThumbnailAsync(item.Path!, 1024);
				var frame = await bytes.ToBitmapAsync();
				if (mine != load)
					return;
				Image = frame;
				IsLoading = false;
			}
			catch (Exception ex)
			{
				App.Logger?.LogWarning(ex, "MediaMind: could not show a picture of a person");
				if (mine != load)
					return;
				IsLoading = false;
				Error = "MediaMind_PP_CantShow".GetLocalizedResource();
			}
		}
	}
}
