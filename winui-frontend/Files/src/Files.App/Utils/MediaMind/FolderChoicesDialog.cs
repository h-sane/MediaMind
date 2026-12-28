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
		// Before a scan.
		Scan,
		// Before a watch starts: a folder can be left out of it too.
		Watch,
		// A watched folder's choice, changed later.
		WatchSettings,
		// Who's who, any time after a scan.
		Ignore,
	}

	// What MediaMind does with a folder inside a scanned or watched one.
	public enum FolderLevel
	{
		// Faces and duplicates.
		Full,
		DuplicatesOnly,
		// What is known stays; new files are left alone.
		NotWatched,
		Ignored,
	}

	// What MediaMind looks for in each folder inside a folder, and which are watched (engine:
	// core/ignored_folders.py). Scan for People, Watch, Settings, Who's who and the right-click menu
	// all ask through this one window. Nothing changes until its main button is pressed.
	internal static class FolderChoicesDialog
	{
		// More or less of some folders counts than before: what an open page shows of them is out of date.
		public static event EventHandler? FoldersChanged;

		// Null: cancelled, nothing changed and nothing should start. Otherwise what was changed;
		// a scan of a folder without folders inside has nothing to ask and answers at once. Before a
		// watch it always asks what to look for (`Faces` of the result).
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
			if (starting && loading.IsCompletedSuccessfully && NothingToAsk(loading.Result, purpose))
				return new(0, 0) { Faces = loading.Result.DuplicatesOnlyBy is null };

			var root = MainWindow.Instance.Content.XamlRoot;
			var view = new FolderChoicesView(watching, root.Size.Height, asksWhole: purpose == FolderChoicesFor.Watch);
			view.ShowWaiting(Strings.MediaMind_FolderChoicesReading.GetLocalizedResource());
			FolderChoices? choices = null;
			var askedAbout = string.Empty; // the folder to bring back, when that is the question
			var result = await RunAsync(
				string.Format(purpose switch
				{
					FolderChoicesFor.Scan or FolderChoicesFor.Watch => Strings.MediaMind_FolderChoicesScanTitle.GetLocalizedResource(),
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
						askedAbout = ignoredBy;
						AskToRestore(dialog, view, ignoredBy, purpose);
						return null;
					}
					// A watch there is a watch for copies; the other two are about its faces.
					if (choices.DuplicatesOnlyBy is { } noFaces && !watching)
					{
						askedAbout = noFaces;
						AskForFaces(dialog, view, noFaces, purpose);
						return null;
					}
					if (choices.Folders.Count == 0 && (purpose != FolderChoicesFor.Watch || NothingToAsk(choices, purpose)))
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
				() => [askedAbout.Length > 0 ? Restore(askedAbout) : view.Changes(path)]);
			// Before a scan or a watch, that one looks for what is missing.
			if (purpose == FolderChoicesFor.WatchSettings && result?.Restored > 0)
				await ScanAgainAsync(path, watching: true);
			if (result is null || purpose != FolderChoicesFor.Watch)
				return result;
			// No longer ignored: now what to look for in it.
			if (askedAbout.Length > 0)
				return await ShowAsync(path, purpose) is { } then ? then with { Restored = then.Restored + result.Restored } : null;
			return result with { Faces = choices?.DuplicatesOnlyBy is null && !view.CopiesOnly };
		}

		// Right-click on folders: what MediaMind looks for in them, all alike. Returns null when cancelled.
		public static async Task<FolderChoicesResult?> ChooseAsync(IReadOnlyList<string> paths)
		{
			var folders = paths.Select(MediaMindPaths.Canonical).ToList();
			var name = WatchedFolders.FolderName(folders[0]);
			string Named(string one, string many)
				=> folders.Count == 1 ? string.Format(one.GetLocalizedResource(), name) : Counts.Format(many.GetLocalizedResource(), folders.Count);

			var view = new FolderChoicesView(false, MainWindow.Instance.Content.XamlRoot.Size.Height);
			view.ShowWaiting(Strings.MediaMind_FolderChoicesReading.GetLocalizedResource());
			var now = new List<FolderLevel>();
			string? ignoredAbove = null;
			var result = await RunAsync(
				Named(Strings.MediaMind_FolderLevelTitle, Strings.MediaMind_FolderLevelsTitle),
				view,
				Strings.Save.GetLocalizedResource(),
				async dialog =>
				{
					var api = await ApiAsync();
					var status = await Task.WhenAll(folders.Select(f => api.Libraries.WatchStatusAsync(f)));
					string? Above(string? holder, string folder)
						=> holder is null || holder.TrimEnd('\\').Equals(folder.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase) ? null : holder;
					if ((ignoredAbove = Above(status[0].IgnoredBy, status[0].Path)) is not null)
					{
						AskToRestore(dialog, view, ignoredAbove, FolderChoicesFor.Ignore);
						return null;
					}
					now.AddRange(status.Select(s => s.IgnoredBy is not null ? FolderLevel.Ignored
						: s.DuplicatesOnlyBy is not null ? FolderLevel.DuplicatesOnly
						: FolderLevel.Full));
					var above = Above(status[0].DuplicatesOnlyBy, status[0].Path);
					// Folders that count in full: whoever asks wants less of them.
					var first = now.Distinct().Count() == 1 && now[0] != FolderLevel.Full ? now[0] : FolderLevel.Ignored;
					view.ShowOne(first, above is null ? null : WatchedFolders.FolderName(above));
					return null;
				},
				() => ignoredAbove is not null ? [Restore(ignoredAbove)]
					: folders.Where((_, i) => now[i] != view.One).Select(f => view.One switch
					{
						FolderLevel.Full => Restore(f),
						FolderLevel.DuplicatesOnly => new FolderChoicesBody(f, [], [string.Empty], [], [], []),
						_ => new FolderChoicesBody(f, [string.Empty], [], [], [], []),
					}).ToList(),
				done => (ignoredAbove is not null ? string.Format(Strings.MediaMind_FolderIsBackTitle.GetLocalizedResource(), WatchedFolders.FolderName(ignoredAbove))
						: view.One switch
						{
							FolderLevel.Full => Named(Strings.MediaMind_FolderIsFullTitle, Strings.MediaMind_FoldersAreFullTitle),
							FolderLevel.DuplicatesOnly => Named(Strings.MediaMind_FolderIsDuplicatesOnlyTitle, Strings.MediaMind_FoldersAreDuplicatesOnlyTitle),
							_ => Named(Strings.MediaMind_FolderIsIgnoredTitle, Strings.MediaMind_FoldersIgnoredTitle),
						},
					Describe(done)));
			if (result?.Restored > 0)
				foreach (var folder in ignoredAbove is not null ? [ignoredAbove] : folders)
					await ScanAgainAsync(folder);
			return result;
		}

		// What a saved choice did, in sentences.
		public static string Describe(FolderChoicesResult done)
			=> done.Waiting ? Strings.MediaMind_FoldersSavedWaiting.GetLocalizedResource() : string.Join(" ", new[]
			{
				done.Ignored > 0 ? Counts.Format(Strings.MediaMind_FoldersSavedRemoved.GetLocalizedResource(), done.Removed) : string.Empty,
				done.DuplicatesOnly > 0 ? Counts.Format(Strings.MediaMind_FoldersSavedFacesRemoved.GetLocalizedResource(), done.FacesRemoved) : string.Empty,
				done.Returned > 0 ? Counts.Format(Strings.MediaMind_FoldersSavedReturned.GetLocalizedResource(), done.Returned) : string.Empty,
				done.Restored > 0 ? Strings.MediaMind_FoldersSavedScan.GetLocalizedResource() : string.Empty,
			}.Where(t => t.Length > 0));

		// A folder that came back: its files are known, and a scan finds their faces again. `watching`:
		// new files in folders left out of the watch stay alone.
		public static async Task ScanAgainAsync(string path, bool watching = false)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			var (libraryId, _) = await MediaMindLibraryLookup.FindAsync(engine, path);
			if (libraryId.Length == 0 || engine.Api is null)
				return;
			try
			{
				await engine.Api.Scans.StartAsync(libraryId, "faces", withDuplicates: true, watching: watching);
			}
			// Being scanned already, or no face model yet: the folder is back either way.
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: no scan started for a folder that is no longer ignored");
			}
		}

		private static bool NothingToAsk(FolderChoices choices, FolderChoicesFor purpose)
			=> choices.IgnoredBy is null && choices.Folders.Count == 0 && choices.DuplicatesOnlyBy is null == (purpose == FolderChoicesFor.Scan);

		private static FolderChoicesBody Restore(string folder)
			=> new(folder, [], [], [string.Empty], [], []);

		// A folder kept for duplicates only is asked to be scanned for people, or its people are opened.
		private static void AskForFaces(ContentDialog dialog, FolderChoicesView view, string folder, FolderChoicesFor purpose)
		{
			dialog.Title = string.Format(Strings.MediaMind_FolderIsDuplicatesOnlyTitle.GetLocalizedResource(), WatchedFolders.FolderName(folder));
			view.ShowText(Strings.MediaMind_FolderIsDuplicatesOnlyBody.GetLocalizedResource());
			var scanning = purpose == FolderChoicesFor.Scan;
			dialog.PrimaryButtonText = Strings.MediaMind_FindFacesToo.GetLocalizedResource();
			dialog.SecondaryButtonText = scanning ? Strings.MediaMind_ScanDuplicatesOnly.GetLocalizedResource() : string.Empty;
		}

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
			// Go on with everything as it is.
			dialog.SecondaryButtonClick += (_, args) =>
			{
				if (saving)
					args.Cancel = true;
				else
					result = new(0, 0);
			};
			dialog.PrimaryButtonClick += async (_, args) =>
			{
				args.Cancel = true;
				if (saving)
					return;
				saving = true;
				dialog.IsPrimaryButtonEnabled = dialog.IsSecondaryButtonEnabled = false;
				view.ShowWaiting(Strings.MediaMind_FolderChoicesSaving.GetLocalizedResource());
				try
				{
					var api = await ApiAsync();
					var total = new FolderChoicesResult(0, 0);
					foreach (var body in changes())
					{
						if (body.Ignore.Count + body.DuplicatesOnly.Count + body.Restore.Count + body.Unwatch.Count + body.Watch.Count > 0)
							total += await api.Libraries.SetFolderChoicesAsync(body);
					}
					result = total;
					saving = false;
					WatchedFolders.RaiseChanged();
					if (total.ChangedWhatIsKnown)
						FoldersChanged?.Invoke(null, EventArgs.Empty);
					if (doneText is null || !total.ChangedWhatIsKnown)
					{
						dialog.Hide();
						return;
					}
					var (doneTitle, text) = doneText(total);
					dialog.Title = doneTitle;
					view.ShowText(text);
					dialog.PrimaryButtonText = dialog.SecondaryButtonText = string.Empty;
					dialog.CloseButtonText = Strings.Close.GetLocalizedResource();
				}
				catch (Exception ex)
				{
					App.Logger.LogWarning(ex, "MediaMind: the folder choice was not saved");
					saving = false;
					view.ShowError(ex.Message);
					dialog.IsPrimaryButtonEnabled = dialog.IsSecondaryButtonEnabled = true;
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
