// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;

namespace Files.App.Utils.MediaMind
{
	// Watched folders (docs/WATCHDOG_PLAN.md D1): new files in a watched folder and its subfolders
	// are checked as they arrive. The toolbar button, the prompt after a scan and the settings page
	// all change it through here, so each follows the others.
	internal static class WatchedFolders
	{
		public static event EventHandler? Changed;

		public static async Task<WatchStatus> SetAsync(string path, bool watched)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api == null)
				throw new InvalidOperationException(Strings.MediaMind_EngineUnavailable.GetLocalizedResource());
			var status = await engine.Api.Libraries.SetWatchAsync(path, watched);
			Changed?.Invoke(null, EventArgs.Empty);
			return status;
		}

		public static string FolderName(string path)
		{
			var leaf = System.IO.Path.GetFileName(path.TrimEnd('\\', '/'));
			return string.IsNullOrEmpty(leaf) ? path : leaf;
		}

		// "Kestrel", "Kestrel and Xylo", "Kestrel, Xylo and Nimbus", "Kestrel, Xylo, Nimbus and 4 more".
		public static string NameList(IReadOnlyList<FolderRef> folders)
		{
			var names = folders.Select(f => f.Name).ToList();
			if (names.Count == 1)
				return names[0];
			if (names.Count <= 3)
				return string.Format(Strings.MediaMind_NamesAnd.GetLocalizedResource(), string.Join(", ", names.Take(names.Count - 1)), names[names.Count - 1]);
			return string.Format(Strings.MediaMind_NamesAndMore.GetLocalizedResource(), string.Join(", ", names.Take(3)), names.Count - 3);
		}
	}
}
