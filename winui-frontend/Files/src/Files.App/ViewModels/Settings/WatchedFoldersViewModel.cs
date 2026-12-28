// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;

namespace Files.App.ViewModels.Settings
{
	// MediaMind Phase 5 (BLOCK5_UI_BLUEPRINT.md §4, ADR-0009): the watched folders. Only folders
	// the user chose to watch are listed (docs/WATCHDOG_PLAN.md D1); a scanned folder is not
	// watched until the user says so. Also one-tap watch of auto-detected inbox folders
	// (/fs/discovery/*). The bootstrap-from-folders onboarding wizard is launched from here.
	public sealed partial class WatchedFoldersViewModel : ObservableObject
	{
		private readonly IMediaMindEngineService engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
		private readonly ILogger logger = Ioc.Default.GetRequiredService<ILogger<App>>();

		public ObservableCollection<WatchedFolderItem> WatchedFolders { get; } = [];

		public ObservableCollection<DiscoverySuggestionItem> Suggestions { get; } = [];

		private string watchingSummary = string.Empty;
		public string WatchingSummary
		{
			get => watchingSummary;
			private set => SetProperty(ref watchingSummary, value);
		}

		// A failed add or stop says so on the page, not only in the log.
		private string errorText = string.Empty;
		public string ErrorText
		{
			get => errorText;
			private set
			{
				if (SetProperty(ref errorText, value))
					OnPropertyChanged(nameof(HasError));
			}
		}

		public bool HasError
		{
			get => ErrorText.Length > 0;
			set
			{
				if (!value)
					ErrorText = string.Empty;
			}
		}

		private bool hasSuggestions;
		public bool HasSuggestions
		{
			get => hasSuggestions;
			private set => SetProperty(ref hasSuggestions, value);
		}

		private bool hasWatchedFolders;
		public bool HasWatchedFolders
		{
			get => hasWatchedFolders;
			private set => SetProperty(ref hasWatchedFolders, value);
		}

		public WatchedFoldersViewModel()
		{
			_ = LoadAsync();
			_ = LoadStartAtSignInAsync();
		}

		public async Task LoadAsync()
		{
			var api = await GetApiAsync();
			if (api is null)
				return;

			try
			{
				var libraries = await api.Libraries.ListAsync();
				var autoFile = (await api.Teach.AutoFileLibrariesAsync()).LibraryIds.ToHashSet();
				WatchedFolders.Clear();
				foreach (var library in libraries.Where(l => l.Watched))
					WatchedFolders.Add(new WatchedFolderItem(library.Id, library.Name, library.Path, autoFile.Contains(library.Id), library.WatchFaces, library.Role));
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed to list watched folders.");
			}

			try
			{
				var suggestions = await api.Fs.Discovery.SuggestionsAsync();
				Suggestions.Clear();
				foreach (var suggestion in suggestions)
					Suggestions.Add(new DiscoverySuggestionItem(suggestion.Folder, suggestion.MediaCount));
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed to load folder discovery suggestions.");
			}

			UpdateDerived();
		}

		public async Task AddFolderAsync()
		{
			if (!Utils.MediaMind.FolderPicker.Pick(out var folderPath)
				|| await Utils.MediaMind.FolderChoicesDialog.ShowAsync(folderPath, Utils.MediaMind.FolderChoicesFor.Watch) is not { } chosen)
				return;

			try
			{
				await Utils.MediaMind.WatchedFolders.StartAsync(Utils.MediaMind.MediaMindPaths.Canonical(folderPath), chosen.Faces);
				await LoadAsync();
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed to add watched folder {FolderPath}.", folderPath);
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_WatchFailed.GetLocalizedResource(), Utils.MediaMind.WatchedFolders.FolderName(folderPath), ex.Message);
			}
		}

