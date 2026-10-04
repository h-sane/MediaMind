// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// One small picture on a Suggestions card: a file's thumbnail or a face crop. Loads itself
	// when the card is first shown and stays blank (the card shows a grey tile) if it can't.
	public sealed partial class SuggestionThumb : ObservableObject
	{
		private BitmapImage? picture;
		public BitmapImage? Picture
		{
			get => picture;
			private set => SetProperty(ref picture, value);
		}

		// The file's name, shown as a tooltip.
		public string Caption { get; }

		private readonly string? filePath;
		private readonly string libraryId;
		private readonly long faceId;
		private readonly int size;

		private SuggestionThumb(string caption, string? filePath, string libraryId, long faceId, int size)
		{
			Caption = caption;
			this.filePath = filePath;
			this.libraryId = libraryId;
			this.faceId = faceId;
			this.size = size;
		}

		public static SuggestionThumb ForFile(string absolutePath, int size)
			=> new(SystemIO.Path.GetFileName(absolutePath), absolutePath, string.Empty, 0, size);

		public static SuggestionThumb ForFace(string libraryId, long faceId, int size)
			=> new(string.Empty, null, libraryId, faceId, size);

		public async Task LoadAsync()
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;

				byte[]? bytes = null;
				if (filePath is not null)
					bytes = await engine.Api.Fs.ThumbnailAsync(filePath, Math.Clamp(size, 64, 1024));
				else
				{
					bytes = await engine.Api.Persons.FaceThumbnailAsync(libraryId, faceId, size);
				}

				var bitmap = await SuggestionThumbnails.DecodeAsync(bytes);
				if (bitmap is not null)
					Picture = bitmap;
			}
			// Best-effort: a picture that can't be read leaves the grey tile.
			catch (Exception ex)
			{
				Ioc.Default.GetRequiredService<ILogger<App>>().LogDebug(ex, "Suggestion thumbnail could not be loaded.");
			}
		}
	}

	internal static class SuggestionThumbnails
	{

		// A BitmapImage must be made on the UI thread; the thumbnail bytes arrive on whichever
		// thread the request finished on.
		public static Task<BitmapImage?> DecodeAsync(byte[]? bytes)
			=> SuggestionsViewModel.UiDispatcher.EnqueueOrInvokeAsync<BitmapImage?>(() => bytes.ToBitmapAsync());
	}
}
