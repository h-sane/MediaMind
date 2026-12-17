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

		// New files that arrived here (a watched folder) and copy a file in another folder. This page
		// lists one folder's sets, so each opens the copy window, which shows both sides.
		private IReadOnlyList<InboxCopy> elsewhere = [];
		public IReadOnlyList<InboxCopy> Elsewhere
		{
			get => elsewhere;
			private set
			{
				if (SetProperty(ref elsewhere, value))
				{
					OnPropertyChanged(nameof(ElsewhereText));
					OnPropertyChanged(nameof(ElsewhereVisibility));
				}
			}
		}

		public string ElsewhereText => Utils.MediaMind.Counts.Format(Strings.MediaMind_DupElsewhere.GetLocalizedResource(), Elsewhere.Count);

		public Visibility ElsewhereVisibility => Elsewhere.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public async Task LoadElsewhereAsync()
		{
			if (LibraryId.Length == 0 || libraryRoot.Length == 0)
				return;
			try
			{
				if (await ApiAsync() is not { } api)
					return;
				var inbox = await api.Inbox.GetAsync();
				var found = inbox.Copies
					.Where(c => c.LibraryId == LibraryId && !Utils.MediaMind.MediaMindPaths.IsUnder(c.OtherPath, libraryRoot))
					.ToList();
				if (!found.Select(c => c.Id).SequenceEqual(Elsewhere.Select(c => c.Id)))
					Elsewhere = found;
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: the copies of files in other folders could not be read");
			}
		}

		// Exact copies can be cleared in bulk: identical files, nothing to judge.
		public Visibility SelectAllVisibility => ShowExact && Groups.Count > 1 ? Visibility.Visible : Visibility.Collapsed;

		private void ApplyMode()
		{
			Groups.Clear();
			foreach (var g in allGroups.Where(g => g.IsExact == ShowExact))
				Groups.Add(g);
			OnPropertyChanged(nameof(CountText));
			OnPropertyChanged(nameof(SelectAllVisibility));
			Select(Groups.Count > 0 ? [Groups[0]] : []);
		}

		private void RefreshLabels()
		{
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
					current?.Members.ToList().ForEach(m => m.EnsureThumbnail(768));
					OnPropertyChanged(nameof(CanDecide));
					OnPropertyChanged(nameof(MatchText));
					OnPropertyChanged(nameof(KeepText));
					OnPropertyChanged(nameof(CompareVisibility));
					OnPropertyChanged(nameof(StudioVisibility));
					OnPropertyChanged(nameof(DoneVisibility));
				}
			}
		}

		public bool CanDecide => Current is not null && !IsLoading;

		public string MatchText => Current is null
			? string.Empty
			: (Current.IsExact ? Strings.MediaMind_DupExactExplain : Current.IsLonger ? Strings.MediaMind_DupLongerExplain : Strings.MediaMind_DupLookAlikeExplain).GetLocalizedResource();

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

		// The Studio makes collages from pictures; a set with two or more of them can go there.
		public Visibility StudioVisibility => Current is not null && Current.Members.Count(m => m.File.Kind == "image") >= 2
			? Visibility.Visible
			: Visibility.Collapsed;

		public string StudioAddress => Current is null ? string.Empty : $"studio:{LibraryId}:{Current.Group.Id}:{under}";

		// "No duplicates left" only where a check has seen the files.
		public Visibility DoneVisibility => Current is null && !IsLoading && !FirstCheck && !IsStale && string.IsNullOrEmpty(BlockingText) ? Visibility.Visible : Visibility.Collapsed;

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
					_ = LoadElsewhereAsync();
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
						if (await RunningCheckAsync(api) is { } running)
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
				// Within each kind, the sets that free the most space first.
				allGroups = found.Groups
					.Where(InScope)
					.Select(g => new DuplicateGroupViewModel(LibraryId, libraryRoot, g))
					.OrderByDescending(g => g.Frees)
					.ToList();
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

		private async Task<JobSnapshot?> RunningCheckAsync(MediaMindApiClient api)
		{
			foreach (var type in new[] { "dedupe", "faces" })
			{
				try
				{
					var job = await api.Scans.RunningAsync(LibraryId, type);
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
					started = await api.Scans.StartAsync(libraryId, "dedupe");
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

		// Removals run one at a time: the engine checks the expected count of files to remove
		// against its own list, so two overlapping batches would refuse each other.
		private readonly SemaphoreSlim removals = new(1, 1);

		// Keep the chosen copy of each selected set and remove the others; with `deleteAll`, remove
		// every copy, the chosen one too. `confirm` shows the delete confirmation (once for the whole
		// batch). The sets leave the list at once and the next one shows; the removal finishes in the
		// background, and sets whose files are still there afterwards come back with the reason.
		public async Task KeepChosenAsync(Func<IReadOnlyList<string>, bool, Task<bool>> confirm, bool deleteAll = false)
		{
			var targets = Targets();
			if (targets.Count == 0 || !CanDecide)
				return;
			var remove = targets.SelectMany(g => g.Members.Where(m => deleteAll || !m.IsKeeper)).ToList();
			// Every copy ticked: nothing to remove, the set is simply not duplicates.
			if (remove.Count == 0)
			{
				await NotDuplicatesAsync();
				return;
			}
			if (!await confirm(remove.Select(m => m.AbsPath).ToList(), recycleBin))
				return;

			var positions = TakeOut(targets);
			await removals.WaitAsync();
			try
			{
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
				await api.Duplicates.ResolveAsync(LibraryId, targets
					.SelectMany(g => g.Members.Select(m => new DuplicateResolution(m.File.Id, m.IsKeeper && !deleteAll ? "keep" : "trash")))
					.ToList());
				// A job, so the strip at the bottom counts the removals ("Deleting 40 of 312")
				// instead of a long silent call.
				var job = await api.Duplicates.ExecuteJobAsync(LibraryId, expectedTrashCount: remove.Count, permanent: !recycleBin);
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
			}
		}

		// "Not duplicates" for every selected set: hidden now and after rescans unless the files change.
		public async Task NotDuplicatesAsync()
		{
			var targets = Targets();
			if (targets.Count == 0 || !CanDecide)
				return;
			var positions = TakeOut(targets);
			var failed = new List<DuplicateGroupViewModel>();
			var reason = string.Empty;
			var api = await ApiAsync();
			foreach (var group in targets)
			{
				try
				{
					if (api is null)
						throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
					await api.Duplicates.DismissGroupAsync(LibraryId, group.Group.Id);
				}
				catch (Exception ex)
				{
					failed.Add(group);
					reason = ex.Message;
				}
			}
			if (failed.Count > 0)
			{
				PutBack(failed, positions);
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_DupDismissFailed.GetLocalizedResource(), reason);
			}
		}

		// One copy removed from the full-screen view (the page asked first): the sets are read again.
		public async Task DeleteOneAsync(string path, bool permanent)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (engine.Api is null)
				return;
			ErrorText = string.Empty;
			try
			{
				var report = await engine.Api.FsOps.DeleteAsync([path], permanent);
				if (!report.Ok)
					ErrorText = report.Entries.FirstOrDefault(e => e.Action == "error")?.Error ?? string.Empty;
				await LoadAsync();
			}
			catch (Exception ex)
			{
				ErrorText = ex.Message;
			}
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
