// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;
using System.Collections.Specialized;
using Windows.Storage;

namespace Files.App.ViewModels.People
{
	// MediaMind: the People page (docs/PEOPLE_VIEW_V2_DESIGN.md) — every scanned
	// library at once, in two modes: Faces (a flat grid of everyone, the default) and
	// Folders (people grouped by the folders they came from, with in-page drilling).
	// Pins and collections are layered on top in both. Everything here is a view over
	// the engine's /people-view/overview; nothing moves a file on disk.
	public sealed partial class PeopleHomePageViewModel : ObservableObject, IDisposable
	{
		private const string ModeSettingKey = "MediaMindPeopleFoldersMode";

		private PeopleOverview? overview;
		private Dictionary<string, PeopleEntry> entriesById = [];
		private Dictionary<string, PeopleNode> nodesById = [];
		private readonly List<string> navStack = [];
		private int refreshVersion;

		// Persons already checked by the background sweep this run (shared across page visits).
		private static readonly HashSet<string> verifiedKeys = [];
		private readonly CancellationTokenSource sweepCts = new();
		private bool sweepStarted;

		public ObservableCollection<PeopleTileViewModel> MainPeople { get; } = [];


		public ObservableCollection<PeopleTileViewModel> PinnedPeople { get; } = [];

		public ObservableCollection<FolderCardViewModel> PinnedFolders { get; } = [];

		public ObservableCollection<FolderCardViewModel> FolderCards { get; } = [];

		public ObservableCollection<CollectionChipViewModel> Collections { get; } = [];

		public ObservableCollection<BreadcrumbItemViewModel> Breadcrumb { get; } = [];

		// People the user removed; kept so they can be restored from the toolbar.
		public ObservableCollection<PeopleTileViewModel> HiddenPeople { get; } = [];

		public Visibility HiddenVisibility => HiddenPeople.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string HiddenLabel => Utils.MediaMind.Counts.Format("MediaMind_PeopleHiddenButton".GetLocalizedResource(), HiddenPeople.Count);

		private PersonDetailViewModel? detail;
		public PersonDetailViewModel? Detail
		{
			get => detail;
			private set
			{
				if (SetProperty(ref detail, value))
					OnPropertyChanged(nameof(DetailVisibility));
			}
		}

		public Visibility DetailVisibility => Detail is null ? Visibility.Collapsed : Visibility.Visible;

		public void OpenDetail(PeopleTileViewModel tile)
			=> ShowDetail(new PersonDetailViewModel(tile));

		// Several people at once: the files with any of them, or with all of them together.
		public void OpenGroup(IReadOnlyList<PeopleTileViewModel> tiles)
		{
			if (tiles.Count == 1)
				OpenDetail(tiles[0]);
			else if (tiles.Count > 1)
				ShowDetail(new PersonDetailViewModel(tiles));
		}

		public void CloseDetail()
			=> ShowDetail(null);

		private void ShowDetail(PersonDetailViewModel? fresh)
		{
			Detail?.Dispose();
			Detail = fresh;
		}

		// ---- picking several people ---------------------------------------------

		private bool isSelecting;
		public bool IsSelecting
		{
			get => isSelecting;
			set
			{
				if (!SetProperty(ref isSelecting, value))
					return;
				if (!value)
					SelectedCount = 0;
				OnPropertyChanged(nameof(SelectBarVisibility));
			}
		}

		private int selectedCount;
		public int SelectedCount
		{
			get => selectedCount;
			set
			{
				if (SetProperty(ref selectedCount, value))
				{
					OnPropertyChanged(nameof(SelectedText));
					OnPropertyChanged(nameof(CanShowSelected));
				}
			}
		}

		public string SelectedText => Utils.MediaMind.Counts.Format("MediaMind_PeopleSelectedCount".GetLocalizedResource(), SelectedCount);

		public bool CanShowSelected => SelectedCount > 0;

