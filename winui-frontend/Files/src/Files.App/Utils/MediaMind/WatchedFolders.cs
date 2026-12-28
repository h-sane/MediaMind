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

		public static void RaiseChanged()
			=> Changed?.Invoke(null, EventArgs.Empty);

		// Faces: arrivals also get faces found and sorted, not only the copy check. Null keeps the
		// folder's own choice; a folder never watched starts copies only. Role: "inbox" (a source)
		// or "people" (a destination) turns faces on too; null keeps the folder's role.
		public static async Task<WatchStatus> SetAsync(string path, bool watched, bool? faces = null, string? role = null)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api == null)
				throw new InvalidOperationException(Strings.MediaMind_EngineUnavailable.GetLocalizedResource());
			var status = await engine.Api.Libraries.SetWatchAsync(path, watched, faces, role);
			Changed?.Invoke(null, EventArgs.Empty);
			return status;
		}

		// The user pressed Watch: what is in the folder is checked now, for copies and, when chosen,
		// faces, and so is every new file from here on (D18). A folder checked before only has its new files read.
		public static async Task<WatchStatus> StartAsync(string path, bool faces)
		{
			var status = await SetAsync(path, true, faces);
			var api = Ioc.Default.GetRequiredService<IMediaMindEngineService>().Api;
			if (api is null || status.LibraryId is null)
				return status;
			try
			{
				await api.Scans.StartAsync(status.LibraryId, faces ? "faces" : "dedupe", withDuplicates: faces, watching: true);
			}
			// Being checked already.
			catch (System.Net.Http.HttpRequestException ex) when (ex.StatusCode == System.Net.HttpStatusCode.Conflict)
			{
			}
			// No face model on this computer yet: copies can be checked without one.
			catch (System.Net.Http.HttpRequestException ex) when (ex.StatusCode == System.Net.HttpStatusCode.UnprocessableEntity)
			{
				await api.Scans.StartAsync(status.LibraryId, "dedupe", watching: true);
			}
			return status;
		}

		// What turning watching on did: covered by a folder above, copies only, or copies and faces.
		public static string StartedText(WatchStatus status)
		{
			var name = FolderName(status.Path);
			if (status.CoveredBy is not null && !status.Watched)
				return Counts.Format(Strings.MediaMind_WatchCovered.GetLocalizedResource(), name, status.CoveredBy.Name);
			return Counts.Format((status.Faces ? Strings.MediaMind_WatchStarted : Strings.MediaMind_WatchStartedCopies).GetLocalizedResource(), name);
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
