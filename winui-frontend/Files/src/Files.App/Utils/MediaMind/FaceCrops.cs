// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.Utils.MediaMind
{
	// The picture of one face, by the "{library id}/{face id}" the engine names faces with. The engine
	// keeps the crops on disk; a few are asked for at a time, so a grid of hundreds stays quick.
	internal static class FaceCrops
	{
		private static readonly SemaphoreSlim gate = new(6);

		public static string Key(string libraryId, long faceId)
			=> $"{libraryId}/{faceId}";

		public static async Task<BitmapImage?> LoadAsync(string face, int size)
		{
			var slash = face.LastIndexOf('/');
			if (slash <= 0 || !long.TryParse(face[(slash + 1)..], out var faceId))
				return null;
			await gate.WaitAsync();
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return null;
				return await (await engine.Api.Persons.FaceThumbnailAsync(face[..slash], faceId, size)).ToBitmapAsync();
			}
			// Best-effort: the initials stay.
			catch (Exception)
			{
				return null;
			}
			finally
			{
				gate.Release();
			}
		}

		// The first of these that can be shown.
		public static async Task<BitmapImage?> FirstAsync(IReadOnlyList<string>? faces, int size)
		{
			foreach (var face in faces ?? [])
				if (await LoadAsync(face, size) is BitmapImage image)
					return image;
			return null;
		}
	}
}