		public Visibility SelectBarVisibility => IsSelecting ? Visibility.Visible : Visibility.Collapsed;

		// ---- tags -----------------------------------------------------------------

		// The tags in use, most common first: the person's own (family, friends) and the folders
		// they live in (a group's folder name). Clicking one searches for it.
		public ObservableCollection<string> TagChips { get; } = [];

		public Visibility TagChipsVisibility => TagChips.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		private bool isFoldersMode;
		public bool IsFoldersMode
		{
			get => isFoldersMode;
			set
			{
				if (!SetProperty(ref isFoldersMode, value))
					return;

				SaveMode(value);
				Rebuild();
			}
		}

		private string searchText = string.Empty;
		public string SearchText
		{
			get => searchText;
			set
			{
				if (SetProperty(ref searchText, value))
					Rebuild();
			}
		}

		private bool showOnlyUnnamed;
		public bool ShowOnlyUnnamed
		{
			get => showOnlyUnnamed;
			set
			{
				if (SetProperty(ref showOnlyUnnamed, value))
					Rebuild();
			}
		}

		private bool isLoading = true;
		public bool IsLoading
		{
			get => isLoading;
			private set
			{
				if (SetProperty(ref isLoading, value))
					RaiseVisibility();
			}
		}

		private string? errorText;
		public string? ErrorText
		{
			get => errorText;
			private set
			{
				if (SetProperty(ref errorText, value))
					OnPropertyChanged(nameof(ErrorVisibility));
			}
		}

		public Visibility ErrorVisibility => ErrorText is null ? Visibility.Collapsed : Visibility.Visible;

		public Visibility LoadingVisibility => IsLoading ? Visibility.Visible : Visibility.Collapsed;

		public Visibility EmptyVisibility => !IsLoading && ErrorText is null && (overview?.Entries.Count ?? 0) == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility FacesOnlyVisibility => IsFoldersMode ? Visibility.Collapsed : Visibility.Visible;

		public Visibility FoldersOnlyVisibility => IsFoldersMode ? Visibility.Visible : Visibility.Collapsed;

		public Visibility PinnedVisibility => PinnedPeople.Count + PinnedFolders.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility PinnedPeopleVisibility => PinnedPeople.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility PinnedFoldersVisibility => PinnedFolders.Count > 0 ? Visibility.Visible : Visibility.Collapsed;


		public Visibility FolderCardsVisibility => IsFoldersMode && FolderCards.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility CollectionChipsVisibility => Collections.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		// ---- the folder being browsed (Folders mode) ------------------------------

		// A real folder on the drive, not a collection: its files can be listed by name.
		private PeopleNode? CurrentFolder
			=> IsFoldersMode && navStack.Count > 0 && nodesById.TryGetValue(navStack[^1], out var node)
				&& node.Kind == "group" && !string.IsNullOrEmpty(node.Path) ? node : null;

		public Visibility FolderFilesVisibility => CurrentFolder is null ? Visibility.Collapsed : Visibility.Visible;

		public string FolderFilesBelowText
			=> CurrentFolder?.Files is int files
				? Utils.MediaMind.Counts.Format("MediaMind_PeopleFolderFilesBelow".GetLocalizedResource(), files)
				: "MediaMind_FolderPartBelow".GetLocalizedResource();

		// Opens the folder's files in the same pop-up a person uses: right here, or everything inside.
		public void OpenFolderFiles(bool below)
		{
			if (CurrentFolder is { } node)
				ShowDetail(new PersonDetailViewModel(node.Path, node.Name, below));
		}

		public IReadOnlyList<CollectionChipViewModel> CollectionList => Collections;

		// True while browsing inside a collection, where a folder card can be sent back to its automatic place.
		public bool ViewingCollection => navStack.Count > 0 && nodesById.TryGetValue(navStack[0], out var root) && root.Kind == "collection";

		public PeopleHomePageViewModel()
		{
			isFoldersMode = LoadMode();
			App.PeopleManager.DataChanged += PeopleManager_DataChanged;
			_ = RefreshAsync();
		}

