// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using System.Collections.Specialized;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// The Suggestions page (docs/WATCHDOG_PLAN.md §5): what the watched folders picked up, in rows
	// of one kind about one folder or one person. One engine read (GET /v1/suggestions) fills it;
	// before, the app asked every registered folder two or three times in a row (5-30 s with 140
	// folders). Rows and their pictures are kept across refreshes by key, so loaded thumbnails, the
	// selection and an answer in progress survive. Shared by the page and the tray's window.
	// The answers live in SuggestionsViewModel.Actions.cs.
	public sealed partial class SuggestionsViewModel : ObservableObject
	{
		private readonly ILogger logger = Ioc.Default.GetRequiredService<ILogger<App>>();
		private readonly IMediaMindEngineService engine;

		private static DispatcherQueue? uiDispatcher;

		// The UI thread's queue, from the first view that shows Suggestions; the main window's before that.
		public static DispatcherQueue? UiDispatcher => uiDispatcher ?? MainWindow.Instance.DispatcherQueue;

		public static void UseDispatcher(DispatcherQueue? queue)
			=> uiDispatcher ??= queue;

		private static Task Ui(Action action)
			=> UiDispatcher.EnqueueOrInvokeAsync(action);

		public ObservableCollection<SuggestionGroup> Groups { get; } = [];

		private SuggestionGroup? selectedGroup;
		public SuggestionGroup? SelectedGroup
		{
			get => selectedGroup;
			set => SetProperty(ref selectedGroup, value);
		}

		// What the last answer did, when its row left the list (shown a few seconds at the top).
		private string notice = string.Empty;
		public string Notice
		{
			get => notice;
			private set
			{
				if (SetProperty(ref notice, value))
					OnPropertyChanged(nameof(NoticeVisibility));
			}
		}

		public Visibility NoticeVisibility => Notice.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private async Task AnnounceAsync(string text)
		{
			Notice = text;
			await Task.Delay(5000);
			await Ui(() =>
			{
				if (Notice == text)
					Notice = string.Empty;
			});
		}

		// Names from every folder, for "Someone else" and naming a new face.
		public ObservableCollection<string> PersonNames { get; } = [];

		public bool HasAnyItem => Groups.Count > 0;

		public int BadgeValue => Groups.Count;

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

		// Folders the last read couldn't reach (a locked vault): said under the list.
		private int unreachable;
		public string UnreachableText => unreachable > 0 ? Utils.MediaMind.Counts.Format(Strings.MediaMindSugg_Unreachable.GetLocalizedResource(), unreachable) : string.Empty;

		public Visibility UnreachableVisibility => unreachable > 0 ? Visibility.Visible : Visibility.Collapsed;

		private int watchingCount;
		private IReadOnlyList<string> watchingNames = [];

		public Visibility LoadingVisibility => IsLoading && Groups.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility LoadErrorVisibility => LoadError.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility EmptyVisibility => !IsLoading && Groups.Count == 0 && LoadError.Length == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ContentVisibility => Groups.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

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

		// "Watch a folder…" on the empty page: what it is doing, and how it ended.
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
			Groups.CollectionChanged += Groups_CollectionChanged;
			engine.JobUpdated += Engine_JobUpdated;
			Utils.MediaMind.WatchedFolders.Changed += (_, _) => _ = RefreshAsync();
		}

		private void Groups_CollectionChanged(object? sender, NotifyCollectionChangedEventArgs e)
		{
			var previousRank = int.MinValue;
			foreach (var group in Groups)
			{
				group.ShowSectionHeader = group.SectionRank != previousRank;
				previousRank = group.SectionRank;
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
			OnPropertyChanged(nameof(ContentVisibility));
			OnPropertyChanged(nameof(EmptyText));
		}

		private void Engine_JobUpdated(object? _, JobSnapshot job)
		{
			if (job.State is not ("succeeded" or "failed" or "cancelled"))
				return;

			_ = JobEndedAsync(job);

			// Arrivals, answers that ran as jobs and undos end with something new (or gone) here.
			if (job.Type is "dedupe" or "faces" or "organize-execute" or "arrivals" or "teach-sort"
				|| job.Type.StartsWith("inbox", StringComparison.Ordinal)
				|| job.Type.StartsWith("people-move", StringComparison.Ordinal)
				|| job.Type.Contains("undo", StringComparison.OrdinalIgnoreCase))
				_ = RefreshAsync();
		}

		private int refreshing;
		private bool refreshAgain;
		private int followUps;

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

			SuggestionsData data;
			// Each person's pictures ready to move, from every folder: read beside the rest, and
			// never failing the page (the last read stays until a new one comes).
			var readyTask = ReadyAsync(api);
			try
			{
				data = await api.Inbox.SuggestionsAsync();
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Could not read Suggestions.");
				await Ui(() =>
				{
					LoadError = Utils.MediaMind.Counts.Format("MediaMindInbox_LoadFailed".GetLocalizedResource(), ex.Message);
					IsLoading = false;
				});
				return;
			}

			if (PersonNames.Count == 0)
				await LoadNamesAsync(api);

			var ready = await readyTask ?? lastReady;
			lastReady = ready;

			// A folder still being read (a vault over the network) was shown from its last read: ask
			// again shortly for the fresh one, a few times at most.
			followUps = data.StillReading > 0 ? followUps + 1 : 0;
			if (data.StillReading > 0 && followUps <= 3)
				_ = Task.Delay(4000).ContinueWith(_ => RefreshAsync(), TaskScheduler.Default);

			await Ui(() =>
			{
				watchingCount = data.Watching.Count;
				watchingNames = data.Watching.Names;
				unreachable = data.Unreachable;
				OnPropertyChanged(nameof(UnreachableText));
				OnPropertyChanged(nameof(UnreachableVisibility));
				Merge(Build(data, ready));
				LoadError = string.Empty;
				IsLoading = false;
				OnPropertyChanged(nameof(EmptyText));
			});
		}

		private ReadyEverywhere? lastReady;

		private async Task<ReadyEverywhere?> ReadyAsync(MediaMindApiClient api)
		{
			try
			{
				return await api.Inbox.ReadyEverywhereAsync();
			}
			catch (Exception ex)
			{
				logger.LogInformation(ex, "Suggestions: pictures ready to move could not be read.");
				return null;
			}
		}

		public async Task LoadNamesAsync(MediaMindApiClient api)
		{
			try
			{
				var people = await api.GlobalPeople.ListAsync();
				var names = people.Select(p => p.Name).Where(n => !string.IsNullOrWhiteSpace(n))
					.Distinct(StringComparer.CurrentCultureIgnoreCase).Order(StringComparer.CurrentCultureIgnoreCase).ToList();
				await Ui(() =>
				{
					PersonNames.Clear();
					foreach (var name in names)
						PersonNames.Add(name);
				});
			}
			catch (Exception ex)
			{
				logger.LogInformation(ex, "Suggestions: names from every folder could not be read.");
			}
		}

		// ---- Rows from the engine's read ----

		private static string LastPart(string folder)
		{
			var trimmed = folder.TrimEnd('\\', '/');
			var cut = trimmed.LastIndexOfAny(['\\', '/']);
			return cut >= 0 ? trimmed[(cut + 1)..] : trimmed;
		}

		private static DateTimeOffset At(double unixSeconds)
			=> DateTimeOffset.FromUnixTimeSeconds((long)unixSeconds);

		private static List<SuggestionGroup> Build(SuggestionsData data, ReadyEverywhere? ready)
		{
			var groups = new Dictionary<string, SuggestionGroup>();
			var order = new List<SuggestionGroup>();
			SuggestionGroup Get(string key, Func<SuggestionGroup> make)
			{
				if (!groups.TryGetValue(key, out var group))
				{
					group = make();
					groups[key] = group;
					order.Add(group);
				}
				return group;
			}

			// Copies of pictures already kept in one folder: one row for that folder.
			foreach (var copy in data.Copies)
			{
				var group = Get($"copy:{copy.OtherFolder.ToLowerInvariant()}", () => new SuggestionGroup
				{
					Kind = SuggestionKind.Copy,
					Key = $"copy:{copy.OtherFolder.ToLowerInvariant()}",
					Title = LastPart(copy.OtherFolder),
					Folder = copy.OtherFolder,
					At = At(copy.At),
				});
				group.Entries.Add(new SuggestionEntry
				{
					Key = $"copy:{copy.Id}",
					Path = copy.Path,
					OtherPath = copy.OtherPath,
					CopyId = copy.Id,
					IsExactCopy = copy.Kind == "exact",
					LibraryId = copy.LibraryId,
					Note = (copy.Kind == "exact" ? Strings.MediaMindSugg_NoteExact : Strings.MediaMindSugg_NoteLookalike).GetLocalizedResource(),
				});
			}

			foreach (var flag in data.DuplicateFlags)
			{
				var group = Get($"dup:{flag.LibraryId}", () => new SuggestionGroup
				{
					Kind = SuggestionKind.Duplicate,
					Key = $"dup:{flag.LibraryId}",
					Title = flag.LibraryName,
					Folder = flag.LibraryName,
					LibraryId = flag.LibraryId,
					At = At(flag.FlaggedAt),
				});
				group.Entries.Add(new SuggestionEntry
				{
					Key = $"dup:{flag.LibraryId}:{flag.Id}",
					Path = flag.Path,
					OtherPath = flag.MatchPath,
					FlagId = flag.Id,
					LibraryId = flag.LibraryId,
					Note = Strings.MediaMindSugg_NoteLookalike.GetLocalizedResource(),
				});
			}

			// "Is this Kestrel?": every question about her, in any folder, in one row.
			var questionFolders = new Dictionary<string, SortedSet<string>>();
			foreach (var q in data.Pending)
			{
				var key = $"q:{q.PersonName.Trim().ToLowerInvariant()}";
				var group = Get(key, () => new SuggestionGroup
				{
					Kind = SuggestionKind.Question,
					Key = key,
					Title = Utils.MediaMind.Counts.Format(Strings.MediaMindSugg_QuestionTitle.GetLocalizedResource(), q.PersonName),
					PersonName = q.PersonName,
					PersonId = q.PersonId,
					LibraryId = q.LibraryId,
				});
				if (!questionFolders.TryGetValue(key, out var folders))
					questionFolders[key] = folders = new SortedSet<string>(StringComparer.CurrentCultureIgnoreCase);
				folders.Add(q.LibraryName);
				group.Entries.Add(new SuggestionEntry
				{
					Key = $"q:{q.LibraryId}:{q.Id}",
					Path = q.AbsPath,
					PendingId = q.Id,
					FaceId = q.FaceId,
					PersonId = q.PersonId,
					LibraryId = q.LibraryId,
					FaceLibraryId = q.LibraryId,
					Note = q.LibraryName,
				});
			}

			foreach (var unknown in data.UnknownGroups)
			{
				var group = Get($"who:{unknown.Id}", () => new SuggestionGroup
				{
					Kind = SuggestionKind.Unknown,
					Key = $"who:{unknown.Id}",
					Title = Strings.MediaMindSugg_UnknownTitle.GetLocalizedResource(),
					InboxId = unknown.Id,
					Count = unknown.FileCount,
					At = At(unknown.At),
				});
				foreach (var face in unknown.Faces)
					group.Entries.Add(new SuggestionEntry
					{
						Key = $"face:{face.LibraryId}:{face.FaceId}",
						Path = face.Path,
						FaceId = face.FaceId,
						LibraryId = face.LibraryId,
						FaceLibraryId = face.LibraryId,
					});
			}

			// Two new faces that may be one person: both sets of pictures on one row, to put together or keep apart.
			var unknownById = data.UnknownGroups.ToDictionary(u => u.Id);
			foreach (var pair in data.MaybeSame ?? [])
			{
				if (!unknownById.TryGetValue(pair.A, out var first) || !unknownById.TryGetValue(pair.B, out var second))
					continue;
				var key = $"same:{pair.A}:{pair.B}";
				var group = Get(key, () => new SuggestionGroup
				{
					Kind = SuggestionKind.SamePerson,
					Key = key,
					Title = Strings.MediaMindSugg_SameTitle.GetLocalizedResource(),
					InboxId = pair.A,
					OtherInboxId = pair.B,
					Count = first.FileCount + second.FileCount,
					At = At(Math.Max(first.At, second.At)),
				});
				foreach (var (unknown, note) in new[] { (first, Strings.MediaMindSugg_SameFirst), (second, Strings.MediaMindSugg_SameSecond) })
					foreach (var face in unknown.Faces)
						group.Entries.Add(new SuggestionEntry
						{
							Key = $"{key}:{face.LibraryId}:{face.FaceId}",
							Path = face.Path,
							FaceId = face.FaceId,
							LibraryId = face.LibraryId,
							FaceLibraryId = face.LibraryId,
							Note = note.GetLocalizedResource(),
						});
			}

			// Filed pictures: one row per folder they went to, however many batches.
			foreach (var filed in data.Filed)
			{
				var key = $"filed:{filed.DestFolder.ToLowerInvariant()}";
				var group = Get(key, () => new SuggestionGroup
				{
					Kind = SuggestionKind.Filed,
					Key = key,
					Title = filed.PersonNames.Count == 1
						? Utils.MediaMind.Counts.Format(Strings.MediaMindSugg_FiledTitleOne.GetLocalizedResource(), filed.PersonNames[0])
						: Utils.MediaMind.Counts.Format(Strings.MediaMindSugg_FiledTitleMany.GetLocalizedResource(), Utils.MediaMind.WatchedFolders.FolderName(filed.DestFolder)),
					PersonName = filed.PersonNames.Count == 1 ? filed.PersonNames[0] : string.Empty,
					Folder = filed.DestFolder,
					LibraryId = filed.LibraryId,
					CanUndo = true,
				});
				group.BatchIds = [.. group.BatchIds, filed.Id];
				group.CanUndo &= filed.CanUndo;
				if (At(filed.At) > group.At)
					group.At = At(filed.At);
				foreach (var path in filed.SamplePaths)
					group.Entries.Add(new SuggestionEntry { Key = $"filed:{filed.Id}:{path}", Path = path, BatchId = filed.Id, LibraryId = filed.LibraryId });
			}

			foreach (var pictures in data.GroupPictures)
				Get($"groups:{pictures.LibraryId}", () => new SuggestionGroup
				{
					Kind = SuggestionKind.GroupPictures,
					Key = $"groups:{pictures.LibraryId}",
					Title = pictures.LibraryName,
					Folder = pictures.LibraryName,
					LibraryId = pictures.LibraryId,
					Count = pictures.Count,
				});

			foreach (var home in data.NeedsHome)
				Get($"home:{home.Name.ToLowerInvariant()}", () => new SuggestionGroup
				{
					Kind = SuggestionKind.NeedsHome,
					Key = $"home:{home.Name.ToLowerInvariant()}",
					Title = home.Name,
					PersonName = home.Name,
					PersonId = home.PersonId,
					LibraryId = home.LibraryId,
					Count = home.Count,
				});

			// In one person's folder but showing someone else: one row per person's folder.
			foreach (var item in data.Misplaced ?? [])
			{
				var key = $"wrong:{item.OwnerFolder.ToLowerInvariant()}";
				var group = Get(key, () => new SuggestionGroup
				{
					Kind = SuggestionKind.WrongFolder,
					Key = key,
					Title = Utils.MediaMind.Counts.Format(Strings.MediaMindSugg_WrongTitle.GetLocalizedResource(), item.OwnerName),
					PersonName = item.OwnerName,
					Folder = item.OwnerFolder,
					LibraryId = item.LibraryId,
					At = At(item.At),
				});
				group.Entries.Add(new SuggestionEntry
				{
					Key = $"wrong:{item.Id}",
					Path = item.Path,
					MisplacedId = item.Id,
					MoveTo = item.MoveTo ?? string.Empty,
					LibraryId = item.LibraryId,
					Note = Utils.MediaMind.Counts.Format(Strings.MediaMindSugg_WrongNote.GetLocalizedResource(), string.Join(", ", item.Names)),
				});
			}

			// Each person's pictures ready to move into their folder, from every folder: one row per person.
			foreach (var person in ready?.People ?? [])
			{
				if (person.Folder is not { Length: > 0 } || person.Ready == 0)
					continue;
				var key = $"ready:{person.Name.ToLowerInvariant()}";
				Get(key, () => new SuggestionGroup
				{
					Kind = SuggestionKind.ReadyToMove,
					Key = key,
					Title = person.Name,
					PersonName = person.Name,
					Folder = person.Folder,
					Count = person.Ready,
					ReadyFolders = person.Folders,
				});
			}

			// Folders with work left (core/to_do.py): one row per folder, opening its own page.
			foreach (var item in data.ToDo ?? [])
			{
				var key = $"todo:{item.LibraryId}:{item.Under.ToLowerInvariant()}";
				Get(key, () => new SuggestionGroup
				{
					Kind = SuggestionKind.FolderToDo,
					Key = key,
					Title = item.Name,
					Folder = item.Path,
					LibraryId = item.LibraryId,
					Under = item.Under,
					ToMove = item.ToMove,
					ToCheck = item.ToCheck,
					Duplicates = item.Duplicates,
					Count = item.ToMove + item.ToCheck + item.Duplicates,
				});
			}

			foreach (var group in order.Where(g => g.Kind == SuggestionKind.Question))
				group.Folder = string.Join(", ", questionFolders[group.Key]);

			return order
				.OrderBy(g => g.SectionRank)
				.ThenByDescending(g => g.Total)
				.ToList();
		}

		// Applies a fresh read with the fewest list changes: kept rows keep their objects and pictures.
		private void Merge(List<SuggestionGroup> built)
		{
			var old = new Dictionary<string, SuggestionGroup>();
			foreach (var group in Groups)
				old[group.Key] = group;

			var next = new List<SuggestionGroup>();
			foreach (var group in built)
			{
				if (old.TryGetValue(group.Key, out var same))
				{
					SyncEntries(same, group.Entries);
					same.BatchIds = group.BatchIds;
					same.CanUndo = group.CanUndo;
					same.Count = group.Count;
					same.At = group.At;
					same.Folder = group.Folder;
					same.ReadyFolders = group.ReadyFolders;
					same.ToMove = group.ToMove;
					same.ToCheck = group.ToCheck;
					same.Duplicates = group.Duplicates;
					same.RaiseDetail();
					next.Add(same);
				}
				else
					next.Add(group);
			}
			// Folder checks are asked for per person, not part of the engine's read: they stay.
			var kept = Groups.Where(g => g.Kind == SuggestionKind.Consistency && g.Entries.Count > 0).ToList();
			next.AddRange(kept);

			var keep = new HashSet<SuggestionGroup>(next);
			var selectedIndex = SelectedGroup is null ? -1 : Groups.IndexOf(SelectedGroup);
			for (var i = Groups.Count - 1; i >= 0; i--)
				if (!keep.Contains(Groups[i]))
					Groups.RemoveAt(i);

			for (var i = 0; i < next.Count; i++)
			{
				if (i < Groups.Count && ReferenceEquals(Groups[i], next[i]))
					continue;
				var at = Groups.IndexOf(next[i]);
				if (at >= 0)
					Groups.Move(at, i);
				else
					Groups.Insert(i, next[i]);
			}

			if (SelectedGroup is null || !keep.Contains(SelectedGroup))
				SelectedGroup = Groups.Count == 0 ? null : Groups[Math.Clamp(selectedIndex, 0, Groups.Count - 1)];
		}

		private static void SyncEntries(SuggestionGroup target, IEnumerable<SuggestionEntry> fresh)
		{
			var old = new Dictionary<string, SuggestionEntry>();
			foreach (var entry in target.Entries)
				old[entry.Key] = entry;
			var next = fresh.Select(e => old.TryGetValue(e.Key, out var same) ? same : e).ToList();
			var keep = new HashSet<SuggestionEntry>(next);
			for (var i = target.Entries.Count - 1; i >= 0; i--)
				if (!keep.Contains(target.Entries[i]))
					target.Entries.RemoveAt(i);
			for (var i = 0; i < next.Count; i++)
			{
				if (i < target.Entries.Count && ReferenceEquals(target.Entries[i], next[i]))
					continue;
				var at = target.Entries.IndexOf(next[i]);
				if (at >= 0)
					target.Entries.Move(at, i);
				else
					target.Entries.Insert(i, next[i]);
			}
		}

		// An answered picture leaves its row; a row with nothing left leaves the list.
		private void RemoveEntries(SuggestionGroup group, IEnumerable<SuggestionEntry> entries)
		{
			foreach (var entry in entries.ToList())
				group.Entries.Remove(entry);
			if (group.Entries.Count == 0)
				RemoveGroup(group);
		}

		private void RemoveGroup(SuggestionGroup group)
		{
			var index = Groups.IndexOf(group);
			if (index < 0)
				return;
			// The row's own "done" leaves with it: say it at the top of the page instead.
			if (group.DoneText.Length > 0)
				_ = AnnounceAsync(group.DoneText);
			Groups.RemoveAt(index);
			if (SelectedGroup == group || SelectedGroup is null)
				SelectedGroup = Groups.Count == 0 ? null : Groups[Math.Min(index, Groups.Count - 1)];
		}

		// ---- Folder check (on demand, per person: BLOCK5_UI_BLUEPRINT.md §3 feature 6, ADR-0010) ----

		// Files in this person's folders the face model thinks don't belong, ranked so ones that look
		// like a named other person come first. Returns how many were found; nothing moves until the
		// user answers.
		public async Task<int> CheckPersonConsistencyAsync(long personId, string libraryId)
		{
			if (engine.Api is not { } api)
				return 0;

			var found = new List<(OutlierFile File, FolderBinding Binding)>();
			string root;
			string personName;
			try
			{
				root = (await api.Libraries.ListAsync()).FirstOrDefault(l => l.Id == libraryId)?.Path ?? string.Empty;
				var result = await api.Bindings.ListAsync(libraryId);
				foreach (var binding in result.Bindings.Where(b => b.PersonIds.Contains(personId)))
					foreach (var file in binding.Outliers.Where(o => !o.Accepted))
						found.Add((file, binding));
				var person = (await api.Persons.ListAsync(libraryId)).Persons.FirstOrDefault(p => p.Id == personId);
				personName = person?.Name ?? person?.AutoLabel ?? string.Empty;
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Failed consistency check for person {PersonId}.", personId);
				return 0;
			}

			var group = new SuggestionGroup
			{
				Kind = SuggestionKind.Consistency,
				Key = $"check:{libraryId}:{personId}",
				Title = personName,
				PersonName = personName,
				PersonId = personId,
				LibraryId = libraryId,
			};
			foreach (var (file, binding) in found
				.OrderByDescending(f => !string.IsNullOrEmpty(f.File.LikelyPersonName))
				.ThenBy(f => f.File.Path, StringComparer.OrdinalIgnoreCase))
				group.Entries.Add(new SuggestionEntry
				{
					Key = $"check:{libraryId}:{file.FileId}",
					Path = root.Length > 0 ? SystemIO.Path.Combine(root, file.Path.Replace('/', '\\')) : file.Path,
					FileId = file.FileId,
					BindingId = binding.Id,
					LibraryId = libraryId,
					PersonId = personId,
					Note = string.IsNullOrEmpty(file.LikelyPersonName)
						? Utils.MediaMind.Counts.Format(Strings.MediaMind_OutlierInFolder.GetLocalizedResource(), binding.FolderRel)
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_OutlierLooksLike.GetLocalizedResource(), file.LikelyPersonName),
				});

			await Ui(() =>
			{
				foreach (var stale in Groups.Where(g => g.Key == group.Key).ToList())
					Groups.Remove(stale);
				if (group.Entries.Count == 0)
					return;
				Groups.Add(group);
				SelectedGroup = group;
			});
			return found.Count;
		}
	}
}
