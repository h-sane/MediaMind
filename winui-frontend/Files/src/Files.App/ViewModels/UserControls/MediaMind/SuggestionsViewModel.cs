// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// The Suggestions page (docs/notes/suggestions.md): what still waits in each watched folder,
	// counted again by the engine on every read from what Who's who and Duplicates show
	// (GET /v1/notices), so it leaves the page by itself once nothing is left there. A folder has one
	// tile per kind of work; a tile opens its page in a new tab, and Ready to move can be done here
	// (SuggestionsViewModel.Move.cs). Shared by the page, the tray's window, the toolbar badge and
	// the tray icon's count.
	public sealed partial class SuggestionsViewModel : ObservableObject
	{
		// While the page shows, it reads again this often (a file moved or deleted in Explorer).
		private static readonly TimeSpan ShownRefresh = TimeSpan.FromSeconds(20);

		private readonly ILogger logger = Ioc.Default.GetRequiredService<ILogger<App>>();
		private readonly IMediaMindEngineService engine;

		private static DispatcherQueue? uiDispatcher;

		// The UI thread's queue, from the first view that shows Suggestions; the main window's before that.
		public static DispatcherQueue? UiDispatcher => uiDispatcher ?? MainWindow.Instance.DispatcherQueue;

		public static void UseDispatcher(DispatcherQueue? queue)
			=> uiDispatcher ??= queue;

		private static Task Ui(Action action)
			=> UiDispatcher.EnqueueOrInvokeAsync(action);

		public ObservableCollection<SuggestionFolderViewModel> Folders { get; } = [];

		public bool HasAnyItem => Folders.Count > 0;

		// The tiles, whatever the page is narrowed to.
		public int BadgeValue => Folders.Sum(f => f.Tiles.Count);

		private bool isLoading = true;
		public bool IsLoading
		{
			get => isLoading;
			private set
			{
				if (SetProperty(ref isLoading, value))
					RaiseStateChanged();
			}
		}

		private string loadError = string.Empty;
		public string LoadError
		{
			get => loadError;
			private set
			{
				if (SetProperty(ref loadError, value))
					RaiseStateChanged();
			}
		}

		// Folders the last read couldn't reach (a locked vault): said under the title.
		private int unreachable;
		public string UnreachableText => unreachable > 0 ? Counts.Format(Strings.MediaMindSugg_Unreachable.GetLocalizedResource(), unreachable) : string.Empty;

		public Visibility UnreachableVisibility => unreachable > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility LoadingVisibility => IsLoading && Folders.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility LoadErrorVisibility => LoadError.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility EmptyVisibility => !IsLoading && Folders.Count == 0 && LoadError.Length == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ContentVisibility => Folders.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public SuggestionsViewModel(IMediaMindEngineService engine)
		{
			uiDispatcher ??= DispatcherQueue.GetForCurrentThread();
			this.engine = engine;
			engine.JobUpdated += Engine_JobUpdated;
			WatchedFolders.Changed += (_, _) => _ = RefreshAsync();
		}

		private void RaiseStateChanged()
		{
			OnPropertyChanged(nameof(LoadingVisibility));
			OnPropertyChanged(nameof(LoadErrorVisibility));
			OnPropertyChanged(nameof(EmptyVisibility));
			OnPropertyChanged(nameof(ContentVisibility));
		}

		// Any job that ends may have added work (a scan, new arrivals) or finished it (a move, an
		// answer, duplicates sent to the Recycle Bin): read again. The engine reads only the
		// folders that changed, so this costs little.
		private void Engine_JobUpdated(object? _, JobSnapshot job)
		{
			if (job.State is "succeeded" or "failed" or "cancelled")
				_ = RefreshAsync();
		}

		// ---- While the page shows ----

		private int shownCount;
		private CancellationTokenSource? shownLoop;

		// A view showing Suggestions appeared: read now, and again every ShownRefresh until it goes.
		public void Shown()
		{
			if (++shownCount == 1)
			{
				shownLoop = new CancellationTokenSource();
				_ = KeepFreshAsync(shownLoop.Token);
				_ = LoadFacesAsync();
			}
			_ = RefreshAsync();
		}

		public void Hidden()
		{
			if (shownCount > 0 && --shownCount == 0)
			{
				shownLoop?.Cancel();
				shownLoop = null;
			}
		}

		private async Task KeepFreshAsync(CancellationToken ct)
		{
			try
			{
				while (!ct.IsCancellationRequested)
				{
					await Task.Delay(ShownRefresh, ct);
					await RefreshAsync();
				}
			}
			catch (OperationCanceledException)
			{
			}
		}

		// ---- Reading ----

		private int refreshing;
		private bool refreshAgain;
		private int followUps;
		private int followUpWaiting;

		public async Task RefreshAsync()
		{
			// A refresh asked for while one runs is folded into one more pass after it.
			if (Interlocked.Exchange(ref refreshing, 1) == 1)
			{
				Volatile.Write(ref refreshAgain, true);
				return;
			}

			while (true)
			{
				try
				{
					do
					{
						Volatile.Write(ref refreshAgain, false);
						await RefreshOnceAsync();
					}
					while (Volatile.Read(ref refreshAgain));
				}
				finally
				{
					Interlocked.Exchange(ref refreshing, 0);
				}

				if (!Volatile.Read(ref refreshAgain) || Interlocked.Exchange(ref refreshing, 1) == 1)
					return;
			}
		}

		private async Task RefreshOnceAsync()
		{
			if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is not { } api)
			{
				await Ui(() =>
				{
					LoadError = "MediaMind_EngineUnavailable".GetLocalizedResource();
					IsLoading = false;
				});
				return;
			}

			NoticesData data;
			try
			{
				data = await api.Inbox.NoticesAsync();
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Could not read Suggestions.");
				await Ui(() =>
				{
					LoadError = Counts.Format("MediaMindInbox_LoadFailed".GetLocalizedResource(), ex.Message);
					IsLoading = false;
				});
				return;
			}

			// A folder still being read (a vault over the network, or any folder just after a start)
			// was shown from its last read: ask again until it is done, soon at first.
			followUps = data.StillReading > 0 ? followUps + 1 : 0;
			if (data.StillReading > 0 && Interlocked.Exchange(ref followUpWaiting, 1) == 0)
				_ = FollowUpAsync(followUps <= 3 ? TimeSpan.FromSeconds(4) : ShownRefresh);

			await Ui(() =>
			{
				unreachable = data.Unreachable;
				OnPropertyChanged(nameof(UnreachableText));
				OnPropertyChanged(nameof(UnreachableVisibility));
				Merge(SuggestionsBuilder.Build(data));
				LoadError = string.Empty;
				IsLoading = data.StillReading > 0;
			});
		}

		private async Task FollowUpAsync(TimeSpan delay)
		{
			await Task.Delay(delay);
			Interlocked.Exchange(ref followUpWaiting, 0);
			await RefreshAsync();
		}

		// Folders, tiles and rows on screen stay and take over the new numbers.
		private void Merge(List<SuggestionFolderViewModel> fresh)
		{
			Folders.SyncTo(fresh, f => f.LibraryId, (old, now) =>
			{
				old.Take(now);
				return true;
			});
			ShowKind();
			OnPropertyChanged(nameof(HasAnyItem));
			OnPropertyChanged(nameof(BadgeValue));
			RaiseStateChanged();
		}

		// The People page's own faces, read each time the page is opened; until then the initials show.
		private async Task LoadFacesAsync()
		{
			try
			{
				var people = await (await ApiAsync()).PeopleView.OverviewAsync(kept: true);
				var faces = new Dictionary<string, IReadOnlyList<string>>();
				foreach (var person in people.Entries)
					if (person.Name is { Length: > 0 } name && person.Faces is { Count: > 0 } found)
						faces.TryAdd(name.ToLowerInvariant(), found);
				await Ui(() =>
				{
					var first = SuggestionRowViewModel.Faces.Count == 0;
					SuggestionRowViewModel.Faces = faces;
					if (first)
						foreach (var row in Folders.SelectMany(f => f.Tiles).SelectMany(t => t.Rows))
							row.ForgetFace();
				});
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Suggestions: people's faces could not be read; their initials show");
			}
		}

		// ---- One kind of work, in every folder ----

		private string kind = string.Empty;

		public ObservableCollection<FilterChipViewModel> Chips { get; } = [];

		public void PickKind(string value)
		{
			// The chip that is on, pressed again: everything.
			kind = value == kind ? string.Empty : value;
			ShowKind();
		}

		private void ShowKind()
		{
			var tiles = Folders.SelectMany(f => f.Tiles).ToList();
			if (kind.Length > 0 && !tiles.Any(t => t.Kind == kind))
				kind = string.Empty;
			var chips = new List<FilterChipViewModel> { new(string.Empty, Strings.MediaMindSuggest_AllFolders.GetLocalizedResource(), Folders.Count, kind.Length == 0) };
			foreach (var one in SuggestionTileViewModel.Kinds)
				if (tiles.Where(t => t.Kind == one).ToList() is { Count: > 0 } of)
					chips.Add(new FilterChipViewModel(one, SuggestionTileViewModel.TitleOf(one), of.Sum(t => t.Count), kind == one));
			Chips.SyncTo(chips, c => c.Key, (old, now) => old.Text == now.Text);
			foreach (var chip in Chips)
				chip.IsOn = chip.Key == kind;
			foreach (var folder in Folders)
				folder.Show(kind);
			OnPropertyChanged(nameof(ToggleAllText));
		}

		// ---- All tiles at once ----

		private IEnumerable<SuggestionTileViewModel> ShownTiles => Folders.SelectMany(f => f.Tiles).Where(t => t.IsShown);

		private bool AllOpen => Folders.Where(f => f.ShownVisibility == Visibility.Visible).All(f => f.IsOpen) && ShownTiles.All(t => t.IsExpanded);

		public string ToggleAllText => (AllOpen ? Strings.MediaMindSuggest_CloseAll : Strings.MediaMindSuggest_OpenAll).GetLocalizedResource();

		public void ToggleAll()
		{
			var open = !AllOpen;
			foreach (var tile in ShownTiles.ToList())
				tile.IsExpanded = open;
			if (open)
				foreach (var folder in Folders)
					folder.IsOpen = true;
			OnOpenChanged();
		}

		public void OnOpenChanged()
			=> OnPropertyChanged(nameof(ToggleAllText));

		// ---- Opening ----

		// The page a row or a tile is about, in a new tab: Duplicates on the list it names, a folder, or
		// Who's who on the person (and their tab) or section.
		public static Task OpenAsync(SuggestionTarget target)
		{
			if (target.FilterKey.Length > 0)
				WhosWhoFocus.Set(target.Address, new WhosWhoFocus.Focus(target.FilterKey, target.Name, target.Section));
			return SuggestionsNavigation.OpenAsync(target.Address);
		}
	}
}