		// A completed scan (PeopleManager.RefreshAsync, triggered by JobUpdated) must
		// show up live. DataChanged fires from the engine's background callback.
		private async void PeopleManager_DataChanged(object? sender, NotifyCollectionChangedEventArgs e)
			=> await RefreshAsync();

		public async Task RefreshAsync()
		{
			var version = Interlocked.Increment(ref refreshVersion);
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
				{
					await OnUiAsync(() => Fail());
					return;
				}

				var fresh = await engine.Api.PeopleView.OverviewAsync();
				if (version != refreshVersion)
					return; // a newer refresh is already on its way

				await OnUiAsync(() =>
				{
					overview = fresh;
					entriesById = fresh.Entries.ToDictionary(e => e.Id);
					nodesById = [];
					foreach (var root in fresh.Tree)
						IndexNode(root);

					ErrorText = null;
					IsLoading = false;
					Rebuild();
				});

				StartSweep();
			}
			// Cause and effect: a failed load says so on the page instead of leaving it blank.
			catch (Exception)
			{
				await OnUiAsync(() => Fail());
			}
		}

		// After the page is up, the engine checks everyone in small batches: a "person"
		// none of whose faces can be shown is a recognition mistake and leaves the page,
		// so no card is left without a face. Best-effort — the per-card check still runs.
		private void StartSweep()
		{
			if (sweepStarted)
				return;

			sweepStarted = true;
			_ = Task.Run(async () =>
			{
				try
				{
					var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
					var activity = Ioc.Default.GetRequiredService<Files.App.ViewModels.UserControls.MediaMind.ScanActivityViewModel>();
					while (!sweepCts.IsCancellationRequested && engine.Api is { } api)
					{
						// A scan is using the CPU and the drive: the sweep waits until it is done.
						if (activity.IsBusy)
						{
							await Task.Delay(TimeSpan.FromSeconds(5), sweepCts.Token);
							continue;
						}

						var batch = (overview?.Entries ?? [])
							.SelectMany(e => e.Keys)
							.Where(k => !verifiedKeys.Contains(k))
							.Take(20)
							.ToList();
						if (batch.Count == 0)
							break;

						var result = await api.PeopleView.VerifyAsync(batch, sweepCts.Token);
						foreach (var key in batch)
							verifiedKeys.Add(key);

						if (result.Unusable.Count > 0)
							await RefreshAsync();
					}
				}
				catch (Exception)
				{
				}
			});
		}

		private void Fail()
		{
			IsLoading = false;
			ErrorText = "MediaMind_PeopleActionFailed".GetLocalizedResource();
			RaiseVisibility();
		}

		private static Task OnUiAsync(Action action)
			=> MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(action);

		private void IndexNode(PeopleNode node)
		{
			nodesById[node.Id] = node;
			foreach (var child in node.Subgroups)
				IndexNode(child);
		}

		// ---- mode / navigation ------------------------------------------------

		public void OpenNode(string nodeId)
		{
			if (!nodesById.ContainsKey(nodeId))
				return;

			navStack.Add(nodeId);
			IsFoldersMode = true; // no-op when already there, rebuilds otherwise
			Rebuild();
		}

		public void OpenCollection(string collectionId)
		{
			navStack.Clear();
			OpenNode(collectionId);
		}

		public void NavigateTo(string? nodeId)
		{
			if (nodeId is null)
				navStack.Clear();
			else
			{
				var index = navStack.IndexOf(nodeId);
				if (index >= 0)
					navStack.RemoveRange(index + 1, navStack.Count - index - 1);
			}

			Rebuild();
		}

		// ---- building the visible lists ---------------------------------------