		public async Task StopWatchingAsync(WatchedFolderItem item)
		{
			try
			{
				await Utils.MediaMind.WatchedFolders.SetAsync(item.Path, false);
				WatchedFolders.Remove(item);
				UpdateDerived();
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed to stop watching folder {LibraryId}.", item.LibraryId);
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_WatchStopFailed.GetLocalizedResource(), item.Name, ex.Message);
			}
		}

		public async Task WatchSuggestionAsync(DiscoverySuggestionItem item)
		{
			var api = await GetApiAsync();
			if (api is null || await Utils.MediaMind.FolderChoicesDialog.ShowAsync(item.Folder, Utils.MediaMind.FolderChoicesFor.Watch) is not { } chosen)
				return;

			try
			{
				await api.Fs.Discovery.RegisterAsync(item.Folder);
				await Utils.MediaMind.WatchedFolders.StartAsync(item.Folder, chosen.Faces);
				Suggestions.Remove(item);
				_ = LoadAsync();
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed to watch suggested folder {Folder}.", item.Folder);
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_WatchFailed.GetLocalizedResource(), item.LeafName, ex.Message);
			}
		}

		public async Task DismissSuggestionAsync(DiscoverySuggestionItem item)
		{
			var api = await GetApiAsync();
			if (api is null)
				return;

			try
			{
				await api.Fs.Discovery.DismissAsync(item.Folder);
				Suggestions.Remove(item);
				UpdateDerived();
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed to dismiss suggested folder {Folder}.", item.Folder);
			}
		}

		private void UpdateDerived()
		{
			HasWatchedFolders = WatchedFolders.Count > 0;
			HasSuggestions = Suggestions.Count > 0;
			WatchingSummary = WatchedFolders.Count == 1
				? Strings.MediaMind_WatchingOne.GetLocalizedResource()
				: Utils.MediaMind.Counts.Format(Strings.MediaMind_WatchingMany.GetLocalizedResource(), WatchedFolders.Count);
		}

		private async Task<MediaMindApiClient?> GetApiAsync()
			=> await engine.EnsureStartedAsync(CancellationToken.None) ? engine.Api : null;
	}

	public sealed partial class WatchedFolderItem(string libraryId, string name, string path, bool autoFile = false, bool faces = false, string? role = null) : ObservableObject
	{
		public string LibraryId { get; } = libraryId;

		public string Name { get; } = name;

		public string Path { get; } = path;

		// Off: new files here are only checked for copies; no faces are found, sorted or filed.
		// Flips back if the engine refuses.
		private bool faces = faces;
		public bool Faces
		{
			get => faces;
			set
			{
				if (SetProperty(ref faces, value))
					_ = SaveFacesAsync(value);
			}
		}

		// What kind of folder this is: 0 not said, 1 a source (new pictures arrive here and go out to
		// people's folders), 2 a destination (people's folders are here). Choosing either turns
		// "Look for faces" on, so new files are matched as they arrive. Flips back if the engine refuses.
		private int kindIndex = role switch { "inbox" => 1, "people" => 2, _ => 0 };
		public int KindIndex
		{
			get => kindIndex;
			set
			{
				if (value < 0 || value == kindIndex)
					return;
				var before = kindIndex;
				if (SetProperty(ref kindIndex, value))
					_ = SaveKindAsync(value, before);
			}
		}

		private async Task SaveKindAsync(int index, int before)
		{
			var newRole = index switch { 1 => "inbox", 2 => "people", _ => (string?)null };
			try
			{
				if (newRole is null)
				{
					var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
					if (engine.Api is null)
						throw new InvalidOperationException();
					await engine.Api.Teach.SetRoleAsync(LibraryId, null);
					return;
				}
				var status = await Utils.MediaMind.WatchedFolders.SetAsync(Path, true, null, newRole);
				MainWindow.Instance.DispatcherQueue.TryEnqueue(() =>
				{
					faces = status.Faces;
					OnPropertyChanged(nameof(Faces));
				});
			}
			catch (Exception)
			{
				MainWindow.Instance.DispatcherQueue.TryEnqueue(() =>
				{
					kindIndex = before;
					OnPropertyChanged(nameof(KindIndex));
				});
			}
		}

		private async Task SaveFacesAsync(bool on)
		{
			try
			{
				await Utils.MediaMind.WatchedFolders.SetAsync(Path, true, on);
			}
			catch (Exception)
			{
				faces = !on;
				MainWindow.Instance.DispatcherQueue.TryEnqueue(() => OnPropertyChanged(nameof(Faces)));
			}
		}

		// New pictures of named people move into their folders by themselves (the engine's
		// placement rules; group pictures wait in Who's who). Flips back if the engine refuses.
		private bool autoFile = autoFile;
		public bool AutoFile
		{
			get => autoFile;
			set
			{
				if (SetProperty(ref autoFile, value))
					_ = SaveAutoFileAsync(value);
			}
		}

		private async Task SaveAutoFileAsync(bool on)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					throw new InvalidOperationException();
				await engine.Api.Teach.SetAutoFileAsync(LibraryId, on);
			}
			catch (Exception)
			{
				autoFile = !on;
				MainWindow.Instance.DispatcherQueue.TryEnqueue(() => OnPropertyChanged(nameof(AutoFile)));
			}
		}
	}

	public sealed partial class DiscoverySuggestionItem(string folder, int mediaCount) : ObservableObject
	{
		public string Folder { get; } = folder;

		public string LeafName { get; } = System.IO.Path.GetFileName(folder.TrimEnd('\\', '/')) is { Length: > 0 } leaf ? leaf : folder;

		public string MediaCountText { get; } = Utils.MediaMind.Counts.Format(Strings.MediaMind_MediaFilesCount.GetLocalizedResource(), mediaCount);
	}
}
