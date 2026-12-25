// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.Utils.MediaMind
{
	// The picture of one face, by the "{library id}/{face id}" the engine names faces with. The engine
	// keeps the crops on disk; Persons.FaceThumbnailAsync lines up only those it still has to cut.
	internal static class FaceCrops
	{
		public static string Key(string libraryId, long faceId)
			=> $"{libraryId}/{faceId}";

		public static Task<BitmapImage?> LoadAsync(string face, int size)
			=> LoadAsync(face, size, keptOnly: false);

		// The first of these that can be shown: a kept one before any that has to be cut.
		public static async Task<BitmapImage?> FirstAsync(IReadOnlyList<string>? faces, int size)
		{
			foreach (var keptOnly in new[] { true, false })
				foreach (var face in faces ?? [])
					if (await LoadAsync(face, size, keptOnly) is BitmapImage image)
						return image;
			return null;
		}

		private static async Task<BitmapImage?> LoadAsync(string face, int size, bool keptOnly)
		{
			var slash = face.LastIndexOf('/');
			if (slash <= 0 || !long.TryParse(face[(slash + 1)..], out var faceId))
				return null;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return null;
				if (!keptOnly)
					return await (await engine.Api.Persons.FaceThumbnailAsync(face[..slash], faceId, size)).ToBitmapAsync();
				var kept = await engine.Api.Persons.KeptFaceThumbnailAsync(face[..slash], faceId, size);
				return kept.Length == 0 ? null : await kept.ToBitmapAsync();
			}
			// Best-effort: the initials stay.
			catch (Exception)
			{
				return null;
			}
		}
	}
}
