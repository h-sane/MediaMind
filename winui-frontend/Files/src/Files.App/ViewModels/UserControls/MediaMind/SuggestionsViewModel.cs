// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using System.Collections.Specialized;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// MediaMind: Suggestions inbox (Block 5 Phase 3, BLOCK5_UI_BLUEPRINT.md §4; sections: docs/WATCHDOG_PLAN.md §5).
	// Deviates from the blueprint's suggested precedent ("modeled on the Info/
	// Preview pane") — InfoPaneViewModel's whole shape (SelectedItem, drive
	// details, tags) is built around the current file selection, which
	// Suggestions has nothing to do with (it's a library-wide inbox, not a
	// per-selection view). StatusCenterViewModel's shape — a button with a badge
	// that opens a panel listing dismissable cards — is the closer functional
	// fit and is reused directly (same Items/HasAnyItem/badge pattern, same
	// button-in-NavigationToolbar hosting).
	//
	// The inbox is for what happened without the user starting it: what a watched folder
	// filed, uncertain matches among its new pictures, new faces, copies, and group pictures
	// waiting for a folder, plus per-library duplicate flags and on-demand consistency cards.
	// Cards sit in Items in section order; each card's SectionTitle shows above its first one.
	// A scan the user ran is answered in Who's who, never here.
	// The card actions live in SuggestionsViewModel.Inbox.cs.
	public sealed partial class SuggestionsViewModel : ObservableObject
	{
		private readonly ILogger logger = Ioc.Default.GetRequiredService<ILogger<App>>();
		private readonly IMediaMindEngineService engine;

		private static DispatcherQueue? uiDispatcher;

		// The UI thread's queue. Taken from the pane itself (UseDispatcher) so a Suggestions
		// window other than the main one needs nothing from MainWindow; the main window is only
		// the fallback before any pane exists.
		public static DispatcherQueue? UiDispatcher => uiDispatcher ?? MainWindow.Instance.DispatcherQueue;

		public static void UseDispatcher(DispatcherQueue? queue)
			=> uiDispatcher ??= queue;

		private static Task Ui(Action action)
			=> UiDispatcher.EnqueueOrInvokeAsync(action);

		public ObservableCollection<SuggestionItem> Items { get; } = [];

		// Docked ~40%-width panel in MainPage (a GridSplitter'd column, same
		// mechanism as the Preview Pane), not a Flyout — a real "same person?"
		// comparison needs room, not a 360px dropdown. The tray's compact window shows the same pane.
		private bool isPanelOpen;
		public bool IsPanelOpen
		{
			get => isPanelOpen;
			set
			{
				if (SetProperty(ref isPanelOpen, value) && value)
					_ = RefreshAsync();
			}
		}

		public bool HasAnyItem => Items.Count > 0;

		// Cards waiting, across every section.
		public int BadgeValue => Items.Count;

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

		// Set when the inbox could not be read: said on the panel, with Try again.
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

		private int watchingCount;
		private IReadOnlyList<string> watchingNames = [];

		// Only while the first look at the inbox is running; later refreshes happen quietly.
		public Visibility LoadingVisibility => IsLoading && Items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility LoadErrorVisibility => LoadError.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility EmptyVisibility => !IsLoading && Items.Count == 0 && LoadError.Length == 0 ? Visibility.Visible : Visibility.Collapsed;

		public string EmptyText
		{
			get
			{
				if (watchingCount <= 0)
					return "MediaMindInbox_EmptyNone".GetLocalizedResource();
				var first = watchingNames.Count > 0 ? watchingNames[0] : string.Empty;
				if (watchingCount == 1)
					return Utils.MediaMind.Counts.Format("MediaMindInbox_EmptyOne".GetLocalizedResource(), first);
				if (watchingCount == 2)
					return Utils.MediaMind.Counts.Format("MediaMindInbox_EmptyTwo".GetLocalizedResource(), first);
				return Utils.MediaMind.Counts.Format("MediaMindInbox_EmptyMany".GetLocalizedResource(), first, watchingCount - 1);
			}
		}

		// "Watch a folder…" on the empty panel: what it is doing, and how it ended.
		private string watchMessage = string.Empty;
		public string WatchMessage
		{
			get => watchMessage;
			private set
			{
				if (SetProperty(ref watchMessage, value))
					OnPropertyChanged(nameof(WatchMessageVisibility));
			}
		}

		public Visibility WatchMessageVisibility => WatchMessage.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private bool isWatchBusy;
		public bool IsWatchBusy
		{
			get => isWatchBusy;
			private set
			{
				if (SetProperty(ref isWatchBusy, value))
				{
					OnPropertyChanged(nameof(WatchBusyVisibility));
					OnPropertyChanged(nameof(CanWatchFolder));
				}
			}
		}

		public Visibility WatchBusyVisibility => IsWatchBusy ? Visibility.Visible : Visibility.Collapsed;

		public bool CanWatchFolder => !IsWatchBusy;

		public SuggestionsViewModel(IMediaMindEngineService engine)
		{
			uiDispatcher ??= DispatcherQueue.GetForCurrentThread();
			this.engine = engine;
			Items.CollectionChanged += Items_CollectionChanged;
			engine.JobUpdated += Engine_JobUpdated;
			Utils.MediaMind.WatchedFolders.Changed += WatchedFolders_Changed;
		}

		private void WatchedFolders_Changed(object? sender, EventArgs e)
			=> _ = RefreshAsync();

		private void Items_CollectionChanged(object? sender, NotifyCollectionChangedEventArgs e)
		{
			var previousRank = -1;
			foreach (var item in Items)
			{
				item.ShowSectionHeader = item.SectionRank != previousRank;
				previousRank = item.SectionRank;
			}

			OnPropertyChanged(nameof(HasAnyItem));
			OnPropertyChanged(nameof(BadgeValue));
			RaiseStateChanged();
		}

		private void RaiseStateChanged()
		{
			OnPropertyChanged(nameof(LoadingVisibility));
			OnPropertyChanged(nameof(LoadErrorVisibility));
			OnPropertyChanged(nameof(EmptyVisibility));
			OnPropertyChanged(nameof(EmptyText));
		}

		private void Engine_JobUpdated(object? _, JobSnapshot job)
		{
			if (job.State is not ("succeeded" or "failed" or "cancelled"))
				return;

			_ = JobEndedAsync(job);

			// Arrivals and undo jobs end with something new (or gone) in the inbox.
			if (job.Type is "dedupe" or "faces" or "organize-execute" or "arrivals" || job.Type.Contains("undo", StringComparison.OrdinalIgnoreCase))
				_ = RefreshAsync();
		}

		private int refreshing;
		private bool refreshAgain;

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

				// Asked for between the last check and the release: run it here, unless a new caller took over
				if (!Volatile.Read(ref refreshAgain) || Interlocked.Exchange(ref refreshing, 1) == 1)
					return;
			}
		}

		private async Task RefreshOnceAsync()
		{
			// Safe to call more than once; guarantees Api is populated even if this
			// runs before AppLifecycleHelper's own EnsureStartedAsync call finishes.
			if (!await engine.EnsureStartedAsync(CancellationToken.None))
			{
				await Ui(() =>
				{
					LoadError = "MediaMind_EngineUnavailable".GetLocalizedResource();
					IsLoading = false;
				});
				return;
			}

			var api = engine.Api;
			if (api is null)
				return;

			List<SuggestionItem> built = [];
			Inbox? inbox = null;
			var inboxError = string.Empty;
			try
			{
				var libraries = await api.Libraries.ListAsync();

				// One inbox read gives the filed batches, new faces, copies and group pictures.
				try
				{
					inbox = await api.Inbox.GetAsync();
				}
				catch (Exception ex)
				{
					logger.LogWarning(ex, "Could not read the Suggestions inbox.");
					inboxError = Utils.MediaMind.Counts.Format("MediaMindInbox_LoadFailed".GetLocalizedResource(), ex.Message);
				}

				if (inbox is not null)
				{
					foreach (var filed in inbox.Filed)
						built.Add(SuggestionItem.ForFiled(filed));
					foreach (var group in inbox.UnknownGroups)
						built.Add(SuggestionItem.ForUnknownGroup(group));
					foreach (var copy in inbox.Copies)
						built.Add(SuggestionItem.ForCopy(copy));
					foreach (var group in inbox.GroupPictures)
						built.Add(SuggestionItem.ForGroupPictures(group));
					foreach (var home in inbox.NeedsHome)
						built.Add(SuggestionItem.ForNeedsHome(home));
				}

				foreach (var library in libraries)
				{
					// Duplicate flags sit with the Copies section.
					try
					{
						var flags = await api.DuplicateFlags.ListAsync(library.Id);
						foreach (var flag in flags)
							built.Add(SuggestionItem.ForDuplicate(library.Id, flag));
					}
					catch (Exception ex)
					{
						logger.LogDebug(ex, "Skipping duplicate flags for library {LibraryId} in Suggestions.", library.Id);
					}

					// Grouped by person, not one card per pending_matches row: a reviewer
					// needs "38 more for Poppy", not 38 separate identical-looking cards.
					// Tier-1 (confidently-clustered, possibly still unnamed) people no
					// longer come through here at all — they show directly in the People
					// view now (store/people_tree.py no longer hides unnamed persons).
					try
					{
						// Suggestions is for what the watched folders just picked up (2026-09-27): a
						// scan the user ran is answered in that folder's Who's who, never mixed in here.
						var pending = await api.Pending.ListArrivedAsync(library.Id);
						if (pending.Count > 0)
						{
							var sampleFaceByPerson = new Dictionary<long, long?>();
							try
							{
								var persons = await api.Persons.ListAsync(library.Id);
								foreach (var person in persons.Persons)
									sampleFaceByPerson[person.Id] = person.SampleFaceIds.Count > 0 ? person.SampleFaceIds[0] : null;
							}
							catch (Exception ex)
							{
								logger.LogDebug(ex, "Could not load person sample faces for Suggestions thumbnails in library {LibraryId}.", library.Id);
							}

							foreach (var group in pending.GroupBy(m => m.PersonId))
							{
								sampleFaceByPerson.TryGetValue(group.Key, out var sampleFaceId);
								built.Add(SuggestionItem.ForPendingMatchGroup(library.Id, library.Name, group.First().PersonName, group.Key, sampleFaceId, group.ToList()));
							}
						}
					}
					catch (Exception ex)
					{
						logger.LogDebug(ex, "Skipping pending matches for library {LibraryId} in Suggestions.", library.Id);
					}
				}
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Error loading Suggestions.");
				await Ui(() =>
				{
					LoadError = Utils.MediaMind.Counts.Format("MediaMindInbox_LoadFailed".GetLocalizedResource(), ex.Message);
					IsLoading = false;
				});
				return;
			}

			await Ui(() =>
			{
				if (inbox is not null)
				{
					watchingCount = inbox.Watching.Count;
					watchingNames = inbox.Watching.Names;
				}

				// A card still on screen keeps its object (thumbnails, scroll position and an action
				// in progress survive the refresh) unless its text changed. Consistency cards are
				// on-demand (per-person check), not part of the auto-refresh: carried across.
				var old = Items.ToList();
				var next = new List<SuggestionItem>();
				foreach (var item in old.Where(i => i.Kind == SuggestionKind.Consistency))
					next.Add(item);
				foreach (var item in built)
				{
					var same = old.FirstOrDefault(o => o.Key == item.Key);
					next.Add(same is not null && (same.HasState || same.Signature == item.Signature) ? same : item);
				}
				next = next.OrderBy(i => i.SectionRank).ToList();

				foreach (var gone in old.Where(o => !next.Contains(o)).ToList())
					Items.Remove(gone);
				for (var i = 0; i < next.Count; i++)
				{
					if (i < Items.Count && ReferenceEquals(Items[i], next[i]))
						continue;
					var at = Items.IndexOf(next[i]);
					if (at >= 0)
						Items.Move(at, i);
					else
					{
						Items.Insert(i, next[i]);
						next[i].StartLoading();
					}
				}

				// A card that could not be built from the inbox still shows what could be read.
				LoadError = inboxError;
				IsLoading = false;
				OnPropertyChanged(nameof(EmptyText));
			});
		}

		// On-demand consistency check (BLOCK5_UI_BLUEPRINT.md §3 feature 6, ADR-0010):
		// surfaces files in this person's respected folders that the face model thinks
		// don't belong (still-frozen outliers), ranked so ones that look like a named
		// other-person come first. Returns how many were found. Advisory only — the
		// engine never moves anything without the user acting on a card.
		public async Task<int> CheckPersonConsistencyAsync(long personId, string libraryId)
		{
			var api = engine.Api;
			if (api is null)
				return 0;

			List<SuggestionItem> found = [];
			try
			{
				var result = await api.Bindings.ListAsync(libraryId);
				foreach (var binding in result.Bindings.Where(b => b.PersonIds.Contains(personId)))
					foreach (var file in binding.Outliers.Where(o => !o.Accepted))
						found.Add(SuggestionItem.ForConsistencyOutlier(libraryId, personId, binding, file));
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed consistency check for person {PersonId}.", personId);
				return 0;
			}

			// Named-other-person outliers first (ADR-0010 ranking), then by filename.
			found = found
				.OrderByDescending(i => i.HasLikelyPerson)
				.ThenBy(i => i.Header, StringComparer.OrdinalIgnoreCase)
				.ToList();

			await Ui(() =>
			{
				// Replace any prior consistency cards for this person (re-running the
				// check shouldn't stack duplicates).
				foreach (var stale in Items.Where(i => i.Kind == SuggestionKind.Consistency && i.PersonId == personId).ToList())
					Items.Remove(stale);
				foreach (var item in found)
					Items.Add(item);
			});

			if (found.Count > 0)
				IsPanelOpen = true;

			return found.Count;
		}

		// "Move out" on a consistency card: the model was right, this file is misfiled.
		// Approve it into the binding's accepted-outlier set so the next organize sweep
		// routes it out. Re-reads the binding first so concurrent approvals on the same
		// folder don't clobber each other.
		public async Task MoveOutlierAsync(SuggestionItem item)
		{
			var api = engine.Api;
			if (api is null)
				return;

			item.ShowBusy("MediaMindInbox_Working".GetLocalizedResource());
			try
			{
				var result = await api.Bindings.ListAsync(item.LibraryId);
				var binding = result.Bindings.FirstOrDefault(b => b.Id == item.BindingId);
				if (binding is null)
				{
					await Ui(() => Items.Remove(item));
					return;
				}

				var accepted = new HashSet<long>(binding.AcceptedOutlierFileIds) { item.FileId };
				await api.Bindings.SetOutliersAsync(item.LibraryId, item.BindingId, accepted.ToList());
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed to approve outlier {FileId} on binding {BindingId}.", item.FileId, item.BindingId);
				await Ui(() => item.ShowError(Utils.MediaMind.Counts.Format("MediaMindInbox_ActionFailed".GetLocalizedResource(), ex.Message)));
				return;
			}

			await Ui(() => Items.Remove(item));
		}

		// "Keep here": the model was wrong — this file belongs in the folder. It stays
		// frozen (the default), so there's no backend call; just clear the advisory card.
		public void KeepOutlier(SuggestionItem item) => Items.Remove(item);

		public async Task DismissDuplicateAsync(SuggestionItem item)
		{
			var api = engine.Api;
			if (api is null)
				return;

			item.ShowBusy("MediaMindInbox_Working".GetLocalizedResource());
			try
			{
				await api.DuplicateFlags.DismissAsync(item.LibraryId, item.DuplicateFlagId);
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed to dismiss duplicate flag {FlagId}.", item.DuplicateFlagId);
				await Ui(() => item.ShowError(Utils.MediaMind.Counts.Format("MediaMindInbox_ActionFailed".GetLocalizedResource(), ex.Message)));
				return;
			}

			await Ui(() => Items.Remove(item));
		}
	}
}
