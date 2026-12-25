// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// MediaMind: "Who's who" — the user picks a few clear faces per person and names
	// them; Sort people now re-sorts every face in this library against those
	// examples (and against examples named in any other library). Backend:
	// api/routes/teach.py. Navigated via "teach:{libraryId}:{under}", or
	// "teach::{folderPath}" when the folder has not been scanned for people yet.
	public sealed partial class TeachPageViewModel : ObservableObject
	{
		public string LibraryId { get; }

		public string UnscannedFolder { get; }

		private List<TeachFaceTileViewModel> allFaces = [];

		public ObservableCollection<TeachFilterItem> Filters { get; } = [];

		public ObservableCollection<TeachFolderOption> Folders { get; } = [];

		public ObservableCollection<string> PersonNames { get; } = [];

		public IReadOnlyList<string> AllPersonNames { get; private set; } = [];

		private ObservableCollection<TeachFaceTileViewModel> visibleFaces = [];
		public ObservableCollection<TeachFaceTileViewModel> VisibleFaces
		{
			get => visibleFaces;
			private set
			{
				if (SetProperty(ref visibleFaces, value))
					OnVisibleFacesChanged();
			}
		}

		private void OnVisibleFacesChanged()
		{
			OnPropertyChanged(nameof(GridVisibility));
			OnPropertyChanged(nameof(EmptyVisibility));
			OnPropertyChanged(nameof(ShownText));
		}

		private string libraryPath = string.Empty;

		// The folder being worked on, on disk: this folder, or the subfolder picked in the folder row.
		public string WorkingFolder => libraryPath.Length == 0 ? string.Empty
			: SystemIO.Path.Combine(libraryPath, (SelectedFolder?.Path ?? string.Empty).Replace('/', '\\'));

		private TeachFilterItem? selectedFilter;
		public TeachFilterItem? SelectedFilter
		{
			get => selectedFilter;
			set
			{
				if (value is not null && !value.IsHeader && SetProperty(ref selectedFilter, value))
				{
					OnPropertyChanged(nameof(MembershipVisibility));
					OnPropertyChanged(nameof(BelongsHere));
					OnPersonBarChanged();
					OnPropertyChanged(nameof(GroupsVisibility));
					OnPropertyChanged(nameof(NoFacesVisibility));
					OnPropertyChanged(nameof(IgnoredVisibility));
					Viewer.Close();
					OnPropertyChanged(nameof(IsReviewing));
					OnPropertyChanged(nameof(ReviewVisibility));
					OnPropertyChanged(nameof(FacesAreaVisibility));
					OnSectionsShown();
					OnPropertyChanged(nameof(GuestSplitVisibility));
					OnGroupsLineChanged();
					ResetSection();
					ApplyFilter();
				}
			}
		}

		private TeachFolderOption? selectedFolder;
		public TeachFolderOption? SelectedFolder
		{
			get => selectedFolder;
			set
			{
				if (value is not null && SetProperty(ref selectedFolder, value))
				{
					_ = LoadStatsAsync();
					_ = LoadReadyAsync();
					LoadReview(keepOrder: false);
					BuildFilters(lastPeople);
					ApplyFilter();
				}
			}
		}

		private bool isLoading = true;
		public bool IsLoading
		{
			get => isLoading;
			private set
			{
				if (SetProperty(ref isLoading, value))
				{
					OnPropertyChanged(nameof(GridVisibility));
					OnPropertyChanged(nameof(EmptyVisibility));
					OnPropertyChanged(nameof(ShownText));
					OnPropertyChanged(nameof(ContentVisibility));
					OnPropertyChanged(nameof(CanSort));
				}
			}
		}

		// The spinner in the header: something asked for here is still being done. It blocks nothing.
		private int working;
		public bool IsBusy => working > 0;

		private void Working(int step)
		{
			working += step;
			OnPropertyChanged(nameof(IsBusy));
			OnPropertyChanged(nameof(CanSort));
			OnPropertyChanged(nameof(CanMoveFiles));
			OnPropertyChanged(nameof(CanMoveAll));
			OnPropertyChanged(nameof(CanMoveGuests));
			OnPropertyChanged(nameof(CanConfirm));
		}

		public bool CanAct => SelectedCount > 0;

		// The switch under the folder row: a person of this folder, or a guest in a few of its pictures.
		public Visibility MembershipVisibility
			=> SelectedFilter is { Kind: TeachFilterKind.Person, PersonId: not null } ? Visibility.Visible : Visibility.Collapsed;

		public bool BelongsHere
		{
			get => SelectedFilter is { IsGuest: false };
			set
			{
				if (SelectedFilter is { PersonId: long id } person && value == person.IsGuest)
					_ = SetMembershipAsync(id, person.Name, value);
			}
		}

		private async Task SetMembershipAsync(long personId, string name, bool member)
		{
			var done = await RunAsync(Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityMembership.GetLocalizedResource(), name), async api =>
			{
				await api.Teach.SetMembershipAsync(LibraryId, personId, member ? "member" : "guest");
				ShowStatus(InfoBarSeverity.Success, string.Format((member
					? Strings.MediaMind_TeachMovedToMembers : Strings.MediaMind_TeachMovedToGuests).GetLocalizedResource(), name), string.Empty);
			});
			// Didn't happen (engine down): put the switch back where it was.
			if (!done)
				OnPropertyChanged(nameof(BelongsHere));
		}

		// Only a sort already asked for, or nobody named yet, holds it back.
		public bool CanSort => !LibraryQueue.IsPending(LibraryId, "sort") && string.IsNullOrEmpty(BlockingText) && Filters.Any(f => f.PersonId is not null || f.IsElsewhereOnly);

		// Set when the page cannot work at all (not scanned, engine down): replaces the whole body.
		private string blockingText = string.Empty;
		public string BlockingText
		{
			get => blockingText;
			private set
			{
				if (SetProperty(ref blockingText, value))
				{
					OnPropertyChanged(nameof(BlockingVisibility));
					OnPropertyChanged(nameof(ContentVisibility));
					OnPropertyChanged(nameof(CanSort));
				}
			}
		}

		public Visibility BlockingVisibility => string.IsNullOrEmpty(BlockingText) ? Visibility.Collapsed : Visibility.Visible;

		public Visibility ScanButtonVisibility => UnscannedFolder.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ContentVisibility => string.IsNullOrEmpty(BlockingText) ? Visibility.Visible : Visibility.Collapsed;

		public Visibility GridVisibility => !IsLoading && VisibleFaces.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility EmptyVisibility => !IsLoading && VisibleFaces.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		private string emptyText = string.Empty;
		public string EmptyText
		{
			get => emptyText;
			private set => SetProperty(ref emptyText, value);
		}

		private string title = Strings.MediaMind_TeachTitle.GetLocalizedResource();
		public string Title
		{
			get => title;
			private set => SetProperty(ref title, value);
		}

		// Nothing while loading: "0 faces" would read as an empty folder.
		public string ShownText
			=> IsLoading ? string.Empty : Utils.MediaMind.Counts.Format((SelectedFilter?.Kind is TeachFilterKind.Person or TeachFilterKind.GroupsReady ? Strings.MediaMind_TeachShownFiles : Strings.MediaMind_TeachShownCount).GetLocalizedResource(), VisibleFaces.Count);

		private int selectedCount;
		public int SelectedCount
		{
			get => selectedCount;
			private set
			{
				if (SetProperty(ref selectedCount, value))
				{
					OnPropertyChanged(nameof(CanAct));
					OnPropertyChanged(nameof(SelectedText));
					OnPropertyChanged(nameof(SelectionBarVisibility));
					OnPropertyChanged(nameof(ConfirmButtonText));
				}
			}
		}

		public string SelectedText
			=> Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachSelectedCount.GetLocalizedResource(), SelectedCount);

		// Something is picked and about to be acted on: the page must not change under it.
		public bool IsChoosing => SelectedCount > 0 || IsShowingNoFaces && SelectedNoFaces.Count > 1 || IsReviewing && Review.IsChoosing;

		public Visibility SelectionBarVisibility => SelectedCount > 0 ? Visibility.Visible : Visibility.Collapsed;

		private bool anySelectedIsExample;
		public Visibility RemoveExamplesVisibility => anySelectedIsExample ? Visibility.Visible : Visibility.Collapsed;

		public Visibility IgnoreVisibility => anySelectedIsExample ? Visibility.Collapsed : Visibility.Visible;

		private List<TeachFaceTileViewModel> selected = [];

		// Offered when every selected face carries a name, however it got it.
		public Visibility NotThemVisibility
			=> selected.Count > 0 && selected.All(s => !string.IsNullOrEmpty(s.Face.PersonName)) ? Visibility.Visible : Visibility.Collapsed;

		public string NotThemText
		{
			get
			{
				var names = selected.Select(s => s.Face.PersonName).Distinct().ToList();
				return names.Count == 1 && !string.IsNullOrEmpty(names[0])
					? Utils.MediaMind.Counts.Format(Strings.MediaMind_FaceNotThem.GetLocalizedResource(), names[0])
					: Strings.MediaMind_TeachNotThemMany.GetLocalizedResource();
			}
		}

		// The one message area (InfoBar): result of the last action, success or failure.
		private bool statusOpen;
		public bool StatusOpen
		{
			get => statusOpen;
			set => SetProperty(ref statusOpen, value);
		}

		private string statusTitle = string.Empty;
		public string StatusTitle
		{
			get => statusTitle;
			private set => SetProperty(ref statusTitle, value);
		}

		private string statusMessage = string.Empty;
		public string StatusMessage
		{
			get => statusMessage;
			private set => SetProperty(ref statusMessage, value);
		}

		private InfoBarSeverity statusSeverity = InfoBarSeverity.Informational;
		public InfoBarSeverity StatusSeverity
		{
			get => statusSeverity;
			private set => SetProperty(ref statusSeverity, value);
		}

		private readonly string initialUnder;

		private IReadOnlyList<TeachPerson> lastPeople = [];

		public TeachReviewViewModel Review { get; }

		public TeachViewerViewModel Viewer { get; }

		private IReadOnlyList<PendingMatch> lastPending = [];

		public bool IsReviewing => SelectedFilter?.Kind == TeachFilterKind.Review;

		public Visibility ReviewVisibility => IsReviewing ? Visibility.Visible : Visibility.Collapsed;

		public Visibility FacesAreaVisibility => IsReviewing || IsPlacingGroups || IsShowingNoFaces || IsShowingIgnored || Viewer.IsOpen ? Visibility.Collapsed : Visibility.Visible;

		private IReadOnlyList<TeachName> allNames = [];

		private string libraryName = string.Empty;

		// "It's someone else": everyone named in any folder, under the folder they belong to. This
		// folder's own group first, then the others A to Z, names without a folder last; names A to Z
		// within each. `filter` keeps the names containing it; the person asked about is left out.
		public List<TeachPickGroup> PickGroups(string filter, long? askedId, string? askedName)
		{
			var names = allNames.ToList();
			// This folder's people the full list lacks (an unnamed person with examples, or the
			// full list not loaded): under this folder.
			foreach (var p in lastPeople.Where(p => p.PersonId is not null && !names.Any(n => n.PersonId == p.PersonId)))
				names.Add(new TeachName(p.PersonId, p.Name, libraryName.Length > 0 ? libraryName : null));

			var noFolder = Strings.MediaMind_ReviewElseNoFolder.GetLocalizedResource();
			var cmp = StringComparer.CurrentCultureIgnoreCase;
			return names
				.Where(n => !(askedId is long id && n.PersonId == id) && !cmp.Equals(n.Name.Trim(), askedName?.Trim()))
				.Where(n => filter.Length == 0 || n.Name.Contains(filter, StringComparison.CurrentCultureIgnoreCase))
				.GroupBy(n => n.Group ?? string.Empty, cmp)
				.OrderBy(g => g.Key.Length == 0 ? 2 : cmp.Equals(g.Key, libraryName) ? 0 : 1)
				.ThenBy(g => g.Key, cmp)
				.Select(g => new TeachPickGroup(g.Key.Length > 0 ? g.Key : noFolder,
					g.OrderBy(n => n.Name, cmp).Select(n => new TeachPickPerson(n.PersonId, n.Name))))
				.ToList();
		}

		public TeachPageViewModel(string libraryId, string under, string unscannedFolder)
		{
			LibraryId = libraryId;
			initialUnder = under;
			focus = libraryId.Length > 0 ? Utils.MediaMind.WhosWhoFocus.Take($"teach:{libraryId}:{under}") : null;
			UnscannedFolder = unscannedFolder;
			Review = new TeachReviewViewModel(libraryId, ExamplesOf, OnReviewDecided, OnFileDeleted, OnFaceIgnored, BeginWrite, EndWrite);
			Viewer = new TeachViewerViewModel(libraryId, NameTileAsync, NameFacesAsync, ExamplesOf, AskedAbout);
			Viewer.PropertyChanged += (_, e) =>
			{
				if (e.PropertyName == nameof(TeachViewerViewModel.IsOpen))
				{
					OnPropertyChanged(nameof(FacesAreaVisibility));
					OnSectionsShown();
					OnPropertyChanged(nameof(GuestSplitVisibility));
					OnGroupsLineChanged();
				}
			};
			// An answer that was not saved is said at the top of the page, where it is seen, and
			// stays until closed; the line under the card alone was easy to miss.
			Review.PropertyChanged += (_, e) =>
			{
				if (e.PropertyName == nameof(TeachReviewViewModel.ErrorText) && Review.ErrorText.Length > 0)
				{
					ShowStatus(InfoBarSeverity.Error, Strings.MediaMind_ReviewNotSavedTitle.GetLocalizedResource(), Review.ErrorText);
					_ = RefreshAsync();
				}
			};
			Review.FileFaces.Corrected += c =>
			{
				if (c.Removed)
					Review.AfterRemoved(c.FaceIds);
				else
					Review.AfterCorrection();
				OnFaceCorrected(c);
			};
			Viewer.FileFaces.Corrected += OnFaceCorrected;
			GroupFileFaces.Corrected += OnFaceCorrected;
			_ = LoadAsync(firstLoad: true);
		}

		// The folder picked above the grid scopes every tab: faces, counts and the review queue.
		// Subfolders count too: their new files get named and checked like any other.
		private bool InFolder(string path)
			=> Within(TeachFaceTileViewModel.FolderOf(path), SelectedFolder?.Path ?? string.Empty);

		private static bool Within(string dir, string folder)
			=> folder.Length == 0
				|| dir.Equals(folder, StringComparison.OrdinalIgnoreCase)
				|| dir.StartsWith(folder + "/", StringComparison.OrdinalIgnoreCase);

		// A person's page is where their files are moved from, so it lists only files still to sort:
		// a file inside someone's own folder further down (BANDS\Ben) is already home and is left out.
		// It shows there once that folder is picked above the grid; All and the other tabs keep it.
		private bool AlreadyHome(string path)
		{
			var folder = SelectedFolder?.Path ?? string.Empty;
			var dir = TeachFaceTileViewModel.FolderOf(path);
			foreach (var home in inboxReady?.Homes ?? [])
			{
				if (!home.Equals(folder, StringComparison.OrdinalIgnoreCase) && Within(home, folder) && Within(dir, home))
					return true;
			}
			return false;
		}

		private List<long> PersonOrder()
			=> lastPeople.Where(p => p.PersonId is not null).Select(p => p.PersonId!.Value).Order().ToList();

		private void LoadReview(bool keepOrder = true)
			=> Review.Load(lastPending.Where(m => InFolder(m.Path)), PersonOrder(), keepOrder);

		// Named from the viewer: the same call as the selection bar's Name as, for this one face.
		private Task<bool> NameTileAsync(TeachFaceTileViewModel tile, string name)
			=> NameFacesAsync([tile.Face.FaceId], name);

		public void OpenViewer(TeachFaceTileViewModel tile)
			=> Viewer.Open(tile, VisibleFaces.ToList());

		// Files deleted anywhere (in review, in Explorer) leave index rows behind, and with them
		// questions and tiles for files that are gone. Clear them after load and after a delete;
		// reload only if something went.
		private bool forgetting;

		// `paths`: the files just deleted, so the engine looks at those alone and not through every folder.
		private async Task ForgetMissingAsync(IReadOnlyList<string>? paths = null)
		{
			if (forgetting && paths is null || LibraryId.Length == 0)
				return;
			forgetting = true;
			try
			{
				if (await ApiAsync() is { } api && (await api.Teach.ForgetMissingAsync(LibraryId, paths)).Removed > 0)
					await RefreshAsync();
			}
			// Best-effort: an offline drive keeps its index, and the page stays as it is.
			catch (Exception)
			{
			}
			finally
			{
				forgetting = false;
			}
		}

		private static IMediaMindEngineService Engine => Ioc.Default.GetRequiredService<IMediaMindEngineService>();

		private async Task<MediaMindApiClient?> ApiAsync()
		{
			var engine = Engine;
			return await engine.EnsureStartedAsync(CancellationToken.None) ? engine.Api : null;
		}

		private int writing;
		private int writeVersion;
		private bool refreshWanted;
		private bool refreshing;

		// An answer is on its way to the engine: what is on screen is newer than what a refresh
		// would read, so refreshes wait for it.
		private void BeginWrite()
		{
			writing++;
			writeVersion++;
			lastWrite = Environment.TickCount64;
		}

		// Answers given one after another (naming faces in a strip, Yes after Yes) wait for one
		// refresh at the end: a refresh after each kept the engine reading the whole page while the
		// next answer waited behind it (2026-12-14: seconds a click).
		private const int QuietMs = 1500;
		private long lastWrite;

		private void EndWrite()
		{
			if (--writing > 0)
				return;
			_ = LoadReadyAsync();
			if (refreshWanted)
				_ = RefreshAsync();
		}

		// Brings the page up to date in place, without hiding anything. Asks made while one runs
		// fold into one more pass.
		public void TellDeleted((int Deleted, int Left) done)
			=> ShowStatus(done.Left == 0 ? InfoBarSeverity.Success : InfoBarSeverity.Warning, Utils.MediaMind.ViewerDelete.Describe(done), string.Empty);

		public async Task RefreshAsync()
		{
			refreshWanted = true;
			if (refreshing)
				return;
			refreshing = true;
			try
			{
				while (refreshWanted && writing == 0)
				{
					var quietFor = QuietMs - (Environment.TickCount64 - lastWrite);
					if (quietFor > 0)
					{
						await Task.Delay((int)quietFor);
						continue;
					}
					refreshWanted = false;
					await LoadAsync(quiet: true);
				}
			}
			finally
			{
				refreshing = false;
			}
		}

		// `quiet`: a refresh after an action, without the activity card (2026-10-12: the card came up
		// after nearly every answer, naming the page's parts as they arrived).
		public async Task LoadAsync(bool firstLoad = false, bool quiet = false)
		{
			if (UnscannedFolder.Length > 0)
			{
				Title = Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachTitleFor.GetLocalizedResource(), SystemIO.Path.GetFileName(UnscannedFolder.TrimEnd('\\')));
				BlockingText = Strings.MediaMind_TeachNotScanned.GetLocalizedResource();
				IsLoading = false;
				return;
			}

			// Only the first load hides the page behind its spinner.
			if (firstLoad)
				IsLoading = true;
			var version = writeVersion;
			var askAgain = 0;  // 1: nothing shown yet, load again; 2: refresh behind what is shown
			if (!quiet)
				BeginActivity(Strings.MediaMind_ActivityLoading.GetLocalizedResource());
			try
			{
				var api = await ApiAsync();
				if (api is null)
				{
					BlockingText = Strings.MediaMind_TeachEngineDown.GetLocalizedResource();
					return;
				}

				var libraries = await api.Libraries.ListAsync();
				var library = libraries.FirstOrDefault(l => l.Id == LibraryId);
				if (library is not null)
				{
					libraryPath = library.Path;
					// At once: the page may take long to load (a vault), and must say whose it is meanwhile.
					Title = Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachTitleFor.GetLocalizedResource(), library.Name);
				}

				var keptBefore = api.KeptReplies;
				// Each part says when it has arrived, so a slow one is named on the card.
				var waiting = new List<string>();
				var parts = 0;
				Task<T> Part<T>(Task<T> task, string name)
				{
					lock (waiting)
						waiting.Add(name);
					parts++;
					return task.ContinueWith(t =>
					{
						int left;
						string still;
						lock (waiting)
						{
							waiting.Remove(name);
							left = waiting.Count;
							still = string.Join(", ", waiting);
						}
						if (left > 0 && !quiet)
							ReportActivity(Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityStillLoading.GetLocalizedResource(), still), parts - left, parts, Strings.MediaMind_Activity_parts.GetLocalizedResource());
						return t;
					}, TaskScheduler.Default).Unwrap();
				}
				// When one part fails (a folder not scanned yet), the others are never awaited: their
				// errors are read here so they don't surface later as unobserved.
				Task<T> Observed<T>(Task<T> task)
				{
					_ = task.ContinueWith(t => _ = t.Exception, CancellationToken.None, TaskContinuationOptions.OnlyOnFaulted, TaskScheduler.Default);
					return task;
				}
				// Background faces too: a file whose only named face is a bystander's is sorted, as the
				// header counts it; they are kept out of the grids below.
				var facesTask = Observed(Part(api.Teach.FacesAsync(LibraryId, null, unnamedOnly: false, includeBackground: true, limit: 20000), Strings.MediaMind_ActivityPartFaces.GetLocalizedResource()));
				var peopleTask = Observed(Part(api.Teach.PeopleAsync(LibraryId), Strings.MediaMind_ActivityPartPeople.GetLocalizedResource()));
				var pendingTask = Observed(Part(api.Pending.ListAsync(LibraryId), Strings.MediaMind_ActivityPartReview.GetLocalizedResource()));
				// The page opens on these three. The rest is asked for once they are on screen: the engine
				// works out one part at a time, and the first ones must not wait behind the others.
				if (firstLoad)
				{
					var (firstFaces, firstPeople, firstPending) = (await facesTask, await peopleTask, await pendingTask);
					await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() =>
					{
						ApplyFaces(firstFaces, firstPeople, firstPending);
						BuildFolders();
						LoadReview(keepOrder: !regroupReview);
						regroupReview = false;
						BuildFilters(firstPeople);
						ApplyFilter(keepOrder: false);
						ApplyFocus(last: false);
						IsLoading = false;
						OnPropertyChanged(nameof(CanSort));
					});
				}
				var duplicatesTask = Observed(Part(api.Duplicates.ListAsync(LibraryId), Strings.MediaMind_ActivityPartCopies.GetLocalizedResource()));
				var namesTask = Observed(api.Teach.NamesAsync(LibraryId));
				var noFacesTask = Observed(Part(LoadNoFacesAsync(api), Strings.MediaMind_ActivityPartNoFaces.GetLocalizedResource()));
				var ignoredTask = LoadIgnoredAsync(api);
				var groupsTask = Observed(Part(LoadGroupsAsync(api), Strings.MediaMind_ActivityPartGroups.GetLocalizedResource()));
				var inboxTask = LoadInboxAsync(api, library);
				_ = LoadStatsAsync();
				var faces = await facesTask;
				var people = await peopleTask;
				var pending = await pendingTask;
				try
				{
					copies = (await duplicatesTask).Groups
						.SelectMany(g => g.Files.Select(f => (f.Path, g.Id, g.Files.Count)))
						.GroupBy(x => x.Path, StringComparer.OrdinalIgnoreCase)
						.ToDictionary(x => x.Key, x => (x.First().Id, x.First().Count), StringComparer.OrdinalIgnoreCase);
				}
				// No duplicate check has run here yet: no copies to point at.
				catch (MediaMindApiException)
				{
					copies = [];
				}

				IReadOnlyList<TeachName> names;
				try
				{
					names = await namesTask;
				}
				// Never fails the page (an engine without the route, a timeout): "It's someone else"
				// then lists this folder's people only.
				catch (Exception)
				{
					names = [];
				}

				var groups = await groupsTask;
				var noFaces = await noFacesTask;
				var ignored = await ignoredTask;
				var inbox = await inboxTask;
				await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() =>
				{
					// Answered while this was being read: read again.
					if (!firstLoad && version != writeVersion)
					{
						refreshWanted = true;
						return;
					}
					SetNoFaces(noFaces);
					SetIgnored(ignored);
					if (library is not null)
					{
						Title = Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachTitleFor.GetLocalizedResource(), library.Name);
						libraryName = library.Name;
					}
					allNames = names;
					ApplyInbox(inbox, answered: version != writeVersion);
					// On a first load they are on screen already, and may have been answered since.
					if (!firstLoad)
					{
						ApplyFaces(faces, people, pending);
						UpdateFolders();
					}
					OnInboxChanged();
					// After the faces: a group picture shows the faces of the people in it.
					if (groups is not null)
						SetGroups(groups);
					LoadReview(keepOrder: !regroupReview);
					regroupReview = false;
					BuildFilters(lastPeople);
					ApplyFilter(keepOrder: true);
					if (firstLoad)
						ApplyFocus(last: true);
					OnPropertyChanged(nameof(CanSort));
				});
				lateLoads = 0;
				if (firstLoad)
					_ = ForgetMissingAsync();
				// An answer from before (the last run, or before new files arrived): brought up to date in place.
				if (api.KeptReplies != keptBefore)
					_ = RefreshAsync();
			}
			// Busy, not broken: what is on screen stays, and it is asked for again, twice at most.
			catch (TimeoutException ex) when (lateLoads < 2)
			{
				lateLoads++;
				App.Logger.LogWarning(ex, "MediaMind: Who's who didn't answer in time, asking again");
				askAgain = firstLoad && IsLoading ? 1 : 2;
			}
			catch (TimeoutException ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: Who's who didn't answer in time");
				if (firstLoad && IsLoading)
					BlockingText = ex.Message;
			}
			// A failed refresh keeps the page as it is and says so.
			catch (MediaMindApiException ex) when (firstLoad)
			{
				BlockingText = ex.Message;
			}
			catch (Exception) when (firstLoad)
			{
				BlockingText = Strings.MediaMind_TeachLoadFailed.GetLocalizedResource();
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not refresh Who's who");
				// Only the engine's own words are shown: another error's text means nothing to the user.
				ShowStatus(InfoBarSeverity.Error, Strings.MediaMind_TeachLoadFailed.GetLocalizedResource(), ex is MediaMindApiException ? ex.Message : string.Empty);
			}
			finally
			{
				IsLoading = false;
				if (!quiet)
					EndActivity();
			}

			if (askAgain == 1)
				await LoadAsync(firstLoad: true, quiet);
			else if (askAgain == 2)
				_ = RefreshAsync();
		}

		private int lateLoads;

		private void ApplyFaces(TeachFacesResult faces, IReadOnlyList<TeachPerson> people, IReadOnlyList<PendingMatch> pending)
		{
			var keep = allFaces.Concat(backgroundFaces).ToDictionary(f => f.Face.FaceId);
			TeachFaceTileViewModel Tile(TeachFace f)
				=> keep.TryGetValue(f.FaceId, out var old) && old.IsSameFace(f) ? old.Update(f) : new TeachFaceTileViewModel(LibraryId, f);
			backgroundNamedFiles = faces.Faces.Where(f => f.Background && !f.IsExample && !string.IsNullOrEmpty(f.PersonName)).Select(f => f.FileId).ToHashSet();
			backgroundFaces = faces.Faces.Where(f => f.Background && !f.IsExample && !string.IsNullOrEmpty(f.PersonName)).Select(Tile).ToList();
			allFaces = faces.Faces.Where(f => !f.Background || f.IsExample).Select(Tile).ToList();
			lastPeople = people;
			lastPending = pending;
		}

		// A person's count beside their name: the files their page lists (group pictures of a
		// member are answered in Group pictures, not on their page).
		private int FilesOfPerson(TeachPerson p, long id, IEnumerable<TeachFaceTileViewModel> here)
		{
			HashSet<string> groupPaths = p.Guest ? [] : GroupPathsOf(p.Name);
			return here.Where(f => f.Face.PersonId == id && !AlreadyHome(f.Face.Path) && !groupPaths.Contains(Posix(f.Face.Path)))
				.Select(f => f.Face.FileId).Distinct().Count();
		}

		// Opened from a Suggestions entry: show what it was about (Utils/MediaMind/WhosWhoFocus.cs).
		private Utils.MediaMind.WhosWhoFocus.Focus? focus;

		// `last`: the whole page has arrived; before that a row may still be on its way.
		private void ApplyFocus(bool last)
		{
			if (focus is not { } f)
				return;
			if (last)
				focus = null;
			var row = Filters.FirstOrDefault(r => !r.IsHeader && r.Key == f.FilterKey)
				?? (f.Name.Length > 0
					? Filters.FirstOrDefault(r => r.Kind == TeachFilterKind.Person && string.Equals(r.Name, f.Name, StringComparison.CurrentCultureIgnoreCase))
					: null);
			if (row is null)
				return;
			focus = null;
			SelectedFilter = row;
			if (f.Section > 0)
				Section = f.Section;
		}

		private void BuildFilters(IReadOnlyList<TeachPerson> people)
		{
			var previous = SelectedFilter;
			var rows = new List<TeachFilterItem> { TeachFilterItem.ForReview(Review.Items.Count) };
			if (Groups.Count > 0)
				rows.Add(TeachFilterItem.ForGroups(Groups.Count));
			if (allNoFaces.Count > 0)
				rows.Add(TeachFilterItem.ForNoFaces(allNoFaces.Count));
			if (IgnoredFiles.Count > 0)
				rows.Add(TeachFilterItem.ForIgnored(IgnoredFiles.Count));
			var sorted = SortedFiles();
			var here = allFaces.Where(f => InFolder(f.Face.Path)).ToList();
			var noOne = here.Where(f => string.IsNullOrEmpty(f.Face.PersonName) && !sorted.Contains(f.Face.FileId)).ToList();
			rows.Add(TeachFilterItem.NoOneNamed(noOne.Select(f => f.Face.FileId).Distinct().Count()));
			rows.Add(TeachFilterItem.Others(here.Count(f => string.IsNullOrEmpty(f.Face.PersonName)) - noOne.Count));
			rows.Add(TeachFilterItem.All(here.Count));
			int FilesOf(TeachPerson p) => p.PersonId is long id
				? FilesOfPerson(p, id, here)
				: 0;
			TeachFilterItem ForPerson(TeachPerson p) => TeachFilterItem.ForPerson(p, FilesOf(p));
			if (IsInbox)
				AddInboxPeople(rows, people, ForPerson);
			else
			{
				if (GroupsReady.Count > 0)
					rows.Add(TeachFilterItem.ForGroupsReady(GroupsReady.Count));
				foreach (var p in people.Where(p => !p.Guest))
					rows.Add(ForPerson(p));
			}
			// Guests are only the people with files in the folder on screen. Names from other folders
			// still come from the engine (names to type, faces to match against), but a name with no
			// file here is not a guest of this folder and is not listed.
			List<TeachPerson> guests = IsInbox ? [] : people.Where(p => p.Guest && FilesOf(p) > 0).ToList();
			if (guests.Count > 0)
			{
				rows.Add(TeachFilterItem.GuestsHeader());
				foreach (var p in guests)
					rows.Add(ForPerson(p));
			}

			Filters.SyncTo(rows, f => f.Key, (old, fresh) => old.TakeDetail(fresh));
			reviewFilter = Filters[0];

			PersonNames.SyncTo(people.Select(p => p.Name).ToList(), n => n);
			// Typing a name suggests every name given anywhere; the list to click stays this folder's.
			AllPersonNames = people.Select(p => p.Name).Concat(allNames.Select(n => n.Name))
				.Distinct(StringComparer.CurrentCultureIgnoreCase).Order(StringComparer.CurrentCultureIgnoreCase).ToList();

			selectedFilter = Filters.FirstOrDefault(f => previous is not null && f.Key == previous.Key)
				?? Filters[1];
			OnPropertyChanged(nameof(SelectedFilter));
			OnPropertyChanged(nameof(IsReviewing));
			OnPropertyChanged(nameof(ReviewVisibility));
			OnPropertyChanged(nameof(FacesAreaVisibility));
			OnSectionsShown();
			OnPropertyChanged(nameof(GuestSplitVisibility));
			OnGroupsLineChanged();
			OnPropertyChanged(nameof(MembershipVisibility));
			OnPropertyChanged(nameof(BelongsHere));
			OnPropertyChanged(nameof(GroupsVisibility));
			OnPropertyChanged(nameof(NoFacesVisibility));
			OnPropertyChanged(nameof(IgnoredVisibility));
			OnPersonBarChanged();
		}

		private Dictionary<string, (long GroupId, int Count)> copies = [];

		// The set of copies a file (library-relative path) belongs to, if the duplicate check found one.
		public (long GroupId, int Count)? CopiesOf(string path)
			=> copies.TryGetValue(path, out var c) ? c : null;

		private TeachFilterItem? reviewFilter;

		// Set by a finished sort: the next load regroups Needs your check by person.
		private bool regroupReview;

		// Who the sort asks about for this face ("Maybe X" in a person's Check list, or its card in
		// Needs your check). The closest names leave that person out, so the viewer offers them as
		// its own Yes button.
		private string? AskedAbout(long faceId)
		{
			var tile = allFaces.FirstOrDefault(f => f.Face.FaceId == faceId);
			if (tile is not null && !string.IsNullOrEmpty(tile.Face.PersonName))
				return null;
			if (tile is { Suggestion: { Length: > 0 } suggested })
				return suggested;
			return Review.Items.FirstOrDefault(i => i.FaceIds.Contains(faceId))?.Match.PersonName is { Length: > 0 } name ? name : null;
		}

		private IEnumerable<TeachFaceTileViewModel> ExamplesOf(long? personId)
			=> allFaces.Where(f => f.Face.PersonId == personId && f.IsExample).OrderByDescending(f => f.Face.Width);

		public void OnLeaving()
			=> ReleaseJobsToStrip();

		// A decision in the review tab: the face joins a person (and becomes an example) or stays
		// unnamed. Sorting with the new examples waits for Sort people now.
		private void OnReviewDecided(long faceId, long? personId, string? name)
		{
			var tile = allFaces.FirstOrDefault(f => f.Face.FaceId == faceId);
			tile?.Update(tile.Face with { PersonId = personId ?? tile.Face.PersonId, PersonName = personId is null ? tile.Face.PersonName : name, IsExample = personId is not null });
			reviewFilter?.SetCount(Review.Items.Count);
			// Someone new joins the people list at once.
			if (personId is long id && !lastPeople.Any(p => p.PersonId == id))
				refreshWanted = true;
		}

		private void OnFaceIgnored(long faceId)
		{
			allFaces.RemoveAll(f => f.Face.FaceId == faceId);
			reviewFilter?.SetCount(Review.Items.Count);
			ApplyFilter(keepOrder: true);
		}

		// After "Ignore this file": its faces leave every list here, and the Ignored files tab shows it.
		public Task IgnoreReviewFilesAsync() => Review.IgnoreFilesAsync(OnFilesIgnored);

		private void OnFilesIgnored(IReadOnlyList<string> absPaths)
		{
			var gone = absPaths.ToHashSet(StringComparer.OrdinalIgnoreCase);
			allFaces.RemoveAll(f => gone.Contains(f.Face.AbsPath));
			reviewFilter?.SetCount(Review.Items.Count);
			ApplyFilter(keepOrder: true);
			_ = RefreshAsync();
		}

		public void OnFileDeleted(string absPath)
		{
			allFaces.RemoveAll(f => string.Equals(f.Face.AbsPath, absPath, StringComparison.OrdinalIgnoreCase));
			reviewFilter?.SetCount(Review.Items.Count);
			ApplyFilter(keepOrder: true);
			// The file's other faces and questions leave the index too, so they are never asked.
			_ = ForgetMissingAsync([absPath]);
		}

		private void BuildFolders()
		{
			Folders.Clear();
			var all = new TeachFolderOption(string.Empty, Strings.MediaMind_TeachAllFolders.GetLocalizedResource());
			Folders.Add(all);
			foreach (var g in allFaces.GroupBy(f => f.Folder).OrderBy(g => g.Key, StringComparer.OrdinalIgnoreCase))
			{
				if (g.Key.Length == 0)
					continue;
				Folders.Add(new TeachFolderOption(g.Key, $"{g.Key}  ({g.Count()})"));
			}

			var start = initialUnder.Trim('/');
			selectedFolder = start.Length == 0
				? all
				: Folders.FirstOrDefault(o => o.Path.Equals(start, StringComparison.OrdinalIgnoreCase))
					?? AddFolder(new TeachFolderOption(start, start));
			OnPropertyChanged(nameof(SelectedFolder));
		}

		// Folders whose faces came (a scan, a folder no longer ignored) or went (one ignored). The list
		// is changed in place, never rebuilt: that would drop the folder picked in it.
		private void UpdateFolders()
		{
			var groups = allFaces.GroupBy(f => f.Folder).ToList();
			for (var i = Folders.Count - 1; i > 0; i--)
				if (Folders[i] != SelectedFolder && !groups.Any(g => g.Key.Equals(Folders[i].Path, StringComparison.OrdinalIgnoreCase)))
					Folders.RemoveAt(i);
			foreach (var g in groups)
			{
				if (g.Key.Length == 0 || Folders.Any(o => o.Path.Equals(g.Key, StringComparison.OrdinalIgnoreCase)))
					continue;
				var at = 1;
				while (at < Folders.Count && StringComparer.OrdinalIgnoreCase.Compare(Folders[at].Path, g.Key) < 0)
					at++;
				Folders.Insert(at, new TeachFolderOption(g.Key, $"{g.Key}  ({g.Count()})"));
			}
		}

		private TeachFolderOption AddFolder(TeachFolderOption option)
		{
			Folders.Insert(1, option);
			return option;
		}

		// `keepOrder`: the same view after an answer or a refresh. What is gone leaves, what is new
		// joins at the end, nothing else moves and the selection stays.
		private void ApplyFilter(bool keepOrder = false)
		{
			var filter = SelectedFilter;
			if (filter is null)
				return;

			var q = allFaces.Where(f => InFolder(f.Face.Path));
			var sorted = filter.Kind is TeachFilterKind.NoOneNamed or TeachFilterKind.Others ? SortedFiles() : [];
			if (filter.Kind == TeachFilterKind.Person)
				q = PersonFiles(filter, q);
			if (filter.Kind == TeachFilterKind.GroupsReady)
				q = TilesOf(GroupsReady);
			UpdateGuestSplit(filter);
			q = filter.Kind switch
			{
				TeachFilterKind.NoOneNamed => q.Where(f => string.IsNullOrEmpty(f.Face.PersonName) && !sorted.Contains(f.Face.FileId)),
				TeachFilterKind.Others => q.Where(f => string.IsNullOrEmpty(f.Face.PersonName) && sorted.Contains(f.Face.FileId)),
				TeachFilterKind.Review or TeachFilterKind.Groups or TeachFilterKind.Ignored => [],
				_ => q,
			};
			// Examples first, then the largest (clearest) faces: the best picks sit on top.
			var list = q.OrderByDescending(f => f.IsExample).ThenByDescending(f => f.Face.Width).ToList();
			if (keepOrder)
			{
				var wanted = list.ToHashSet();
				var staying = VisibleFaces.Where(wanted.Contains).ToList();
				var known = staying.ToHashSet();
				VisibleFaces.SyncTo([.. staying, .. list.Where(f => !known.Contains(f))], f => f);
				SetSelection(selected.Where(wanted.Contains).ToList());
				OnVisibleFacesChanged();
			}
			else
			{
				// A new list means the grid drops its selection; mirror that here.
				SetSelection([]);
				VisibleFaces = new(list);
			}
			Viewer.SetList(VisibleFaces.ToList());

			EmptyText = filter.Kind switch
			{
				TeachFilterKind.NoOneNamed => Strings.MediaMind_TeachEmptyNoOne.GetLocalizedResource(),
				TeachFilterKind.Others => Strings.MediaMind_TeachEmptyOthers.GetLocalizedResource(),
				TeachFilterKind.Person when filter.PersonId is null
					=> Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachEmptyElsewhere.GetLocalizedResource(), filter.Name),
				TeachFilterKind.Person when SectionsActive && section == 1 => Strings.MediaMind_TeachEmptyCheck.GetLocalizedResource(),
				TeachFilterKind.Person when SectionsActive && section == 2 => Strings.MediaMind_TeachEmptyOtherFaces.GetLocalizedResource(),
				TeachFilterKind.Person when SectionsActive && section == 3 => Strings.MediaMind_TeachEmptyConfirm.GetLocalizedResource(),
				TeachFilterKind.Person when guestSplitShown && guestPart == 0
					=> Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachEmptyGuestWith.GetLocalizedResource(), filter.Name),
				TeachFilterKind.Person when guestSplitShown
					=> Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachEmptyGuestOnly.GetLocalizedResource(), filter.Name),
				TeachFilterKind.Person when SectionsActive
					=> Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachEmptyReady.GetLocalizedResource(), filter.Name),
				TeachFilterKind.Person => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachEmptyPerson.GetLocalizedResource(), filter.Name),
				_ => Strings.MediaMind_TeachEmptyAll.GetLocalizedResource(),
			};
		}

		private HashSet<long> backgroundNamedFiles = [];

		// The named background faces themselves: the tile of a file that has no clearer face of anyone (TilesOf).
		private List<TeachFaceTileViewModel> backgroundFaces = [];

		// Files in which someone already has a name: their other faces need nothing from the user.
		private HashSet<long> SortedFiles()
			=> allFaces.Where(f => !string.IsNullOrEmpty(f.Face.PersonName)).Select(f => f.Face.FileId).Concat(backgroundNamedFiles).ToHashSet();

		public void SetSelection(IEnumerable<TeachFaceTileViewModel> items)
		{
			selected = items.ToList();
			SelectedCount = selected.Count;
			anySelectedIsExample = selected.Any(s => s.IsExample);
			OnPropertyChanged(nameof(RemoveExamplesVisibility));
			OnPropertyChanged(nameof(IgnoreVisibility));
			OnPropertyChanged(nameof(NotThemVisibility));
			OnPropertyChanged(nameof(NotThemText));
		}

		public Task<bool> NameSelectedAsync(string name)
			=> NameFacesAsync(FaceIdsOf(selected), name);

		// Shown at once; the engine is told behind. A failure puts the page right again.
		private async Task<bool> NameFacesAsync(IReadOnlyList<long> faceIds, string name)
		{
			name = string.Join(' ', name.Split(' ', StringSplitOptions.RemoveEmptyEntries));
			if (name.Length == 0 || faceIds.Count == 0)
				return false;

			var existing = Filters.FirstOrDefault(f => f.Kind == TeachFilterKind.Person && f.PersonId is not null
				&& string.Equals(f.Name, name, StringComparison.CurrentCultureIgnoreCase));
			var ids = faceIds.ToHashSet();
			return await RunAsync(Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityNaming.GetLocalizedResource(), name), async api =>
			{
				await api.Teach.AddExamplesAsync(LibraryId, faceIds, existing?.PersonId, existing is null ? name : null);
				ShowStatus(InfoBarSeverity.Success,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachNamedTitle.GetLocalizedResource(), faceIds.Count, name),
					Strings.MediaMind_TeachNamedMessage.GetLocalizedResource());
			}, optimistic: () => ShowFaces(ids, f => f with { PersonId = existing?.PersonId, PersonName = name, IsExample = true }));
		}

		private void ShowFaces(HashSet<long> ids, Func<TeachFace, TeachFace> change)
		{
			foreach (var tile in allFaces.Concat(backgroundFaces).Where(f => ids.Contains(f.Face.FaceId)))
				tile.Update(change(tile.Face));
			BuildFilters(lastPeople);
			ApplyFilter(keepOrder: true);
		}

		public Task NotThemSelectedAsync()
			=> NotThemAsync(FaceIdsOf(selected), NotThemText);

		public Task NotThemAsync(IReadOnlyList<long> ids, string said)
			=> RunAsync(said, async api =>
			{
				await api.Teach.NotThemAsync(LibraryId, ids);
				// The lists of people and their counts follow on the next refresh.
				refreshWanted = true;
				ShowStatus(InfoBarSeverity.Success,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachClearedTitle.GetLocalizedResource(), ids.Count),
					Strings.MediaMind_TeachClearedMessage.GetLocalizedResource());
			}, optimistic: () => ShowFaces(ids.ToHashSet(), f => f with { PersonId = null, PersonName = null, IsExample = false }));

		// Renamed or un-named in a "People in this ..." strip: the tiles follow at once, the
		// counts and lists on the next refresh.
		private void OnFaceCorrected(FaceCorrection correction)
		{
			if (correction.Removed)
			{
				var gone = correction.FaceIds.ToHashSet();
				allFaces.RemoveAll(f => gone.Contains(f.Face.FaceId));
				BuildFilters(lastPeople);
				ApplyFilter(keepOrder: true);
				_ = RefreshAsync();
				return;
			}
			var name = correction.Name;
			ShowFaces(correction.FaceIds.ToHashSet(), f => f with
			{
				PersonId = lastPeople.FirstOrDefault(p => string.Equals(p.Name, name, StringComparison.CurrentCultureIgnoreCase))?.PersonId,
				PersonName = name,
				IsExample = name is not null,
			});
			_ = RefreshAsync();
		}

		public Task RemoveSelectedExamplesAsync()
		{
			var ids = FaceIdsOf(selected.Where(f => f.IsExample));
			return RunAsync(Strings.MediaMind_ActivityRemovingExamples.GetLocalizedResource(), async api =>
			{
				await api.Teach.RemoveExamplesAsync(LibraryId, ids);
				ShowStatus(InfoBarSeverity.Informational,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachRemovedTitle.GetLocalizedResource(), ids.Count), string.Empty);
			}, optimistic: () => ShowFaces(ids.ToHashSet(), f => f with { PersonId = null, PersonName = null, IsExample = false }));
		}

		// Faces nobody should be asked about (strangers, posters): they leave the page and stay out
		// after rescans. The file is untouched. Examples are removed first, so none points at nothing.
		public Task IgnoreSelectedAsync()
			=> IgnoreAsync(FaceIdsOf(selected.Where(f => !f.IsExample)));

		public Task IgnoreTileAsync(TeachFaceTileViewModel tile)
			=> IgnoreAsync([tile.Face.FaceId]);

		private Task IgnoreAsync(List<long> ids)
		{
			return RunAsync(Strings.MediaMind_ActivityIgnoringFaces.GetLocalizedResource(), async api =>
			{
				var ignored = new HashSet<long>();
				foreach (var face in ids.Where(id => !ignored.Contains(id)))
					foreach (var id in (await api.Persons.RejectFaceAsync(LibraryId, face)).FaceIds)
						ignored.Add(id);
				ShowStatus(InfoBarSeverity.Success,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachIgnoredTitle.GetLocalizedResource(), ids.Count),
					Strings.MediaMind_TeachIgnoredMessage.GetLocalizedResource());
			}, optimistic: () =>
			{
				allFaces.RemoveAll(f => ids.Contains(f.Face.FaceId));
				BuildFilters(lastPeople);
				ApplyFilter(keepOrder: true);
			});
		}

		public Task SortAsync()
			=> RunAsync(Strings.MediaMind_TeachSorting.GetLocalizedResource(), async api =>
			{
				var job = await FollowJobAsync(api, await api.Teach.StartApplyAsync(LibraryId), cancelable: false);
				if (job.State != "succeeded" || ResultAs(job, MediaMindJsonContext.Default.TeachApplyResult) is not { } result)
					throw new InvalidOperationException(string.IsNullOrEmpty(job.Error) ? job.State : job.Error);
				regroupReview = true;
				var people = string.Join(", ", result.People.Where(p => p.Files > 0).Select(p =>
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachSortedPerson.GetLocalizedResource(), p.Name, p.Files)));
				var review = result.Pending > 0
					? " " + Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachSortedReview.GetLocalizedResource(), result.Pending)
					: string.Empty;
				ShowStatus(InfoBarSeverity.Success, Strings.MediaMind_TeachSortedTitle.GetLocalizedResource(), people + "." + review);

				// Both surfaces a sort changes: person tiles (new counts) and Suggestions (new questions).
				_ = App.PeopleManager.RefreshAsync();
				_ = Ioc.Default.GetRequiredService<SuggestionsViewModel>().RefreshAsync();
			}, queue: "sort");

		// Does `action` without holding up the page; true when it worked. `optimistic` shows the
		// result at once. `queue` marks work on files or a sort: it waits its turn behind earlier
		// ones (LibraryQueue), and the same key can't be asked for twice meanwhile. `activity` is
		// the bottom bar's title while queued work runs.
		private async Task<bool> RunAsync(string activity, Func<MediaMindApiClient, Task> action, Action? optimistic = null, string? queue = null)
		{
			var waits = false;
			if (queue is not null)
			{
				waits = LibraryQueue.IsBusy(LibraryId);
				if (!LibraryQueue.TryClaim(LibraryId, queue))
					return false;
				// The move buttons say it is waiting from this click on.
				OnUi(OnInboxChanged);
			}
			else
				BeginWrite();
			Working(1);
			if (waits)
				ShowStatus(InfoBarSeverity.Informational, Strings.MediaMind_TeachQueuedTitle.GetLocalizedResource(), activity);

			async Task Do()
			{
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_TeachEngineDown.GetLocalizedResource());
				await action(api);
			}

			var queued = false;
			try
			{
				optimistic?.Invoke();
				if (queue is null)
					await Do();
				else
				{
					queued = true;
					await LibraryQueue.RunAsync(LibraryId, queue, async () =>
					{
						var carded = !left;
						if (carded)
							BeginActivity(activity);
						try
						{
							await Do();
						}
						finally
						{
							if (carded)
								EndActivity();
						}
					});
				}
				return true;
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: Who's who action failed");
				ShowStatus(InfoBarSeverity.Error, Strings.MediaMind_TeachActionFailed.GetLocalizedResource(), ex.Message);
				return false;
			}
			finally
			{
				if (queue is not null && !queued)
					LibraryQueue.Release(LibraryId, queue);
				Working(-1);
				if (queue is null)
				{
					refreshWanted = true;
					EndWrite();
				}
				else
				{
					OnUi(OnInboxChanged);
					_ = RefreshAsync();
				}
			}
		}

		private int statusVersion;

		// The message floats over the bottom of the page, so a result closes by itself after a few
		// seconds; an error stays until the user closes it.
		// A move left copies behind: the message leads to Duplicates.
		public Visibility StatusCopiesVisibility { get; private set; } = Visibility.Collapsed;

		// With `undo`, the message offers Undo for the move it reports and stays until closed.
		private void ShowStatus(InfoBarSeverity severity, string title, string message, bool undo = false, bool copies = false)
		{
			MainWindow.Instance.DispatcherQueue.TryEnqueue(async () =>
			{
				StatusSeverity = severity;
				StatusTitle = title;
				StatusMessage = message;
				statusUndo = undo;
				OnPropertyChanged(nameof(StatusUndoVisibility));
				StatusCopiesVisibility = copies ? Visibility.Visible : Visibility.Collapsed;
				OnPropertyChanged(nameof(StatusCopiesVisibility));
				StatusOpen = true;
				var version = ++statusVersion;
				if (undo || copies || severity is InfoBarSeverity.Error or InfoBarSeverity.Warning)
					return;
				// Long enough to read, then gone (2026-10-12: 8 seconds per answer piled up).
				await Task.Delay(TimeSpan.FromSeconds(Math.Clamp(1.5 + (title.Length + message.Length) / 30.0, 2.5, 6)));
				if (version == statusVersion)
					StatusOpen = false;
			});
		}
	}

	public enum TeachFilterKind { Review, Groups, NoFaces, NoOneNamed, Others, All, Person, GuestsHeader, Ignored, GroupsReady }

	// One row of the left pane: "Faces without a name", "All faces", or a person.
	public sealed partial class TeachFilterItem : ObservableObject
	{
		public TeachFilterKind Kind { get; private init; }

		public string Key { get; private init; } = string.Empty;

		public string Name { get; private init; } = string.Empty;

		public long? PersonId { get; private init; }

		public bool IsElsewhereOnly => Kind == TeachFilterKind.Person && PersonId is null;

		public bool IsGuest { get; private init; }

		// The "Guests" label row: not a filter, never selected.
		public bool IsHeader => Kind == TeachFilterKind.GuestsHeader;

		public double RowOpacity => IsHeader ? 0.7 : 1.0;

		public Thickness RowPadding => IsHeader ? new(0, 16, 0, 4) : new(0, 8, 0, 8);

		// Lines the label up with the pane's "People" header, which has no icon column.
		public Thickness RowMargin => IsHeader ? new(-28, 0, 0, 0) : new(0);

		public Windows.UI.Text.FontWeight NameWeight => IsHeader ? Microsoft.UI.Text.FontWeights.SemiBold : Microsoft.UI.Text.FontWeights.Normal;

		// Pictures with two or more named people: each can only go one place, so the user picks.
		public static TeachFilterItem ForNoFaces(int count) => new()
		{
			Kind = TeachFilterKind.NoFaces,
			Key = "nofaces",
			Name = Strings.MediaMind_NoFacesTab.GetLocalizedResource(),
			Detail = Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFacesDetail.GetLocalizedResource(), count),
			Glyph = "\uE91B",
		};

		// Files the user chose to ignore: none of their faces count, and they can all be moved at once.
		public static TeachFilterItem ForIgnored(int count) => new()
		{
			Kind = TeachFilterKind.Ignored,
			Key = "ignored",
			Name = Strings.MediaMind_IgnoredTab.GetLocalizedResource(),
			Detail = Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFacesDetail.GetLocalizedResource(), count),
			Glyph = "\uED1A",
		};

		public static TeachFilterItem ForGroups(int count) => new()
		{
			Kind = TeachFilterKind.Groups,
			Key = "groups",
			Name = Strings.MediaMind_TeachGroupsTab.GetLocalizedResource(),
			Detail = Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachGroupsDetail.GetLocalizedResource(), count),
			Glyph = "",
		};

		// Group pictures a saved choice has a folder for: ready to move, and on nobody's page.
		public static TeachFilterItem ForGroupsReady(int count) => new()
		{
			Kind = TeachFilterKind.GroupsReady,
			Key = "groupsready",
			Name = Strings.MediaMind_TeachGroupsReadyTab.GetLocalizedResource(),
			Detail = Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachLooseReady.GetLocalizedResource(), count),
			Glyph = "\uE8DE",
		};

		// A label row in the people list ("Ready to move", "Needs a folder"): not a filter.
		public static TeachFilterItem Header(string name, string detail) => new()
		{
			Kind = TeachFilterKind.GuestsHeader,
			Key = "h" + name,
			Name = name,
			Detail = detail,
			Glyph = string.Empty,
		};

		// A refresh keeps the row on screen and takes only its new text.
		public bool TakeDetail(TeachFilterItem fresh)
		{
			if (fresh.Kind != Kind || fresh.Name != Name || fresh.IsGuest != IsGuest || fresh.PersonId != PersonId)
				return false;
			Detail = fresh.Detail;
			return true;
		}

		public TeachFilterItem WithDetail(string value)
		{
			Detail = value;
			return this;
		}

		// Screen readers (and the automation channel) name a list row by this.
		public override string ToString() => Name;

		public static TeachFilterItem GuestsHeader() => new()
		{
			Kind = TeachFilterKind.GuestsHeader,
			Key = "guests",
			Name = Strings.MediaMind_TeachGuestsHeader.GetLocalizedResource(),
			Detail = Strings.MediaMind_TeachGuestsDetail.GetLocalizedResource(),
			Glyph = string.Empty,
		};

		private string detail = string.Empty;
		public string Detail
		{
			get => detail;
			private set => SetProperty(ref detail, value);
		}

		public static TeachFilterItem ForReview(int count)
		{
			var item = new TeachFilterItem
			{
				Kind = TeachFilterKind.Review,
				Key = "review",
				Name = Strings.MediaMind_ReviewTab.GetLocalizedResource(),
				Glyph = "",
			};
			item.SetCount(count);
			return item;
		}

		public void SetNoFaceCount(int count)
			=> Detail = Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFacesDetail.GetLocalizedResource(), count);

		public void SetCount(int count)
			=> Detail = count > 0
				? Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachFaceCount.GetLocalizedResource(), count)
				: Strings.MediaMind_ReviewNothing.GetLocalizedResource();

		public string Glyph { get; private init; } = "";

		// Faces in files where nobody is named yet: the real to-do, counted in files.
		public static TeachFilterItem NoOneNamed(int files) => new()
		{
			Kind = TeachFilterKind.NoOneNamed,
			Key = "noone",
			Name = Strings.MediaMind_TeachFilterNoOne.GetLocalizedResource(),
			Detail = Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachFileCount.GetLocalizedResource(), files),
			Glyph = "",
		};

		// Unnamed faces in files that already have someone named (background, crowds, other
		// frames, the first scan's leftover groups): shown for completeness, not as work.
		public static TeachFilterItem Others(int faces) => new()
		{
			Kind = TeachFilterKind.Others,
			Key = "others",
			Name = Strings.MediaMind_TeachFilterOthers.GetLocalizedResource(),
			Detail = Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachOthersDetail.GetLocalizedResource(), faces),
			Glyph = "",
		};

		public static TeachFilterItem All(int count) => new()
		{
			Kind = TeachFilterKind.All,
			Key = "all",
			Name = Strings.MediaMind_TeachFilterAll.GetLocalizedResource(),
			Detail = Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachFaceCount.GetLocalizedResource(), count),
			Glyph = "",
		};

		// "557 files, 301 examples": what is sorted here first, then what it learns from.
		public static TeachFilterItem ForPerson(TeachPerson p, int files) => new()
		{
			Kind = TeachFilterKind.Person,
			Key = p.PersonId is long id ? $"p{id}" : $"n{p.Name}",
			Name = p.Name,
			PersonId = p.PersonId,
			IsGuest = p.Guest,
			Detail = (files > 0 ? Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachFileCount.GetLocalizedResource(), files) + ", " : string.Empty) + p.ExamplesHere switch
			{
				0 when p.ExamplesElsewhere > 0 => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachExamplesElsewhere.GetLocalizedResource(), p.ExamplesElsewhere),
				0 => Strings.MediaMind_TeachNoExamples.GetLocalizedResource(),
				_ when p.ExamplesElsewhere > 0 => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachExamplesBoth.GetLocalizedResource(), p.ExamplesHere, p.ExamplesElsewhere),
				_ => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachExamplesHere.GetLocalizedResource(), p.ExamplesHere),
			},
		};
	}

	public sealed record TeachFolderOption(string Path, string Label);

	// One face crop in the grid. The thumbnail loads only when the tile is realized
	// (TeachPage's ContainerContentChanging), so thousands of faces cost nothing up front.
	public sealed partial class TeachFaceTileViewModel : ObservableObject
	{
		private static readonly SemaphoreSlim ThumbnailGate = new(6);

		private readonly string libraryId;
		private bool thumbnailRequested;

		public TeachFace Face { get; private set; }

		public string Folder { get; private set; }

		public string FileName => SystemIO.Path.GetFileName(Face.Path);

		public bool IsExample => Face.IsExample;

		public Visibility ExampleBadgeVisibility => Face.IsExample ? Visibility.Visible : Visibility.Collapsed;

		public Visibility VideoBadgeVisibility => Face.Kind == "video" ? Visibility.Visible : Visibility.Collapsed;

		// Who the sort doubts this unnamed face is, shown under it in a person's Check list.
		public string? Hint { get; set; }

		// That person's name alone (Hint is the "Maybe X" text); null when nobody is suggested.
		public string? Suggestion { get; set; }

		public bool Removable { get; set; }

		public Visibility RemoveVisibility => Removable ? Visibility.Visible : Visibility.Collapsed;

		public string NameText => Face.PersonName ?? Hint ?? Strings.MediaMind_TeachNoName.GetLocalizedResource();

		public double NameOpacity => Face.PersonName is null ? 0.6 : 1.0;

		public string ToolTip => $"{Face.Path}";

		// The tile's accessible name (screen readers read the item, not its template).
		public override string ToString() => $"{NameText}, {FileName}";

		private BitmapImage? thumbnail;
		public BitmapImage? Thumbnail
		{
			get => thumbnail;
			private set => SetProperty(ref thumbnail, value);
		}

		public TeachFaceTileViewModel(string libraryId, TeachFace face)
		{
			this.libraryId = libraryId;
			Face = face;
			Folder = FolderOf(face.Path);
		}

		internal static string FolderOf(string path)
		{
			path = path.Replace('\\', '/');
			var i = path.LastIndexOf('/');
			return i > 0 ? path[..i] : string.Empty;
		}

		// A rescan reuses face ids: the same id can be another face, whose thumbnail must not be this one.
		public bool IsSameFace(TeachFace face)
			=> face.Path == Face.Path && face.FrameNo == Face.FrameNo && face.Width == Face.Width;

		public TeachFaceTileViewModel Update(TeachFace face)
		{
			Face = face;
			Folder = FolderOf(face.Path);
			OnPropertyChanged(nameof(IsExample));
			OnPropertyChanged(nameof(ExampleBadgeVisibility));
			OnPropertyChanged(nameof(NameText));
			OnPropertyChanged(nameof(NameOpacity));
			return this;
		}

		public void EnsureThumbnail()
		{
			if (thumbnailRequested)
				return;
			thumbnailRequested = true;
			_ = LoadThumbnailAsync();
		}

		private async Task LoadThumbnailAsync()
		{
			await ThumbnailGate.WaitAsync();
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				var bytes = await engine.Api.Persons.FaceThumbnailAsync(libraryId, Face.FaceId, 192);
				var bitmap = await bytes.ToBitmapAsync();
				if (bitmap is not null)
					await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => Thumbnail = bitmap);
			}
			// Best-effort: the tile keeps its placeholder glyph.
			catch (Exception)
			{
				thumbnailRequested = false;
			}
			finally
			{
				ThumbnailGate.Release();
			}
		}
	}
}