		private void Rebuild()
		{
			if (overview is null)
			{
				RaiseVisibility();
				return;
			}

			// A refresh can remove the node being viewed (e.g. its last person moved
			// into a collection): fall back to the nearest surviving ancestor.
			while (navStack.Count > 0 && !nodesById.ContainsKey(navStack[^1]))
				navStack.RemoveAt(navStack.Count - 1);

			BuildCollections();
			BuildTags();
			BuildPinned();
			BuildHidden();
			BuildBreadcrumb();

			var main = new List<PeopleTileViewModel>();
			var cards = new List<FolderCardViewModel>();

			if (IsFoldersMode)
			{
				var current = navStack.Count > 0 ? nodesById[navStack[^1]] : null;
				var subgroups = current?.Subgroups ?? overview.Tree;
				foreach (var node in subgroups)
					cards.Add(new FolderCardViewModel(node, entriesById));

				foreach (var id in current?.PersonIds ?? [])
					if (entriesById.TryGetValue(id, out var entry) && Matches(entry))
						main.Add(Track(new PeopleTileViewModel(entry)));
			}
			else
			{
				foreach (var entry in Ordered(overview.Entries.Where(Matches)))
					main.Add(Track(new PeopleTileViewModel(entry)));
			}

			Show(MainPeople, main);
			BuildQuestion();
			Show(FolderCards, cards);

			RaiseVisibility();
		}

		// A search finds a person by name, by one of their tags, or by a folder they live in, so
		// a group's name shows all its members. Case and accents are ignored ("Zoe" finds "Zoë").
		private bool Matches(PeopleEntry entry)
		{
			if (ShowOnlyUnnamed && entry.Name is not null)
				return false;

			var typed = SearchText.Trim();
			if (typed.Length == 0)
				return true;

			return Has(entry.Name ?? entry.AutoLabel, typed)
				|| (entry.Tags ?? []).Any(t => Has(t, typed))
				|| (entry.FolderTags ?? []).Any(t => Has(t, typed));
		}

		private static bool Has(string text, string typed)
			=> System.Globalization.CultureInfo.CurrentCulture.CompareInfo.IndexOf(text, typed,
				System.Globalization.CompareOptions.IgnoreCase | System.Globalization.CompareOptions.IgnoreNonSpace) >= 0;

		private void BuildTags()
		{
			var counts = new Dictionary<string, int>(StringComparer.CurrentCultureIgnoreCase);
			foreach (var entry in overview!.Entries)
				foreach (var tag in (entry.Tags ?? []).Concat(entry.FolderTags ?? []).Distinct(StringComparer.CurrentCultureIgnoreCase))
					counts[tag] = counts.GetValueOrDefault(tag) + 1;

			// A folder tag only one person has is just their own folder: not worth a chip.
			var own = overview.Entries.SelectMany(e => e.Tags ?? []).ToHashSet(StringComparer.CurrentCultureIgnoreCase);
			var chips = counts
				.Where(kv => kv.Value > 1 || own.Contains(kv.Key))
				.OrderByDescending(kv => kv.Value)
				.ThenBy(kv => kv.Key, StringComparer.CurrentCultureIgnoreCase)
				.Take(16)
				.Select(kv => kv.Key)
				.ToList();
			if (!chips.SequenceEqual(TagChips))
			{
				TagChips.Clear();
				foreach (var chip in chips)
					TagChips.Add(chip);
			}
			OnPropertyChanged(nameof(TagChipsVisibility));
		}

		// Pinned first, then named before unnamed, then the most-photographed first — so a
		// one-photo background face sinks below the people who matter.
		private static IEnumerable<PeopleEntry> Ordered(IEnumerable<PeopleEntry> entries)
			=> entries
				.OrderBy(e => e.Pinned ? 0 : 1)
				.ThenBy(e => e.Name is null ? 1 : 0)
				.ThenByDescending(e => e.Files ?? e.MediaCount);

		private void BuildCollections()
		{
			Collections.SyncTo(overview!.Collections
				.Select(c => new CollectionChipViewModel(c, nodesById.TryGetValue(c.Id, out var node) ? node.TotalPersons : 0))
				.ToList(), c => c.Id, (old, fresh) => old.Text == fresh.Text);
		}

