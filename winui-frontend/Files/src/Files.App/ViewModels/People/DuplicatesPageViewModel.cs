// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.ViewModels.UserControls.MediaMind;
using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.ViewModels.People
{
	// MediaMind: "Duplicates" — copies of the same photo or video in a scanned library, one set
	// at a time: the copies side by side, one marked to keep, the others go (Recycle Bin where
	// the drive has one; every removal is in the engine's manifest). Found by every Scan for
	// People (its first stage) or by a duplicates-only check, which this page starts by itself when
	// the folder has never been checked (no face scan needed). Backend: api/routes/duplicates.py.
	// Navigated via "duplicates:{libraryId}:{groupId}:{under}" or "duplicates:::{folderPath}".
	public sealed partial class DuplicatesPageViewModel : ObservableObject
	{
		public string LibraryId { get; }

		public string UnscannedFolder { get; }

		private readonly string under;
		private readonly long? focusGroupId;
		private string libraryRoot = string.Empty;
		private bool recycleBin = true;
		private string? scanJobId;
		private string scanLibraryId = string.Empty;

		// Every set found; Groups is the part the Exact / Look alike switch shows.
		private List<DuplicateGroupViewModel> allGroups = [];

		public ObservableCollection<DuplicateGroupViewModel> Groups { get; } = [];

		private bool showExact = true;
		public bool ShowExact
		{
			get => showExact;
			set
			{
				if (SetProperty(ref showExact, value))
				{
					OnPropertyChanged(nameof(SelectAllVisibility));
					ApplyMode();
				}
			}
		}

		public string ExactLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_DupModeExact.GetLocalizedResource(), allGroups.Count(g => g.IsExact));

		public string LookAlikeLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_DupModeLookAlike.GetLocalizedResource(), allGroups.Count(g => !g.IsExact));

		// ---- Kept up to date while it shows ----

		private string version = string.Empty;
		private bool refreshing;
		private int fullReads;
		private DateTimeOffset nextRefresh;

		// Sets answered here whose removal is still running: the engine still lists them meanwhile.
		private readonly HashSet<long> answering = [];

		// Asked every few seconds by the page: a new copy that arrived, a file deleted or moved outside
		// the app, a drive connected or taken away. The engine answers "unchanged" unless something
		// did, and only the sets that changed are replaced, so nothing on screen moves otherwise.
		public async Task RefreshAsync()
		{
			if (refreshing || IsLoading || FirstCheck || version.Length == 0 || BlockingText.Length > 0 || DateTimeOffset.UtcNow < nextRefresh)
				return;
			refreshing = true;
			var reads = fullReads;
			var asked = DateTimeOffset.UtcNow;
			try
			{
				if (await ApiAsync() is not { } api)
					return;
				var found = await api.Duplicates.ListAsync(LibraryId, under: under, known: version);
				if (IsLoading || reads != fullReads)
					return; // the page was read whole meanwhile, and that has the last word
				if (!found.Unchanged)
				{
					version = found.Version;
					Merge(found.Groups);
				}
				foreach (var g in Groups)
					g.Members[0].RetryThumbnail();
				foreach (var m in Current?.Members ?? [])
					m.RetryThumbnail();
			}
			// The engine restarting, or a drive that stopped answering: what is shown stays, and the
			// next round asks again.
			catch (Exception ex)
			{
				App.Logger.LogDebug(ex, "MediaMind: Duplicates could not be read again");
			}
			finally
			{
				refreshing = false;
				// A slow vault is asked less often: never more than a tenth of the time.
				nextRefresh = DateTimeOffset.UtcNow + (DateTimeOffset.UtcNow - asked) * 10;
			}
		}

		// Raised before sets in the list are replaced: the list forgets a replaced item was selected,
		// so the page puts Selection back once it has settled.
		public event EventHandler? ListChanging;

		public IReadOnlyList<DuplicateGroupViewModel> Selection => selection;

		private void Merge(IReadOnlyList<DuplicateGroup> found)
		{
			ListChanging?.Invoke(this, EventArgs.Empty);
			var shown = allGroups.ToDictionary(g => g.Group.Id);
			var replaced = new Dictionary<DuplicateGroupViewModel, DuplicateGroupViewModel>();
			var fresh = new List<DuplicateGroupViewModel>();
			foreach (var group in WithoutDeleted(found).Where(g => InScope(g) && !answering.Contains(g.Id)))
			{
				shown.TryGetValue(group.Id, out var was);
				if (was is not null && was.Shows(group))
				{
					fresh.Add(was);
					continue;
				}
				var now = new DuplicateGroupViewModel(LibraryId, libraryRoot, group);
				if (was is not null)
				{
					now.KeepAsIn(was);
					replaced[was] = now;
				}
				fresh.Add(now);
			}

			var wasEmpty = allGroups.Count == 0;
			var at = Current is null ? 0 : Math.Max(0, Groups.IndexOf(Current));
			var chosen = selection.Select(g => replaced.TryGetValue(g, out var now) ? now : g).Where(fresh.Contains).ToList();
			allGroups = Sorted(fresh);
			if (wasEmpty && allGroups.Count > 0 && allGroups.All(g => g.IsExact != ShowExact))
			{
				showExact = !ShowExact;
				OnPropertyChanged(nameof(ShowExact));
			}

			var want = allGroups.Where(g => g.IsExact == ShowExact).ToList();
			Utils.MediaMind.ListSync.SyncTo(Groups, want, g => g);
			RefreshLabels();
			chosen = chosen.Where(Groups.Contains).ToList();
			if (chosen.Count == 0 && Groups.Count > 0)
				chosen = [Groups[Math.Min(at, Groups.Count - 1)]];
			if (!chosen.SequenceEqual(selection))
				Select(chosen);
			else
				LoadAhead();
		}

		// Within each kind, the sets that free the most space first.
		private static List<DuplicateGroupViewModel> Sorted(IEnumerable<DuplicateGroupViewModel> groups)
			=> groups.OrderByDescending(g => g.Group.Files.Where(f => !f.SuggestedKeep).Sum(f => f.Size)).ThenBy(g => g.Group.Id).ToList();

		// Exact copies can be cleared in bulk: identical files, nothing to judge.
		public Visibility SelectAllVisibility => ShowExact && Groups.Count > 1 ? Visibility.Visible : Visibility.Collapsed;

		private void ApplyMode()
		{
			Groups.Clear();
			foreach (var g in allGroups.Where(g => g.IsExact == ShowExact))
				Groups.Add(g);
			OnPropertyChanged(nameof(CountText));
			OnPropertyChanged(nameof(SelectAllVisibility));
			OnPropertyChanged(nameof(DoneText));
			Select(Groups.Count > 0 ? [Groups[0]] : []);
		}

		private void RefreshLabels()
		{
			OnPropertyChanged(nameof(DoneText));
			OnPropertyChanged(nameof(ExactLabel));
			OnPropertyChanged(nameof(LookAlikeLabel));
			OnPropertyChanged(nameof(CountText));
			OnPropertyChanged(nameof(SelectAllVisibility));
		}

		// The page mirrors the list's selection here; the first selected set is shown.
		private IReadOnlyList<DuplicateGroupViewModel> selection = [];

		public void Select(IReadOnlyList<DuplicateGroupViewModel> groups)
		{
			selection = groups;
			Current = groups.Count > 0 ? groups[0] : null;
			OnPropertyChanged(nameof(KeepText));
			RaiseCanRemove();
			LoadAhead();
		}

		// The large previews of the sets that come next are fetched before they are reached: opening a
		// file on a vault takes seconds whatever its size, and those waits overlap (about 8 pictures at
		// once is the most that helps, core/drives.py). A video fills the connection the one on screen
		// plays over, so it waits until nothing else is being fetched ahead.
		private const int PreviewSize = 768;
		private const int SetsAhead = 10;
		private const int PicturesAtOnce = 8;

		private readonly HashSet<DuplicateMemberViewModel> askedAhead = [];
		private int loadingAhead;
		private bool left;

		private void LoadAhead()
		{
			while (!left && Current is { } shown)
			{
				var next = Groups.Skip(Groups.IndexOf(shown) + 1).Take(SetsAhead)
					.SelectMany(g => g.Members).FirstOrDefault(m => !m.IsOffline && !askedAhead.Contains(m));
				if (next is null || loadingAhead >= (next.IsVideo ? 1 : PicturesAtOnce))
					return;
				askedAhead.Add(next);
				_ = LoadOneAheadAsync(next);
			}
		}

		private async Task LoadOneAheadAsync(DuplicateMemberViewModel member)
		{
			loadingAhead++;
			// Never throws; one that failed is asked for again when its set is on screen.
			await member.EnsureThumbnail(PreviewSize);
			loadingAhead--;
			LoadAhead();
		}

		private List<DuplicateGroupViewModel> Targets()
			=> selection.Count > 0 ? selection.Where(Groups.Contains).ToList() : Current is null ? [] : [Current];

		private DuplicateGroupViewModel? current;
		public DuplicateGroupViewModel? Current
		{
			get => current;
			private set
			{
				if (SetProperty(ref current, value))
				{
					current?.Members.ToList().ForEach(m => m.EnsureThumbnail(PreviewSize));
					OnPropertyChanged(nameof(CanDecide));
					OnPropertyChanged(nameof(MatchText));
					OnPropertyChanged(nameof(KeepText));
					OnPropertyChanged(nameof(CompareVisibility));
					OnPropertyChanged(nameof(StudioVisibility));
					OnPropertyChanged(nameof(DoneVisibility));
					OnPropertyChanged(nameof(DoneText));
				}
			}
		}

		public bool CanDecide => Current is not null && !IsLoading;

		// A copy on a drive that isn't connected can't be compared with the others byte for byte, so
		// nothing of its set is removed until it is back. "Not duplicates" needs no file.
		public bool CanRemove => CanDecide && !Targets().Any(g => g.HasOffline);

		private void RaiseCanRemove()
			=> OnPropertyChanged(nameof(CanRemove));

		public string MatchText => Current is null
			? string.Empty
			: (Current.IsExact ? Strings.MediaMind_DupExactExplain : Current.IsLonger ? Strings.MediaMind_DupLongerExplain : Strings.MediaMind_DupLookAlikeExplain).GetLocalizedResource()
				+ (Current.HasOffline ? " " + Strings.MediaMind_DupOfflineNote.GetLocalizedResource() : string.Empty);

		public string KeepText => Current is null
			? string.Empty
			: selection.Count > 1
				? Utils.MediaMind.Counts.Format(Strings.MediaMind_DupKeepMany.GetLocalizedResource(), selection.Sum(g => g.Members.Count - g.KeeperCount), selection.Count)
				: Current.KeeperCount == Current.Members.Count
					? Utils.MediaMind.Counts.Format(Strings.MediaMind_DupKeepEvery.GetLocalizedResource(), Current.Members.Count)
					: Current.KeeperCount > 1
						? Utils.MediaMind.Counts.Format(Strings.MediaMind_DupKeepSeveral.GetLocalizedResource(), Current.KeeperCount, Current.Members.Count - Current.KeeperCount)
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_DupKeep.GetLocalizedResource(), Current.Keeper.Number, Current.Members.Count - 1);

		public string CountText => Utils.MediaMind.Counts.Format(Strings.MediaMind_DupRemaining.GetLocalizedResource(),
			Groups.Count, Groups.Sum(g => g.Frees).ToSizeString());

		public Visibility CompareVisibility => Current is null ? Visibility.Collapsed : Visibility.Visible;

		// The Studio makes collages of pictures or of videos; a set with two of one kind that are
		// there can go there, its copies in other folders included.
		public Visibility StudioVisibility => Current is not null && Current.Members.Where(m => !m.IsOffline).GroupBy(m => m.File.Kind == "image").Any(kind => kind.Count() >= 2)
			? Visibility.Visible
			: Visibility.Collapsed;

		public string StudioAddress => Current is null ? string.Empty : $"studio:{LibraryId}:{Current.Group.Id}:{under}";

		// "No duplicates left" only where a check has seen the files.
		public Visibility DoneVisibility => Current is null && !IsLoading && !FirstCheck && !IsStale && string.IsNullOrEmpty(BlockingText) ? Visibility.Visible : Visibility.Collapsed;

		// One kind is done while the other still has sets: say so, not that nothing is left.
		public string DoneText => Current is not null || allGroups.Count == 0
			? Strings.MediaMind_DupAllDone.GetLocalizedResource()
			: string.Format((ShowExact ? Strings.MediaMind_DupExactDone : Strings.MediaMind_DupLookAlikeDone).GetLocalizedResource(), allGroups.Count);

		private string title = Strings.MediaMind_DupTitle.GetLocalizedResource();
		public string Title
		{
			get => title;
			private set => SetProperty(ref title, value);
		}

		private bool isLoading = true;
		public bool IsLoading
		{
			get => isLoading;
			private set
			{
				if (SetProperty(ref isLoading, value))
				{
					OnPropertyChanged(nameof(CanDecide));
					RaiseCanRemove();
					OnPropertyChanged(nameof(IsWorking));
					OnPropertyChanged(nameof(RingActive));
					OnPropertyChanged(nameof(DoneVisibility));
					OnPropertyChanged(nameof(CanScan));
				}
			}
		}

		private bool isScanning;
		public bool IsScanning
		{
			get => isScanning;
			private set
			{
				if (SetProperty(ref isScanning, value))
				{
					if (!value)
						IsCheckQueued = false;
					OnPropertyChanged(nameof(CanScan));
					OnPropertyChanged(nameof(IsWorking));
					OnPropertyChanged(nameof(RingActive));
					OnPropertyChanged(nameof(CheckPanelVisibility));
					OnPropertyChanged(nameof(CanCancelCheck));
				}
			}
		}

		public bool IsWorking => IsScanning || IsLoading;

		// The check waits in the engine's queue (docs/WORK_SCHEDULING.md): say so instead of spinning.
		private bool isCheckQueued;
		public bool IsCheckQueued
		{
			get => isCheckQueued;
			private set
			{
				if (SetProperty(ref isCheckQueued, value))
				{
					OnPropertyChanged(nameof(RingActive));
					OnPropertyChanged(nameof(QueuedNoteVisibility));
				}
			}
		}

		public bool RingActive => IsWorking && !IsCheckQueued;

		public Visibility QueuedNoteVisibility => IsCheckQueued ? Visibility.Visible : Visibility.Collapsed;

		// No check has finished here yet: the page shows the one running (or why it stopped)
		// instead of an empty list.
		private bool firstCheck;
		private bool FirstCheck
		{
			get => firstCheck;
			set
			{
				if (SetProperty(ref firstCheck, value))
				{
					OnPropertyChanged(nameof(ContentVisibility));
					OnPropertyChanged(nameof(DoneVisibility));
					OnPropertyChanged(nameof(CheckPanelVisibility));
				}
			}
		}

		// The check's progress, centred while there is nothing else to show. A check of sets already
		// on the page shows only in the window's bottom bar.
		public Visibility CheckPanelVisibility => IsScanning && FirstCheck ? Visibility.Visible : Visibility.Collapsed;

		private string checkTitle = string.Empty;
		public string CheckTitle
		{
			get => checkTitle;
			private set => SetProperty(ref checkTitle, value);
		}

		private string checkPhase = string.Empty;
		public string CheckPhase
		{
			get => checkPhase;
			private set => SetProperty(ref checkPhase, value);
		}

		private string checkDetail = string.Empty;
		public string CheckDetail
		{
			get => checkDetail;
			private set => SetProperty(ref checkDetail, value);
		}

		private string checkSteps = string.Empty;
		public string CheckSteps
		{
			get => checkSteps;
			private set => SetProperty(ref checkSteps, value);
		}

		private double checkProgress;
		public double CheckProgress
		{
			get => checkProgress;
			private set => SetProperty(ref checkProgress, value);
		}

		private bool checkIndeterminate = true;
		public bool CheckIndeterminate
		{
			get => checkIndeterminate;
			private set => SetProperty(ref checkIndeterminate, value);
		}

		private bool cancelRequested;
		public bool CanCancelCheck => IsScanning && !cancelRequested;

		private bool isStale;
		public bool IsStale
		{
			get => isStale;
			private set
			{
				if (SetProperty(ref isStale, value))
				{
					OnPropertyChanged(nameof(StaleVisibility));
					OnPropertyChanged(nameof(DoneVisibility));
				}
			}
		}

		public Visibility StaleVisibility => IsStale ? Visibility.Visible : Visibility.Collapsed;

		private string staleText = string.Empty;
		public string StaleText
		{
			get => staleText;
			private set => SetProperty(ref staleText, value);
		}

		private string staleButtonText = string.Empty;
		public string StaleButtonText
		{
			get => staleButtonText;
			private set => SetProperty(ref staleButtonText, value);
		}

		public bool CanScan => !IsScanning && !IsLoading && LibraryId.Length + UnscannedFolder.Length > 0;

		// The page cannot show sets at all (no duplicate check yet, engine down): replaces the body.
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
					OnPropertyChanged(nameof(DoneVisibility));
				}
			}
		}

		public Visibility BlockingVisibility => string.IsNullOrEmpty(BlockingText) ? Visibility.Collapsed : Visibility.Visible;

		public Visibility ContentVisibility => string.IsNullOrEmpty(BlockingText) && !FirstCheck ? Visibility.Visible : Visibility.Collapsed;

		// A failed answer is said in the floating message area: a line appearing under the answer
		// buttons, which sit at the bottom of the page, pushed them up out from under the pointer.
		private string errorText = string.Empty;
		public string ErrorText
		{
			get => errorText;
			private set
			{
				var shown = errorText;
				if (!SetProperty(ref errorText, value))
					return;
				if (value.Length > 0)
					ShowStatus(InfoBarSeverity.Error, value);
				// The next answer clears the last one's failure
				else if (StatusSeverity == InfoBarSeverity.Error && StatusMessage == shown)
					StatusOpen = false;
			}
		}

		// The one message area (InfoBar) for scans and loading.
		private bool statusOpen;
		public bool StatusOpen
		{
			get => statusOpen;
			set => SetProperty(ref statusOpen, value);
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

		public DuplicatesPageViewModel(string libraryId, long? focusGroupId, string under, string unscannedFolder)
		{
			LibraryId = libraryId;
			this.focusGroupId = focusGroupId;
			this.under = under;
			UnscannedFolder = unscannedFolder;
			_ = LoadAsync();
		}

		// Leaving the page: stop following the check; the strip at the bottom takes it over.
		public void Detach()
		{
			left = true;
			if (scanJobId is { } id)
				ScanActivityViewModel.ShownOnPage.TryRemove(id, out _);
			scanJobId = null;
		}

		private static IMediaMindEngineService Engine => Ioc.Default.GetRequiredService<IMediaMindEngineService>();

		private async Task<MediaMindApiClient?> ApiAsync()
			=> await Engine.EnsureStartedAsync(CancellationToken.None) ? Engine.Api : null;

		public async Task LoadAsync()
		{
			if (UnscannedFolder.Length > 0)
			{
				Title = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupTitleFor.GetLocalizedResource(), SystemIO.Path.GetFileName(UnscannedFolder.TrimEnd('\\')));
				FirstCheck = true;
				IsLoading = false;
				if (!IsScanning)
					_ = ScanAsync();
				return;
			}

			IsLoading = true;
			fullReads++;
			try
			{
				var api = await ApiAsync();
				if (api is null)
				{
					BlockingText = Strings.MediaMind_TeachEngineDown.GetLocalizedResource();
					return;
				}
				var library = (await api.Libraries.ListAsync()).FirstOrDefault(l => l.Id == LibraryId);
				if (library is not null)
				{
					libraryRoot = library.Path;
					// Opened from a subfolder: the page shows that folder's sets, so it is named after it.
					Title = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupTitleFor.GetLocalizedResource(), under.Length > 0 ? under.Split('/')[^1] : library.Name);
				}
				DuplicatesOut found;
				try
				{
					found = await api.Duplicates.ListAsync(LibraryId, under: under);
				}
				catch (MediaMindApiException ex) when (ex.StatusCode == System.Net.HttpStatusCode.NotFound)
				{
					// Never checked: follow the check already running (a people scan's first stage
					// counts), or start a duplicates-only one. Opened from a subfolder, the check would
					// cover the whole scanned folder above it, so the page asks first and names it.
					FirstCheck = true;
					IsLoading = false;
					if (!IsScanning)
					{
						if (await RunningCheckAsync(api, LibraryId) is { } running)
							_ = FollowAsync(api, LibraryId, running);
						else if (under.Length > 0)
							BlockingText = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupNotCheckedParent.GetLocalizedResource(), library?.Name ?? string.Empty);
						else
							_ = ScanAsync();
					}
					return;
				}
				// This folder was made or filled after the last check, which can't know its files. Not
				// checked by itself: the check covers the whole scanned folder it belongs to, which
				// can be very large (a home folder: a million files, 2026-10-04); the notice names it.
				IsStale = !found.CheckedHere;
				if (IsStale && library is not null)
				{
					StaleText = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupStaleText.GetLocalizedResource(), under.Split('/')[^1]);
					StaleButtonText = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupStaleButton.GetLocalizedResource(), library.Name);
				}
				recycleBin = (await api.Duplicates.RecycleBinCheckAsync(LibraryId)).RecycleBinSupported;

				// Removals chosen in an earlier, unfinished session are not carried out behind the
				// user's back: they go back to "keep" and are decided again here.
				var stale = found.Groups.SelectMany(g => g.Files).Where(f => f.Resolution == "trash").ToList();
				if (stale.Count > 0)
					await api.Duplicates.ResolveAsync(LibraryId, stale.Select(f => new DuplicateResolution(f.Id, "keep")).ToList());

				BlockingText = string.Empty;
				FirstCheck = false;
				version = found.Version;
				allGroups = Sorted(WithoutDeleted(found.Groups)
					.Where(g => InScope(g) && !answering.Contains(g.Id))
					.Select(g => new DuplicateGroupViewModel(LibraryId, libraryRoot, g)));
				var focus = allGroups.FirstOrDefault(g => g.Group.Id == focusGroupId);
				showExact = focus?.IsExact ?? allGroups.Any(g => g.IsExact);
				OnPropertyChanged(nameof(ShowExact));
				RefreshLabels();
				ApplyMode();
				if (focus is not null)
					Select([focus]);
			}
			catch (MediaMindApiException ex)
			{
				BlockingText = ex.Message;
			}
			catch (Exception)
			{
				BlockingText = Strings.MediaMind_DupLoadFailed.GetLocalizedResource();
			}
			finally
			{
				IsLoading = false;
			}
		}

		// Opened from a subfolder: only sets with at least one copy in it.
		private bool InScope(DuplicateGroup g)
			=> under.Length == 0 || g.Files.Any(f => f.Path.StartsWith(under + "/", StringComparison.OrdinalIgnoreCase));

		private async Task<JobSnapshot?> RunningCheckAsync(MediaMindApiClient api, string libraryId)
		{
			foreach (var type in new[] { "dedupe", "faces" })
			{
				try
				{
					var job = await api.Scans.RunningAsync(libraryId, type);
					// A people scan past its first stage has saved its duplicates already.
					if (type == "dedupe" || job.State == "queued" || job.Phase is "duplicates" or "")
						return job;
				}
				catch (MediaMindApiException)
				{
				}
			}
			return null;
		}

		// "Find duplicates": a duplicates-only check (no face work), started by the page itself when
		// the folder was never checked, or by Find again. A folder that is not a library yet is
		// registered first, and the page moves to it when the check is done.
		public async Task ScanAsync()
		{
			if (IsScanning || IsLoading && !FirstCheck)
				return;
			IsScanning = true;
			BlockingText = string.Empty;
			try
			{
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
				var libraryId = LibraryId.Length > 0 ? LibraryId : (await api.Libraries.AddAsync(Utils.MediaMind.MediaMindPaths.Canonical(UnscannedFolder))).Id;
				JobSnapshot started;
				try
				{
					// A people scan finding duplicates right now is this check already.
					started = await RunningCheckAsync(api, libraryId) is { } running && (running.Type == "dedupe" || running.Phase == "duplicates")
						? running
						: await api.Scans.StartAsync(libraryId, "dedupe");
				}
				// Already running (started from another tab): follow that one.
				catch (MediaMindApiException ex) when (ex.StatusCode == System.Net.HttpStatusCode.Conflict)
				{
					started = await api.Scans.RunningAsync(libraryId, "dedupe");
				}
				await FollowAsync(api, libraryId, started);
			}
			catch (Exception ex)
			{
				scanJobId = null;
				IsScanning = false;
				Failed(Utils.MediaMind.Counts.Format(Strings.MediaMind_DupScanFailed.GetLocalizedResource(), ex.Message));
			}
		}

		// Polls the job (a small folder can finish before any event could be matched to it) and
		// shows its phase here. While it runs it is listed in the window's bottom bar as well; its
		// result is this page's, so the bar drops the job once it ends.
		private async Task FollowAsync(MediaMindApiClient api, string libraryId, JobSnapshot job)
		{
			var id = job.Id;
			scanJobId = id;
			scanLibraryId = libraryId;
			cancelRequested = false;
			IsScanning = true;
			OnPropertyChanged(nameof(CanCancelCheck));
			CheckTitle = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupChecking.GetLocalizedResource(), FolderName());
			try
			{
				while (scanJobId == id)
				{
					ShowProgress(job);
					if (job.State is "succeeded" or "failed" or "cancelled"
						|| job.Type == "faces" && job.State == "running" && job.Phase is not ("duplicates" or ""))
						break;
					await Task.Delay(700);
					job = await api.Scans.GetAsync(libraryId, id);
				}
			}
			// Also reached fire-and-forget from LoadAsync: an engine drop must not leave "Checking…" up for good
			catch (Exception ex)
			{
				if (scanJobId == id)
				{
					scanJobId = null;
					IsScanning = false;
					Failed(Utils.MediaMind.Counts.Format(Strings.MediaMind_DupScanFailed.GetLocalizedResource(), ex.Message));
				}
				return;
			}
			finally
			{
				// A finished check's result is on this page, not the bar as well.
				if (job.State is "succeeded" or "failed" or "cancelled")
					ScanActivityViewModel.ShownOnPage[id] = true;
			}
			if (scanJobId != id)
				return; // the user left the page
			scanJobId = null;
			IsScanning = false;

			if (job.State == "failed")
			{
				Failed(Utils.MediaMind.Counts.Format(Strings.MediaMind_DupScanFailed.GetLocalizedResource(), job.Error));
				return;
			}
			if (job.State == "cancelled")
			{
				if (FirstCheck)
					BlockingText = Strings.MediaMind_DupCheckStopped.GetLocalizedResource();
				return;
			}
			if (LibraryId.Length == 0)
			{
				NavigateToLibrary?.Invoke(libraryId);
				return;
			}
			await LoadAsync();
			ShowStatus(InfoBarSeverity.Success, Groups.Count == 0
				? Strings.MediaMind_DupNoneFound.GetLocalizedResource()
				: Utils.MediaMind.Counts.Format(Strings.MediaMind_DupFound.GetLocalizedResource(), Groups.Count));
		}

		private string FolderName()
			=> SystemIO.Path.GetFileName((UnscannedFolder.Length > 0 ? UnscannedFolder : libraryRoot).TrimEnd('\\'));

		private void ShowProgress(JobSnapshot job)
		{
			string F(string key, params object[] args) => Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);
			var counted = job.Total > 0 && job.Phase is "reading" or "hashing" or "duplicates";
			IsCheckQueued = job.State == "queued" && !cancelRequested;
			CheckIndeterminate = !counted && !IsCheckQueued; // a queued check does no work yet: a still, empty bar
			var planned = job.State == "running" && job.Type == "dedupe" && job.Steps is { Count: > 0 };
			CheckProgress = planned ? job.Percent : counted ? Math.Min(100d, job.Done * 100d / job.Total) : 0;
			if (cancelRequested)
				CheckPhase = F("MediaMind_ActivityStopping");
			else if (job.State == "queued")
				CheckPhase = F("MediaMind_ScanQueued");
			else if (job.Phase == "scanning")
				CheckPhase = F("MediaMind_ScanPhase_scanning", F("MediaMind_DupFilesFound", job.Done));
			else if (job.Phase == "reading")
				CheckPhase = F("MediaMind_ScanPhase_reading", job.Done, job.Total);
			else if (job.Phase is "hashing" or "duplicates" && job.Total > 0)
				CheckPhase = F("MediaMind_ScanPhase_duplicates", job.Done, job.Total);
			else
				CheckPhase = F("MediaMind_ScanPhase_duplicatesStart");
			CheckDetail = string.IsNullOrEmpty(job.Detail) || job.Phase is "scanning" or "reading" ? string.Empty : job.Detail;
			CheckSteps = string.Empty;
			if (planned && !cancelRequested)
			{
				CheckIndeterminate = false;
				CheckPhase = ScanJobRowViewModel.StepSentence(job, CheckPhase);
				CheckSteps = $"{(int)job.Percent}%      {ScanJobRowViewModel.StepLine(job)}";
			}
		}

		public async Task CancelCheckAsync()
		{
			if (scanJobId is not { } id || cancelRequested || await ApiAsync() is not { } api)
				return;
			cancelRequested = true;
			OnPropertyChanged(nameof(CanCancelCheck));
			CheckPhase = Strings.MediaMind_ActivityStopping.GetLocalizedResource();
			try
			{
				await api.Scans.CancelAsync(scanLibraryId, id);
			}
			// Already finished: the follow loop reports how it ended.
			catch (Exception)
			{
			}
		}

		private void Failed(string message)
		{
			if (FirstCheck)
				BlockingText = message;
			else
				ShowStatus(InfoBarSeverity.Error, message);
		}

		// Set by the page: a folder that was not a library yet reopens as one once it is registered.
		public Action<string>? NavigateToLibrary { get; set; }

		private int statusVersion;

		// The message floats over the bottom of the page, so a result closes by itself after a few
		// seconds; an error stays until the user closes it.
		private async void ShowStatus(InfoBarSeverity severity, string message)
		{
			// A result that closes by itself never replaces an error still on screen
			if (StatusOpen && StatusSeverity == InfoBarSeverity.Error && severity != InfoBarSeverity.Error && severity != InfoBarSeverity.Warning)
				return;
			StatusSeverity = severity;
			StatusMessage = message;
			StatusOpen = true;
			var version = ++statusVersion;
			if (severity is InfoBarSeverity.Error or InfoBarSeverity.Warning)
				return;
			await Task.Delay(TimeSpan.FromSeconds(Math.Clamp(1.5 + message.Length / 30.0, 2.5, 6)));
			if (version == statusVersion)
				StatusOpen = false;
		}

		public void ChooseKeeper(int number)
		{
			var member = Current?.Members.FirstOrDefault(m => m.Number == number);
			if (member is null)
				return;
			Current!.ChooseKeeper(member);
			OnPropertyChanged(nameof(KeepText));
			OnPropertyChanged(nameof(CountText));
		}

		public void ToggleKeeper(int number)
		{
			var member = Current?.Members.FirstOrDefault(m => m.Number == number);
			if (member is null)
				return;
			Current!.ToggleKeeper(member);
			OnPropertyChanged(nameof(KeepText));
			OnPropertyChanged(nameof(CountText));
		}

		public void Skip()
		{
			if (Current is null || Groups.Count < 2)
				return;
			Select([Groups[(Groups.IndexOf(Current) + 1) % Groups.Count]]);
		}

		// Removals run one at a time, in the order they were chosen.
		private readonly SemaphoreSlim removals = new(1, 1);

		// Keep the chosen copy of each selected set and remove the others; with `deleteAll`, remove
		// every copy, the chosen one too. `confirm` shows the delete confirmation (once for the whole
		// batch). The sets leave the list at once and the next one shows; the removal finishes in the
		// background, and sets whose files are still there afterwards come back with the reason.
		public async Task KeepChosenAsync(Func<IReadOnlyList<string>, bool, Task<bool>> confirm, bool deleteAll = false)
		{
			var targets = Targets();
			if (targets.Count == 0 || !CanRemove)
				return;
			var remove = targets.SelectMany(g => g.Members.Where(m => deleteAll || !m.IsKeeper)).ToList();
			// Every copy ticked: nothing to remove, the set is simply not duplicates.
			if (remove.Count == 0)
			{
				await NotDuplicatesAsync();
				return;
			}
			// Copies of a set can be on several drives; the question is the stricter one for the batch.
			if (!await confirm(remove.Select(m => m.AbsPath).ToList(), remove.All(m => m.File.RecycleBin ?? recycleBin)))
				return;

			var positions = TakeOut(targets);
			answering.UnionWith(targets.Select(g => g.Group.Id));
			await removals.WaitAsync();
			try
			{
				await RemoveSetsAsync(targets.Where(g => g.IsElsewhere).ToList(), positions, deleteAll);
				targets = targets.Where(g => !g.IsElsewhere).ToList();
				remove = targets.SelectMany(g => g.Members.Where(m => deleteAll || !m.IsKeeper)).ToList();
				if (remove.Count == 0)
					return;
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
				// A job, so the strip at the bottom counts the removals ("Deleting 40 of 312")
				// instead of a long silent call.
				var job = await api.Duplicates.ExecuteJobAsync(LibraryId, remove.Select(m => m.File.Id).ToList(), permanent: !recycleBin);
				while (job.State is not ("succeeded" or "failed" or "cancelled"))
				{
					await Task.Delay(700);
					job = await api.Scans.GetAsync(LibraryId, job.Id);
				}
				if (job.State != "succeeded")
					throw new InvalidOperationException(string.IsNullOrEmpty(job.Error) ? job.State : job.Error);
				if (job.Result is not null && job.Result.TryGetValue("ok", out var ok) && ok is JsonElement okElement
					&& okElement.ValueKind == JsonValueKind.False)
				{
					string? reason = null;
					if (job.Result.TryGetValue("errors", out var errors) && errors is JsonElement list && list.ValueKind == JsonValueKind.Array)
						foreach (var e in list.EnumerateArray())
							if (reason is null && e.TryGetProperty("error", out var why))
								reason = why.GetString();
					throw new InvalidOperationException(reason ?? string.Empty);
				}
				// A set with several kept copies still has two or more files: answered, so it must not come back.
				if (!deleteAll)
					foreach (var group in targets.Where(g => g.KeeperCount > 1))
					{
						try
						{
							await api.Duplicates.DismissGroupAsync(LibraryId, group.Group.Id);
						}
						catch (Exception ex)
						{
							ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupDismissFailed.GetLocalizedResource(), ex.Message);
						}
					}
			}
			catch (Exception ex)
			{
				var failed = targets.Where(g => g.Members.Any(m => (deleteAll || !m.IsKeeper) && SystemIO.File.Exists(m.AbsPath))).ToList();
				if (failed.Count > 0)
				{
					PutBack(failed, positions);
					ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupRemoveFailed.GetLocalizedResource(), ex.Message);
				}
			}
			finally
			{
				removals.Release();
				answering.ExceptWith(positions.Keys.Select(g => g.Group.Id));
			}
		}

		// Sets with a copy in another folder: the engine compares the files again and removes the ones
		// that aren't kept, all sets in one job. A set that could not be removed comes back with the reason.
		private async Task RemoveSetsAsync(List<DuplicateGroupViewModel> sets, Dictionary<DuplicateGroupViewModel, int> positions, bool deleteAll)
		{
			if (sets.Count == 0)
				return;
			var failed = sets.ToList();
			string? reason = null;
			try
			{
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
				// Several sets answered at once, and every file of this one is ticked: it is simply kept.
				foreach (var kept in sets.Where(g => !deleteAll && g.KeeperCount == g.Members.Count).ToList())
				{
					await api.Duplicates.KeepSetAsync(LibraryId, kept.Members.Select(m => m.AbsPath).ToList());
					sets.Remove(kept);
					failed.Remove(kept);
				}
				if (sets.Count == 0)
					return;
				DuplicateSetFile ToFile(DuplicateMemberViewModel m)
					=> new(m.AbsPath, m.File.Size, m.File.Mtime, !(m.File.RecycleBin ?? recycleBin));
				var started = await api.Duplicates.RemoveFromSetsAsync(LibraryId, sets.Select(g => new DuplicateSetAnswer(
					g.Group.Id,
					g.Members.Where(m => m.IsKeeper && !deleteAll).Select(ToFile).ToList(),
					g.Members.Where(m => !m.IsKeeper || deleteAll).Select(ToFile).ToList())).ToList());
				JobSnapshot job;
				do
				{
					await Task.Delay(400);
					job = await api.Scans.GetAsync(LibraryId, started.JobId ?? string.Empty);
				}
				while (job.State is not ("succeeded" or "failed" or "cancelled"));
				if (job.State != "succeeded")
					throw new InvalidOperationException(string.IsNullOrEmpty(job.Error) ? job.State : job.Error);
				var skipped = new HashSet<long>();
				if (job.Result is not null && job.Result.TryGetValue("skipped", out var left) && left is JsonElement list && list.ValueKind == JsonValueKind.Array)
					foreach (var one in list.EnumerateArray())
					{
						skipped.Add(one.GetProperty("id").GetInt64());
						reason ??= one.GetProperty("reason").GetString();
					}
				failed = sets.Where(g => skipped.Contains(g.Group.Id)).ToList();
			}
			catch (Exception ex)
			{
				reason = ex.Message;
			}
			if (failed.Count == 0)
				return;
			PutBack(failed, positions);
			ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupRemoveFailed.GetLocalizedResource(), reason ?? string.Empty);
		}

		// "Not duplicates" for every selected set: hidden now and after rescans unless the files change.
		public async Task NotDuplicatesAsync()
		{
			var targets = Targets();
			if (targets.Count == 0 || !CanDecide)
				return;
			var positions = TakeOut(targets);
			answering.UnionWith(targets.Select(g => g.Group.Id));
			var failed = new List<DuplicateGroupViewModel>();
			var reason = string.Empty;
			var api = await ApiAsync();
			foreach (var group in targets)
			{
				try
				{
					if (api is null)
						throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
					if (group.IsElsewhere)
						await api.Duplicates.KeepSetAsync(LibraryId, group.Members.Select(m => m.AbsPath).ToList());
					else
						await api.Duplicates.DismissGroupAsync(LibraryId, group.Group.Id);
				}
				catch (Exception ex)
				{
					failed.Add(group);
					reason = ex.Message;
				}
			}
			answering.ExceptWith(targets.Select(g => g.Group.Id));
			if (failed.Count > 0)
			{
				PutBack(failed, positions);
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupDismissFailed.GetLocalizedResource(), reason);
			}
		}

		// Copies removed one by one: what is read meanwhile still has them.
		private readonly HashSet<string> removedCopies = new(StringComparer.OrdinalIgnoreCase);

		// The sets without those copies; one copy left is no set.
		private IEnumerable<DuplicateGroup> WithoutDeleted(IEnumerable<DuplicateGroup> sets)
			=> removedCopies.Count == 0 ? sets : sets
				.Select(g => g.Files.Any(IsRemoved) ? g with { Files = g.Files.Where(f => !IsRemoved(f)).ToList() } : g)
				.Where(g => g.Files.Count > 1);

		private bool IsRemoved(DuplicateFile file)
			=> removedCopies.Contains(SystemIO.Path.Combine(libraryRoot, file.Path.Replace('/', '\\')));

		// One copy removed from the full-screen view (the page asked first). It leaves its set at once;
		// if it could not be deleted the set is back as it was, with the reason.
		internal async Task DeleteOneAsync(string path, Func<Task<Utils.MediaMind.DeleteOutcome>> delete)
		{
			ErrorText = string.Empty;
			var before = allGroups.FirstOrDefault(g => g.Members.Any(m => string.Equals(m.AbsPath, path, StringComparison.OrdinalIgnoreCase)))?.Group;
			removedCopies.Add(path);
			Merge(allGroups.Select(g => g.Group).ToList());
			var outcome = await delete();
			if (outcome.Left.Count == 0)
				return;
			removedCopies.Remove(path);
			if (before is not null)
				Merge(allGroups.Select(g => g.Group).Where(g => g.Id != before.Id).Append(before).ToList());
			ErrorText = Utils.MediaMind.ViewerDelete.Describe(outcome, [path]);
		}

		private Dictionary<DuplicateGroupViewModel, int> TakeOut(IReadOnlyList<DuplicateGroupViewModel> groups)
		{
			ErrorText = string.Empty;
			var positions = groups.ToDictionary(g => g, g => Groups.IndexOf(g));
			var next = Groups.Skip(positions.Values.Max() + 1).FirstOrDefault(g => !groups.Contains(g))
				?? Groups.LastOrDefault(g => !groups.Contains(g));
			foreach (var g in groups)
			{
				Groups.Remove(g);
				allGroups.Remove(g);
			}
			RefreshLabels();
			Select(next is null ? [] : [next]);
			return positions;
		}

		private void PutBack(IReadOnlyList<DuplicateGroupViewModel> groups, Dictionary<DuplicateGroupViewModel, int> positions)
		{
			foreach (var g in groups.OrderBy(g => positions[g]))
			{
				if (allGroups.Contains(g))
					continue;
				allGroups.Add(g);
				if (g.IsExact == ShowExact)
					Groups.Insert(Math.Min(positions[g], Groups.Count), g);
			}
			RefreshLabels();
			if (Current is null && Groups.Count > 0)
				Select([Groups[0]]);
		}
	}
}
