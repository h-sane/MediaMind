// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using System.Diagnostics;
using Microsoft.UI.Xaml;

namespace Files.App.Utils.MediaMind
{
	// What became of the files of one delete. Reason: why the first of those left is still there.
	internal sealed record DeleteOutcome(int Deleted, IReadOnlyList<string> Left, string Reason);

	// Some files of a delete are still there, and go back where they were on the page.
	internal sealed class FilesLeftException(DeleteOutcome outcome, IReadOnlyList<string> asked) : Exception(ViewerDelete.Describe(outcome, asked))
	{
		public DeleteOutcome Outcome { get; } = outcome;
	}

	// MediaMind: deleting from the media pages. The page asks, takes the files off the screen at once and
	// lets RunAsync delete them behind it; what could not be deleted comes back with the reason.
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

		// Null: cancelled. Otherwise whether the file may be deleted for good, as its drive has no Recycle Bin.
		public static Task<bool?> AskAsync(XamlRoot xamlRoot, string path)
			=> DeleteConfirmation.ConfirmRemoveAsync(xamlRoot, path, WithoutAskingKey);

		// The same for everything picked in a list.
		public static async Task<bool?> AskManyAsync(XamlRoot xamlRoot, IReadOnlyList<string> paths)
			=> paths.Count == 0 ? null : await DeleteConfirmation.ConfirmRemoveManyAsync(xamlRoot, paths, ManyWithoutAskingKey);

		public static string Describe(DeleteOutcome outcome, IReadOnlyList<string> asked)
			=> outcome.Left.Count == 0
				? Counts.Format(Strings.MediaMind_DeletedMany.GetLocalizedResource(), outcome.Deleted)
				: asked.Count == 1
					? Counts.Format(Strings.MediaMind_DeleteCameBack.GetLocalizedResource(), SystemIO.Path.GetFileName(asked[0]), outcome.Reason)
					: Counts.Format(Strings.MediaMind_DeletedSomeLeft.GetLocalizedResource(), outcome.Deleted, outcome.Left.Count, outcome.Reason);

		public static async Task RunOrThrowAsync(IShellPage shell, IReadOnlyList<string> paths, bool forGood)
		{
			var outcome = await RunAsync(shell, paths, forGood);
			if (outcome.Left.Count > 0)
				throw new FilesLeftException(outcome, paths);
		}

		// Deletes files the user agreed to delete, and takes them out of the index of every folder.
		// forGood: they also agreed to lose what cannot go to the Recycle Bin. Never throws.
		public static async Task<DeleteOutcome> RunAsync(IShellPage shell, IReadOnlyList<string> paths, bool forGood)
		{
			var clock = Stopwatch.StartNew();
			var files = paths.Distinct(StringComparer.OrdinalIgnoreCase).ToList();
			var deleted = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
			var reason = string.Empty;
			long asked = 0, removed = 0;
			try
			{
				var trash = Ioc.Default.GetRequiredService<IStorageTrashBinService>();
				List<string> toBin = [], direct = [];
				foreach (var file in files)
				{
					if (await trash.CanGoTrashBin(file))
						toBin.Add(file);
					else if (forGood)
						direct.Add(file);
					// Agreeing to the Recycle Bin is not agreeing to lose the file: it stays, and the
					// next question about it says that it would be for good.
					else
					{
						DeleteConfirmation.BinRefused(file);
						reason = Strings.MediaMind_DeleteNoBin.GetLocalizedResource();
					}
				}
				asked = clock.ElapsedMilliseconds;

				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is not { } api)
					throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
				// The engine deletes and forgets in one request: one trip to a slow drive for each file.
				foreach (var part in direct.Chunk(20))
				{
					var report = await api.FsOps.DeleteAsync(part, true);
					for (var i = 0; i < part.Length; i++)
						if (report.Entries[i].Action != "error" || await IsGoneAsync(part[i]))
							deleted.Add(part[i]);
						else if (reason.Length == 0)
							reason = report.Entries[i].Error;
				}
				// The app's own delete, so Ctrl+Z brings them back.
				if (toBin.Count > 0)
				{
					var free = new List<string>();
					foreach (var file in toBin)
						if (await IsFreeAsync(file))
							free.Add(file);
						else
							reason = Strings.MediaMind_DeleteInUse.GetLocalizedResource();
					if (free.Count > 0)
						await shell.FilesystemHelpers.DeleteItemsAsync(
							free.Select(p => StorageHelpers.FromPathAndType(p, FilesystemItemType.File)), DeleteConfirmationPolicies.Never, false, true);
					var binned = new List<string>();
					foreach (var file in free)
						if (await IsGoneSoonAsync(file))
							binned.Add(file);
						else if (reason.Length == 0)
							reason = Strings.MediaMind_DeleteStillThere.GetLocalizedResource();
					deleted.UnionWith(binned);
					removed = clock.ElapsedMilliseconds;
					if (binned.Count > 0)
						await api.FsOps.DeletedAsync(binned);
				}
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: a delete stopped");
				reason = ex.Message;
				foreach (var file in files.Where(f => !deleted.Contains(f)))
					if (await IsGoneAsync(file))
						deleted.Add(file);
			}
			App.Logger.LogInformation("MediaMind: {Deleted} of {Count} file(s) deleted in {Total} ms (Recycle Bin asked {Asked} ms, removed by {Removed} ms)",
				deleted.Count, files.Count, clock.ElapsedMilliseconds, asked, removed);
			return new(deleted.Count, files.Where(f => !deleted.Contains(f)).ToList(), reason);
		}

		// Not there although its folder is: a drive that went away has lost nothing.
		private static Task<bool> IsGoneAsync(string path)
			=> Task.Run(() => !SystemIO.File.Exists(path) && SystemIO.Directory.Exists(SystemIO.Path.GetDirectoryName(path)));

		// The shell can say it is done a moment before the file has left.
		private static async Task<bool> IsGoneSoonAsync(string path)
		{
			for (var i = 0; i < 15; i++)
			{
				if (await IsGoneAsync(path))
					return true;
				await Task.Delay(200);
			}
			return false;
		}

		// A video that was playing is let go of a moment after its player is.
		private static Task<bool> IsFreeAsync(string path)
			=> Task.Run(async () =>
			{
				const int InUse = unchecked((int)0x80070020);
				for (var i = 0; i < 20; i++)
				{
					try
					{
						using var _ = SystemIO.File.Open(path, SystemIO.FileMode.Open, SystemIO.FileAccess.Read, SystemIO.FileShare.None);
						return true;
					}
					catch (SystemIO.IOException ex) when (ex.HResult == InUse)
					{
						await Task.Delay(100);
					}
					// Anything else is for the delete itself to find out.
					catch (Exception)
					{
						return true;
					}
				}
				return false;
			});
	}
}
