// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.Shared.Helpers;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// One picture in a Suggestions group: a copy and the one already there, a picture asked about,
	// one of a new face's pictures, a filed picture. Its ids say which engine answer it takes.
	// Thumbnails load when the tile comes on screen and load again the next time if they failed
	// (a locked vault opens later), so a tile is never left blank for good.
	public sealed partial class SuggestionEntry : ObservableObject
	{
		public required string Key { get; init; }

		// The picture, and for copies the one already there.
		public required string Path { get; init; }

		public string OtherPath { get; init; } = string.Empty;

		public string LibraryId { get; init; } = string.Empty;

		public long CopyId { get; init; }

		public bool IsExactCopy { get; init; }

		public long FlagId { get; init; }

		public long PendingId { get; init; }

		public long FaceId { get; init; }

		public long PersonId { get; init; }

		// Filed: the batch this picture was filed with.
		public long BatchId { get; init; }

		public long FileId { get; init; }

		public long BindingId { get; init; }

		// In the wrong folder: the engine's id for it, and the folder it can go to ("" when there is none).
		public long MisplacedId { get; init; }

		public string MoveTo { get; init; } = string.Empty;

		public string FileName => Path.Length > 0 ? SystemIO.Path.GetFileName(Path) : Strings.MediaMindSugg_PictureUnknown.GetLocalizedResource();

		public bool IsVideo => FileExtensionHelpers.IsVideoFile(SystemIO.Path.GetExtension(Path));

		public bool IsPair => OtherPath.Length > 0;

		public Visibility PairVisibility => IsPair ? Visibility.Visible : Visibility.Collapsed;

		// Two 148 px pictures and their gap, or one, plus the card's padding and border and the tile's padding.
		public double TileWidth => IsPair ? 318 : 166;

		public Visibility SingleVisibility => IsPair ? Visibility.Collapsed : Visibility.Visible;

		public Visibility VideoBadgeVisibility => IsVideo ? Visibility.Visible : Visibility.Collapsed;

		// A short note under the tile: "Exact copy", "Looks the same", a folder.
		public string Note { get; init; } = string.Empty;

		public string ToolTip => IsPair ? $"{Path}\n{OtherPath}" : Path;

		// The tile's name for screen readers and the automation channel.
		public override string ToString() => FileName;

		// ---- Thumbnails ----

		private BitmapImage? thumb;
		public BitmapImage? Thumb
		{
			get => thumb;
			private set => SetProperty(ref thumb, value);
		}

		private BitmapImage? otherThumb;
		public BitmapImage? OtherThumb
		{
			get => otherThumb;
			private set => SetProperty(ref otherThumb, value);
		}

		private bool thumbFailed;
		public bool ThumbFailed
		{
			get => thumbFailed;
			private set
			{
				if (SetProperty(ref thumbFailed, value))
					OnPropertyChanged(nameof(UnreadableVisibility));
			}
		}

		// The picture can't be read now (a locked vault, a drive away): said on the tile.
		public Visibility UnreadableVisibility => ThumbFailed ? Visibility.Visible : Visibility.Collapsed;

		private int loading;

		// Fallback for a picture with no path: the face itself.
		public string FaceLibraryId { get; init; } = string.Empty;

		public async Task LoadThumbsAsync()
		{
			if ((Thumb is not null && (!IsPair || OtherThumb is not null)) || Interlocked.Exchange(ref loading, 1) == 1)
				return;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;
				var failed = false;
				if (Thumb is null)
				{
					Thumb = await LoadAsync(engine.Api, Path);
					failed = Thumb is null;
				}
				if (IsPair && OtherThumb is null)
				{
					OtherThumb = await LoadAsync(engine.Api, OtherPath);
					failed |= OtherThumb is null;
				}
				ThumbFailed = failed;
			}
			finally
			{
				Interlocked.Exchange(ref loading, 0);
			}
		}

		private async Task<BitmapImage?> LoadAsync(MediaMindApiClient api, string path)
		{
			try
			{
				byte[]? bytes = path.Length > 0
					? await api.Fs.ThumbnailAsync(path, 256)
					: FaceLibraryId.Length > 0 ? await api.Persons.FaceThumbnailAsync(FaceLibraryId, FaceId, 256) : null;
				return await SuggestionsViewModel.UiDispatcher.EnqueueOrInvokeAsync<BitmapImage?>(() => bytes.ToBitmapAsync());
			}
			catch (Exception ex)
			{
				Ioc.Default.GetRequiredService<ILogger<App>>().LogDebug(ex, "A suggestion's picture could not be loaded.");
				return null;
			}
		}

		// ---- What its answer is doing ----

		private string state = string.Empty;
		public string State
		{
			get => state;
			set
			{
				if (SetProperty(ref state, value))
					OnPropertyChanged(nameof(StateVisibility));
			}
		}

		public Visibility StateVisibility => State.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
	}
}
