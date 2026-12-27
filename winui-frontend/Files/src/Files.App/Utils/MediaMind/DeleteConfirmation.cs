// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.Utils.MediaMind
{
	// MediaMind: the one delete confirmation used by the review pages. It names the files,
	// says plainly whether they go to the Recycle Bin or are deleted for good (a network drive
	// such as the vault has no Recycle Bin), and offers "Don't ask again on this page".
	// Each page keeps its own "don't ask" setting under its own key.
	internal static class DeleteConfirmation
	{
		public static bool IsSkipped(string settingKey)
		{
			try { return Windows.Storage.ApplicationData.Current.LocalSettings.Values[settingKey] is true; }
			catch (Exception) { return false; }
		}

		// The tick given for deleting for good is kept apart from the one for the Recycle Bin.
		public const string ForGood = ".Permanent";

		// Nothing holds the page up between two deletes, so without a question a double click would take
		// the next file along.
		private const int DoubleClickMs = 400;
		private static long lastUnasked;

		// Drives that took a file into their Recycle Bin check before: asking the shell again for every
		// file held the screen up. The delete itself asks for each file (ViewerDelete.RunAsync).
		private static readonly HashSet<string> drivesWithBin = new(StringComparer.OrdinalIgnoreCase);
		private static readonly HashSet<string> refusedByBin = new(StringComparer.OrdinalIgnoreCase);

		public static void BinRefused(string path) => refusedByBin.Add(path);

		public static async Task<bool> GoesToBinAsync(string path)
		{
			var drive = SystemIO.Path.GetPathRoot(path) ?? string.Empty;
			if (drivesWithBin.Contains(drive) && !refusedByBin.Contains(path))
				return true;
			if (!await Ioc.Default.GetRequiredService<IStorageTrashBinService>().CanGoTrashBin(path))
				return false;
			drivesWithBin.Add(drive);
			return true;
		}

		// Either tick.
		public static bool IsSkippedAny(string settingKey)
			=> IsSkipped(settingKey) || IsSkipped(settingKey + ForGood);

		// Asking again (skipped: false) takes back both ticks.
		public static void SetSkipped(string settingKey, bool skipped)
		{
			try
			{
				Windows.Storage.ApplicationData.Current.LocalSettings.Values[settingKey] = skipped;
				if (!skipped)
					Windows.Storage.ApplicationData.Current.LocalSettings.Values[settingKey + ForGood] = false;
			}
			catch (Exception) { }
		}

		// True to go ahead. Returns at once when the user chose not to be asked.
		public static async Task<bool> ConfirmAsync(XamlRoot xamlRoot, IReadOnlyList<string> paths, bool toRecycleBin, string settingKey)
		{
			if (IsSkipped(settingKey))
			{
				var now = Environment.TickCount64;
				if (now - lastUnasked < DoubleClickMs)
					return false;
				lastUnasked = now;
				return true;
			}
			var dontAsk = new CheckBox
			{
				Content = (toRecycleBin ? Strings.MediaMind_ReviewDeleteDontAsk : Strings.MediaMind_ReviewDeleteDontAskForGood).GetLocalizedResource(),
			};
			var dialog = new ContentDialog
			{
				XamlRoot = xamlRoot,
				Title = paths.Count == 1
					? Strings.MediaMind_ReviewDeleteTitle.GetLocalizedResource()
					: Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewDeleteTitleMany.GetLocalizedResource(), paths.Count),
				Content = new StackPanel
				{
					Spacing = 12,
					MaxWidth = 420,
					Children =
					{
						new TextBlock { Text = string.Join("\n", paths.Take(5).Select(SystemIO.Path.GetFileName)) + (paths.Count > 5 ? "\n…" : string.Empty), TextWrapping = TextWrapping.Wrap, TextTrimming = TextTrimming.CharacterEllipsis },
						new TextBlock
						{
							Text = (toRecycleBin ? Strings.MediaMind_ReviewDeleteToBin : Strings.MediaMind_ReviewDeletePermanent).GetLocalizedResource(),
							TextWrapping = TextWrapping.Wrap,
							Opacity = 0.8,
						},
						dontAsk,
					},
				},
				PrimaryButtonText = Strings.MediaMind_ReviewDeleteConfirm.GetLocalizedResource(),
				CloseButtonText = Strings.Cancel.GetLocalizedResource(),
				DefaultButton = ContentDialogButton.Primary,
			};
			try
			{
				if (await dialog.ShowAsync() != ContentDialogResult.Primary)
					return false;
			}
			// Another dialog is already open in this window: nothing is deleted, and the app stays up.
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not ask before deleting");
				return false;
			}
			if (dontAsk.IsChecked == true)
				SetSkipped(settingKey, true);
			return true;
		}

		// Removing one copy: to the Recycle Bin where its drive has one, otherwise deleted for good, which
		// is asked about on its own (a "don't ask" given for the Recycle Bin doesn't cover it).
		// Returns whether the removal is permanent, or null when the user cancelled.
		public static async Task<bool?> ConfirmRemoveAsync(XamlRoot xamlRoot, string path, string settingKey)
		{
			var toRecycleBin = await GoesToBinAsync(path);
			if (!await ConfirmAsync(xamlRoot, [path], toRecycleBin, toRecycleBin ? settingKey : settingKey + ForGood))
				return null;
			return !toRecycleBin;
		}

		// Removing many: deleted for good only when none of them can go to the Recycle Bin; when some
		// can, the others are left where they are (the engine says which). Null when cancelled.
		public static async Task<bool?> ConfirmRemoveManyAsync(XamlRoot xamlRoot, IReadOnlyList<string> paths, string settingKey)
		{
			if (paths.Count == 1)
				return await ConfirmRemoveAsync(xamlRoot, paths[0], settingKey);
			var anyToRecycleBin = false;
			foreach (var folder in paths.Select(SystemIO.Path.GetDirectoryName).Distinct(StringComparer.OrdinalIgnoreCase))
				if (!string.IsNullOrEmpty(folder) && await GoesToBinAsync(paths.First(p => SystemIO.Path.GetDirectoryName(p) == folder)))
				{
					anyToRecycleBin = true;
					break;
				}
			if (!await ConfirmAsync(xamlRoot, paths, anyToRecycleBin, anyToRecycleBin ? settingKey : settingKey + ForGood))
				return null;
			return !anyToRecycleBin;
		}
	}
}