		private PeopleTileViewModel Track(PeopleTileViewModel tile)
		{
			tile.Unusable += OnTileUnusable;
			return tile;
		}

		// The engine could not crop any face of this "person": a recognition mistake,
		// already recorded by the engine, so the card just leaves every list it is in.
		private void OnTileUnusable(PeopleTileViewModel tile)
		{
			foreach (var list in new[] { MainPeople, PinnedPeople })
				foreach (var match in list.Where(t => t.Entry.Id == tile.Entry.Id).ToList())
					list.Remove(match);

			RaiseQuestion();
			OnPropertyChanged(nameof(PinnedVisibility));
			OnPropertyChanged(nameof(PinnedPeopleVisibility));
		}

		private void BuildHidden()
		{
			Show(HiddenPeople, (overview!.Hidden ?? []).Select(e => new PeopleTileViewModel(e)).ToList());

			OnPropertyChanged(nameof(HiddenVisibility));
			OnPropertyChanged(nameof(HiddenLabel));
		}

		private void BuildPinned()
		{
			var people = new List<PeopleTileViewModel>();
			var folders = new List<FolderCardViewModel>();
			foreach (var pin in overview!.Pins)
			{
				if (pin.Kind == "person" && pin.Available && pin.RefId is not null && entriesById.TryGetValue(pin.RefId, out var entry))
					people.Add(Track(new PeopleTileViewModel(entry) { IsPinned = true }));
				else if (pin.Available && pin.RefId is not null && nodesById.TryGetValue(pin.RefId, out var node))
					folders.Add(new FolderCardViewModel(node, entriesById) { IsPinned = true });
				else
					folders.Add(new FolderCardViewModel(pin));
			}
			Show(PinnedPeople, people);
			Show(PinnedFolders, folders);
		}

		private static void Show(ObservableCollection<PeopleTileViewModel> list, List<PeopleTileViewModel> fresh)
			=> list.SyncTo(fresh, t => t.Entry.Id, (old, now) => old.SameAs(now));

		private static void Show(ObservableCollection<FolderCardViewModel> list, List<FolderCardViewModel> fresh)
			=> list.SyncTo(fresh, c => c.Key, (old, now) => old.SameAs(now));

		private void BuildBreadcrumb()
		{
			var crumbs = new List<BreadcrumbItemViewModel> { new(null, "People") };
			foreach (var id in navStack)
				if (nodesById.TryGetValue(id, out var node))
					crumbs.Add(new BreadcrumbItemViewModel(node.Id, node.Name));
			Breadcrumb.SyncTo(crumbs, c => c.NodeId ?? string.Empty, (old, fresh) => old.Text == fresh.Text);
		}

		private void RaiseVisibility()
		{
			OnPropertyChanged(nameof(LoadingVisibility));
			OnPropertyChanged(nameof(EmptyVisibility));
			OnPropertyChanged(nameof(FacesOnlyVisibility));
			OnPropertyChanged(nameof(FoldersOnlyVisibility));
			OnPropertyChanged(nameof(PinnedVisibility));
			OnPropertyChanged(nameof(PinnedPeopleVisibility));
			OnPropertyChanged(nameof(PinnedFoldersVisibility));
			RaiseQuestion();
			OnPropertyChanged(nameof(FolderCardsVisibility));
			OnPropertyChanged(nameof(CollectionChipsVisibility));
			OnPropertyChanged(nameof(FolderFilesVisibility));
			OnPropertyChanged(nameof(FolderFilesBelowText));
		}

		// ---- actions (each ends in a refresh so the page shows the result) ------

		public Task TogglePinAsync(PeopleTileViewModel tile)
			=> TogglePinAsync(tile.IsPinned, tile.Keys, tile.Keys[0]);

		public Task TogglePinAsync(FolderCardViewModel card)
			=> TogglePinAsync(card.IsPinned, [card.Key], card.Key);

