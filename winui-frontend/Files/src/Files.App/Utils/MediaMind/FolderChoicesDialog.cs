// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Views.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.Utils.MediaMind
{
	internal enum FolderChoicesFor
	{
		// Before a scan: unticked folders are ignored.
		Scan,
		// Before a watch starts: unticked folders are left out of it.
		Watch,
		// A watched folder's choice, changed later.
		WatchSettings,
		// Who's who: which folders are ignored.
		Ignore,
	}

	// Which folders inside a folder MediaMind scans and watches (engine: core/ignored_folders.py).
	// Scan for People, Watch, Settings and Who's who all ask through this one window. Nothing
	// changes until its main button is pressed.
	internal static class FolderChoicesDialog
	{
		// Folders were ignored or brought back: what an open page shows of them is out of date.
		public static event EventHandler? FoldersIgnored;

		// Null: cancelled, nothing changed and nothing should start. Otherwise what was changed;
		// a folder without folders inside has nothing to ask and answers at once.
		public static async Task<FolderChoicesResult?> ShowAsync(string path, FolderChoicesFor purpose)
		{
			path = MediaMindPaths.Canonical(path);
			var name = WatchedFolders.FolderName(path);
			var starting = purpose is FolderChoicesFor.Scan or FolderChoicesFor.Watch;
			var watching = purpose is FolderChoicesFor.Watch or FolderChoicesFor.WatchSettings;
			var loading = LoadAsync(path);
			// Read here too, for when the window can't be shown and nothing else awaits it.
			_ = loading.ContinueWith(t => _ = t.Exception, CancellationToken.None, TaskContinuationOptions.OnlyOnFaulted, TaskScheduler.Default);
			await Task.WhenAny(loading, Task.Delay(300));
			if (starting && loading.IsCompletedSuccessfully && NothingToAsk(loading.Result))
				return new(0, 0);

			var root = MainWindow.Instance.Content.XamlRoot;
			var view = new FolderChoicesView(watching, root.Size.Height);
			view.ShowWaiting(Strings.MediaMind_FolderChoicesReading.GetLocalizedResource());
			FolderChoices? choices = null;
			return await RunAsync(
				string.Format(purpose switch
				{
					FolderChoicesFor.Scan => Strings.MediaMind_FolderChoicesScanTitle.GetLocalizedResource(),
					FolderChoicesFor.Ignore => Strings.MediaMind_FolderChoicesIgnoreTitle.GetLocalizedResource(),
					_ => Strings.MediaMind_FolderChoicesWatchTitle.GetLocalizedResource(),
				}, name),
				view,
				(purpose switch
				{
					FolderChoicesFor.Scan => Strings.MediaMind_FolderChoicesScan,
					FolderChoicesFor.Watch => Strings.MediaMind_FolderChoicesWatch,
					_ => Strings.Save,
				}).GetLocalizedResource(),
				async dialog =>
				{
					choices = await loading;
					if (choices.IgnoredBy is { } ignoredBy)
					{
						AskToRestore(dialog, view, ignoredBy, purpose);
						return null;
					}
					if (choices.Folders.Count == 0)
					{
						if (starting)
							return new(0, 0);
						view.ShowText(string.Format(Strings.MediaMind_FolderChoicesNone.GetLocalizedResource(), name));
						dialog.PrimaryButtonText = string.Empty;
						dialog.CloseButtonText = Strings.Close.GetLocalizedResource();
						return null;
					}
					view.Fill(choices);
					return null;
				},
				() => [choices?.IgnoredBy is { } ignored ? Restore(ignored) : view.Changes(path)]);
		}

		// Right-click on folders: ignore them, or bring back one that is ignored. Returns null when cancelled.
		public static async Task<FolderChoicesResult?> IgnoreAsync(IReadOnlyList<string> paths)
		{
			var folders = paths.Select(MediaMindPaths.Canonical).ToList();
			var view = new FolderChoicesView(false, MainWindow.Instance.Content.XamlRoot.Size.Height);
			view.ShowWaiting(Strings.MediaMind_FolderChoicesReading.GetLocalizedResource());
			string? ignoredBy = null;
			var result = await RunAsync(
				folders.Count == 1
					? string.Format(Strings.MediaMind_IgnoreFolderTitle.GetLocalizedResource(), WatchedFolders.FolderName(folders[0]))
					: Counts.Format(Strings.MediaMind_IgnoreFoldersTitle.GetLocalizedResource(), folders.Count),
				view,
				Strings.MediaMind_IgnoreFolderConfirm.GetLocalizedResource(),
				async dialog =>
				{
					if (folders.Count == 1)
						ignoredBy = (await (await ApiAsync()).Libraries.WatchStatusAsync(folders[0])).IgnoredBy;
					if (ignoredBy is not null)
						AskToRestore(dialog, view, ignoredBy, FolderChoicesFor.Ignore);
					else
						view.ShowText(Strings.MediaMind_IgnoreFolderBody.GetLocalizedResource());
					return null;
				},
				() => ignoredBy is not null ? [Restore(ignoredBy)]
					: folders.Select(f => new FolderChoicesBody(f, [string.Empty], [], [], [])).ToList(),
				done => done.Restored > 0
					? (string.Format(Strings.MediaMind_FolderIsBackTitle.GetLocalizedResource(), WatchedFolders.FolderName(ignoredBy ?? folders[0])),
						Counts.Format(Strings.MediaMind_FoldersSavedReturned.GetLocalizedResource(), done.Returned))
					: (folders.Count == 1
							? string.Format(Strings.MediaMind_FolderIsIgnoredTitle.GetLocalizedResource(), WatchedFolders.FolderName(folders[0]))
							: Counts.Format(Strings.MediaMind_FoldersIgnoredTitle.GetLocalizedResource(), folders.Count),
						Counts.Format(Strings.MediaMind_FoldersSavedRemoved.GetLocalizedResource(), done.Removed)));
			if (result is not null && ignoredBy is not null)
				await ScanAgainAsync(ignoredBy);
			return result;
		}

		// A folder that came back: its files are known, and a scan finds their faces again.
		public static async Task ScanAgainAsync(string path)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			var (libraryId, _) = await MediaMindLibraryLookup.FindAsync(engine, path);
			if (libraryId.Length == 0 || engine.Api is null)
				return;
			try
			{
				await engine.Api.Scans.StartAsync(libraryId, "faces", withDuplicates: true);
			}
			// Being scanned already, or no face model yet: the folder is back either way.
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: no scan started for a folder that is no longer ignored");
			}
		}

		private static bool NothingToAsk(FolderChoices choices)
			=> choices.IgnoredBy is null && choices.Folders.Count == 0;

		private static FolderChoicesBody Restore(string folder)
			=> new(folder, [], [string.Empty], [], []);

		private static void AskToRestore(ContentDialog dialog, FolderChoicesView view, string ignoredBy, FolderChoicesFor purpose)
		{
			dialog.Title = string.Format(Strings.MediaMind_FolderIsIgnoredTitle.GetLocalizedResource(), WatchedFolders.FolderName(ignoredBy));
			view.ShowText(Strings.MediaMind_FolderIsIgnoredBody.GetLocalizedResource());
			dialog.PrimaryButtonText = (purpose switch
			{
				FolderChoicesFor.Scan => Strings.MediaMind_StopIgnoringAndScan,
				FolderChoicesFor.Watch => Strings.MediaMind_StopIgnoringAndWatch,
				_ => Strings.MediaMind_IgnoredRestore,
			}).GetLocalizedResource();
		}

		private static async Task<MediaMindApiClient> ApiAsync()
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
				throw new InvalidOperationException(Strings.MediaMind_EngineUnavailable.GetLocalizedResource());
			return engine.Api;
		}

		private static async Task<FolderChoices> LoadAsync(string path)
			=> await (await ApiAsync()).Libraries.FolderChoicesAsync(path);

		// `prepare` fills the window (a result ends it at once); the main button sends `changes` and
		// closes the window when the engine has made them, or says `doneText` (title, text) in it. It stays open, with
		// the reason, when it could not.
		private static async Task<FolderChoicesResult?> RunAsync(string title, FolderChoicesView view, string action,
			Func<ContentDialog, Task<FolderChoicesResult?>> prepare, Func<IReadOnlyList<FolderChoicesBody>> changes,
			Func<FolderChoicesResult, (string Title, string Text)>? doneText = null)
		{
			FolderChoicesResult? result = null;
			var saving = false;
			var closed = false;
			var dialog = new ContentDialog
			{
				XamlRoot = MainWindow.Instance.Content.XamlRoot,
				Title = title,
				Content = view,
				PrimaryButtonText = action,
				CloseButtonText = Strings.Cancel.GetLocalizedResource(),
				DefaultButton = ContentDialogButton.Primary,
				IsPrimaryButtonEnabled = false,
			};
			dialog.Resources["ContentDialogMaxWidth"] = 560d;
			dialog.Closing += (_, args) => args.Cancel = saving;
			dialog.Closed += (_, _) => closed = true;
			dialog.PrimaryButtonClick += async (_, args) =>
			{
				args.Cancel = true;
				if (saving)
					return;
				saving = true;
				dialog.IsPrimaryButtonEnabled = false;
				view.ShowWaiting(Strings.MediaMind_FolderChoicesSaving.GetLocalizedResource());
				try
				{
					var api = await ApiAsync();
					var total = new FolderChoicesResult(0, 0);
					foreach (var body in changes())
					{
						if (body.Ignore.Count + body.Restore.Count + body.Unwatch.Count + body.Watch.Count == 0)
							continue;
						var one = await api.Libraries.SetFolderChoicesAsync(body);
						total = new(total.Removed + one.Removed, total.Returned + one.Returned, total.Ignored + one.Ignored, total.Restored + one.Restored);
					}
					result = total;
					saving = false;
					WatchedFolders.RaiseChanged();
					if (total.Ignored + total.Restored > 0)
						FoldersIgnored?.Invoke(null, EventArgs.Empty);
					if (doneText is null)
					{
						dialog.Hide();
						return;
					}
					var (doneTitle, text) = doneText(total);
					dialog.Title = doneTitle;
					view.ShowText(text);
					dialog.PrimaryButtonText = string.Empty;
					dialog.CloseButtonText = Strings.Close.GetLocalizedResource();
				}
				catch (Exception ex)
				{
					App.Logger.LogWarning(ex, "MediaMind: the folder choice was not saved");
					saving = false;
					view.ShowError(ex.Message);
					dialog.IsPrimaryButtonEnabled = true;
				}
			};

			Windows.Foundation.IAsyncOperation<ContentDialogResult> showing;
			try
			{
				showing = dialog.ShowAsync();
			}
			// Another window is open (Scan pressed twice): that one stands. Left uncaught this closes the app.
			catch (System.Runtime.InteropServices.COMException ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: the folder choice was not shown, another window is open");
				return null;
			}
			try
			{
				if (await prepare(dialog) is { } done && !closed)
				{
					result = done;
					dialog.Hide();
				}
				dialog.IsPrimaryButtonEnabled = dialog.PrimaryButtonText.Length > 0;
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: the folders to choose from could not be read");
				view.ShowError(ex.Message);
			}
			await showing;
			return result;
		}
	}
}
