// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;

namespace Files.App.Utils.MediaMind
{
	// Files another program is still writing, in scanned and watched folders (GET /v1/downloading).
	// No scan reads them until they are whole; the folder view marks them and the bottom bar counts them.
	internal static class Downloads
	{
		private static bool asking;
		private static HashSet<string> paths = new(StringComparer.OrdinalIgnoreCase);

		public static IReadOnlyList<DownloadingFile> Files { get; private set; } = [];

		// Raised on the UI thread, at every answer while something is downloading and once when it ends.
		public static event EventHandler? Changed;

		public static bool Has(string? path)
			=> path is not null && paths.Contains(path);

		public static int CountIn(string libraryId)
			=> Files.Count(f => f.LibraryIds.Contains(libraryId));

		public static async Task RefreshAsync()
		{
			if (asking || Ioc.Default.GetRequiredService<IMediaMindEngineService>().Api is not { } api)
				return;
			asking = true;
			try
			{
				var files = await api.Libraries.DownloadingAsync();
				if (files.Count == 0 && Files.Count == 0)
					return;
				Files = files;
				paths = files.Select(f => MediaMindPaths.OnMappedDrive(f.Path)).ToHashSet(StringComparer.OrdinalIgnoreCase);
				Changed?.Invoke(null, EventArgs.Empty);
			}
			// Engine busy or restarting: the next question is seconds away.
			catch (Exception)
			{
			}
			finally
			{
				asking = false;
			}
		}
	}
}