		private Task TogglePinAsync(bool isPinned, IReadOnlyList<string> allKeys, string pinKey)
			=> RunAsync(api => isPinned
				? api.PeopleView.UnpinAsync(allKeys)
				: api.PeopleView.PinAsync(pinKey));

		// "Remove person": ignored from now on, restorable from the Hidden button.
		public Task HideAsync(PeopleTileViewModel tile)
			=> RunAsync(api => api.PeopleView.HideAsync(tile.Keys));

		public Task UnhideAsync(PeopleTileViewModel tile)
			=> RunAsync(api => api.PeopleView.UnhideAsync(tile.Keys));

		// The other person a typed name refers to: same name, most-photographed first.
		public PeopleTileViewModel? FindMergeTarget(PeopleTileViewModel source, string name)
		{
			name = name.Trim();
			var match = overview?.Entries
				.Where(e => e.Id != source.Entry.Id && e.Name is not null && string.Equals(e.Name, name, StringComparison.CurrentCultureIgnoreCase))
				.OrderByDescending(e => e.MediaCount)
				.FirstOrDefault();
			return match is null ? null : new PeopleTileViewModel(match);
		}

		public IEnumerable<string> MergeNameChoices(PeopleTileViewModel source, string typed)
			=> (overview?.Entries ?? [])
				.Where(e => e.Id != source.Entry.Id && e.Name is not null && e.Name.Contains(typed.Trim(), StringComparison.CurrentCultureIgnoreCase))
				.Select(e => e.Name!)
				.Distinct(StringComparer.CurrentCultureIgnoreCase)
				.Order(StringComparer.CurrentCultureIgnoreCase);

		public Task MergeAsync(PeopleTileViewModel source, PeopleTileViewModel target)
			=> RunAsync(api => api.PeopleView.MergeAsync(source.Keys, target.Keys));

		public Task CreateCollectionAsync(string name)
			=> RunAsync(api => api.PeopleView.CreateCollectionAsync(name));

		public Task RenameCollectionAsync(string id, string name)
			=> RunAsync(api => api.PeopleView.RenameCollectionAsync(id, name));

		public Task DeleteCollectionAsync(string id)
			=> RunAsync(api => api.PeopleView.DeleteCollectionAsync(id));

		public Task MoveToCollectionAsync(string collectionId, IReadOnlyList<string> keys)
			=> RunAsync(api => api.PeopleView.AddToCollectionAsync(collectionId, keys));

		public Task RemoveFromCollectionAsync(IReadOnlyList<string> keys)
			=> RunAsync(api => api.PeopleView.RemoveFromCollectionsAsync(keys));

		public async Task NamedAsync(PeopleTileViewModel tile, string name)
		{
			if (await tile.NameAsync(name))
				await RefreshAsync();
		}

		private async Task RunAsync(Func<MediaMindApiClient, Task> action)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
				{
					await OnUiAsync(() => ErrorText = "MediaMind_PeopleActionFailed".GetLocalizedResource());
					return;
				}

				await action(engine.Api);
				await OnUiAsync(() => ErrorText = null);
			}
			catch (Exception)
			{
				await OnUiAsync(() => ErrorText = "MediaMind_PeopleActionFailed".GetLocalizedResource());
			}

			await RefreshAsync();
		}

		// ---- persisted view mode ---------------------------------------------

		private static bool LoadMode()
		{
			try
			{
				return ApplicationData.Current.LocalSettings.Values[ModeSettingKey] is true;
			}
			catch (Exception)
			{
				return false;
			}
		}

		private static void SaveMode(bool foldersMode)
		{
			try
			{
				ApplicationData.Current.LocalSettings.Values[ModeSettingKey] = foldersMode;
			}
			catch (Exception)
			{
			}
		}

		public void Dispose()
		{
			Detail?.Dispose();
			sweepCts.Cancel();
			App.PeopleManager.DataChanged -= PeopleManager_DataChanged;
		}
	}
}
