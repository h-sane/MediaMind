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

		// null: cancelled. False: the file is still there. stopPlayback: a playing file cannot be deleted.
		public static async Task<bool?> DeleteAsync(IShellPage shell, XamlRoot xamlRoot, string path, Action stopPlayback)
		{
			if (await DeleteConfirmation.ConfirmRemoveAsync(xamlRoot, path, WithoutAskingKey) is null)
				return null;
			stopPlayback();
			var result = await shell.FilesystemHelpers.DeleteItemsAsync(
				[StorageHelpers.FromPathAndType(path, FilesystemItemType.File)], DeleteConfirmationPolicies.Never, false, true);
			// The disk is the truth: a vault can show a file for a moment after it is gone.
			var deleted = false;
			for (var i = 0; result != ReturnResult.Cancelled && i < 15 && !(deleted = !SystemIO.File.Exists(path)); i++)
				await Task.Delay(200);
			if (deleted)
				await ForgetAsync(path);
			return deleted;
		}

		private static async Task ForgetAsync(string path)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				foreach (var library in await engine.Api.Libraries.ListAsync())
					if (MediaMindPaths.IsUnder(path, library.Path))
						await engine.Api.Teach.ForgetMissingAsync(library.Id, [path]);
			}
			// The file is gone either way; the next read of the folder drops it.
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: a deleted file is still in the index");
			}
		}
	}
}
