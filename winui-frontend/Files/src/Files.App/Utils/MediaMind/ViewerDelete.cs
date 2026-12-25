// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;

namespace Files.App.Utils.MediaMind
{
	// MediaMind: "Delete file" from a full-size picture or video. Asks, deletes as the app does
	// (to the Recycle Bin where the drive has one) and drops the file from every folder's index.
	internal static class ViewerDelete
	{
		// Who's who's own setting, so its "ask again" link brings the question back here too.
		private const string WithoutAskingKey = "MediaMind.Review.DeleteWithoutAsking";

		// A separate "don't ask": agreeing to lose one file unasked does not cover many.
		private const string ManyWithoutAskingKey = "MediaMind.Picked.DeleteWithoutAsking";

		// A "don't ask" was ticked for one of these deletes.
		public static bool Unasked
			=> DeleteConfirmation.IsSkippedAny(WithoutAskingKey) || DeleteConfirmation.IsSkippedAny(ManyWithoutAskingKey);

		public static void AskAgain()
		{
			DeleteConfirmation.SetSkipped(WithoutAskingKey, false);
			DeleteConfirmation.SetSkipped(ManyWithoutAskingKey, false);
		}

		// The same for everything picked in a list. Null: cancelled.
		public static async Task<(int Deleted, int Left)?> DeleteManyAsync(IShellPage shell, XamlRoot xamlRoot, IReadOnlyList<string> paths)
		{
			var files = paths.Distinct(StringComparer.OrdinalIgnoreCase).ToList();
			if (files.Count == 0 || await DeleteConfirmation.ConfirmRemoveManyAsync(xamlRoot, files, ManyWithoutAskingKey) is not bool permanent)
				return null;
			var targets = files;
			// Some go to the Recycle Bin: one on a drive without it stays, as nobody agreed to lose it for good.
			if (!permanent)
			{
				var trash = Ioc.Default.GetRequiredService<IStorageTrashBinService>();
				targets = [];
				foreach (var file in files)
					if (await trash.CanGoTrashBin(file))
						targets.Add(file);
			}
			var gone = await RemoveAsync(shell, targets);
			return (gone.Count, files.Count - gone.Count);
		}

		public static string Describe((int Deleted, int Left) done)
			=> done.Left == 0
				? Counts.Format(Strings.MediaMind_DeletedMany.GetLocalizedResource(), done.Deleted)
				: Counts.Format(Strings.MediaMind_DeletedSomeLeft.GetLocalizedResource(), done.Deleted, done.Left);

		// null: cancelled. False: the file is still there. stopPlayback: a playing file cannot be deleted.
		public static async Task<bool?> DeleteAsync(IShellPage shell, XamlRoot xamlRoot, string path, Action stopPlayback)
		{
			if (await DeleteConfirmation.ConfirmRemoveAsync(xamlRoot, path, WithoutAskingKey) is null)
				return null;
			stopPlayback();
			return (await RemoveAsync(shell, [path])).Count > 0;
		}

		// The files that are gone afterwards.
		private static async Task<List<string>> RemoveAsync(IShellPage shell, IReadOnlyList<string> paths)
		{
			List<string> gone = [];
			if (paths.Count == 0)
				return gone;
			var result = await shell.FilesystemHelpers.DeleteItemsAsync(
				paths.Select(p => StorageHelpers.FromPathAndType(p, FilesystemItemType.File)), DeleteConfirmationPolicies.Never, false, true);
			// The disk is the truth: a vault can show a file for a moment after it is gone.
			for (var i = 0; i < 15; i++)
			{
				gone = await Task.Run(() => paths.Where(p => !SystemIO.File.Exists(p)).ToList());
				if (gone.Count == paths.Count || result == ReturnResult.Cancelled)
					break;
				await Task.Delay(200);
			}
			if (gone.Count > 0)
				await ForgetAsync(gone);
			return gone;
		}

		private static async Task ForgetAsync(IReadOnlyList<string> paths)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				foreach (var library in await engine.Api.Libraries.ListAsync())
				{
					var inside = paths.Where(p => MediaMindPaths.IsUnder(p, library.Path)).ToList();
					if (inside.Count > 0)
						await engine.Api.Teach.ForgetMissingAsync(library.Id, inside);
				}
			}
			// The file is gone either way; the next read of the folder drops it.
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: a deleted file is still in the index");
			}
		}
	}
}
