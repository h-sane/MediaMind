// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using System.Collections.Concurrent;
using System.Text.Json;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// MediaMind: what the engine is doing right now, in plain sentences, on the page
	// itself. The Status centre card showed "0 items/s, Discovering items…" while a
	// scan was working, which reads as stalled; this strip states the phase, the counts,
	// the file being processed, and — when one file takes long — that it is still alive.
	public sealed partial class ScanActivityViewModel : ObservableObject
	{
		// A finished line is read at a glance and goes (2026-10-12: a dozen 12-second cards piled up
		// over half the window while the user worked quickly). Found duplicates go too: they wait on
		// the Suggestions page until reviewed (2026-12-14). Failures stay until closed.
		private static readonly TimeSpan FinishedLinger = ArrivalsLineViewModel.Shown;

		private readonly ConcurrentDictionary<string, string> libraryNames = new();
		private readonly DispatcherQueueTimer? timer;

		public ObservableCollection<ScanJobRowViewModel> Rows { get; } = [];

		// "Watch this folder?" after a scan, and what a watch change did (docs/WATCHDOG_PLAN.md D1).
		public ObservableCollection<WatchPromptViewModel> Prompts { get; } = [];

		// What watched folders picked up: one line per batch (docs/WATCHDOG_PLAN.md §8).
		public ObservableCollection<ArrivalsLineViewModel> Arrivals { get; } = [];

		private readonly HashSet<string> offeredJobs = [];

		// Jobs a page is showing on its own activity card (TeachPage): not doubled here. The page
		// removes its entry when the user leaves, and the strip takes the job over.
		public static readonly ConcurrentDictionary<string, bool> ShownOnPage = new();

		// True while any job is still running (not just finished and lingering on the strip).
		public bool IsBusy => Rows.Any(r => !r.IsFinished);

		// Long actions a page runs itself (Who's who: choosing a folder, a move plan, a move). One per
		// page that is busy; the page adds itself while its action runs and removes itself after.
		public ObservableCollection<Files.App.ViewModels.People.TeachPageViewModel> PageActivities { get; } = [];

		// Files other programs are still writing: one line for each folder, for as long as it lasts.
		public ObservableCollection<DownloadsLineViewModel> Downloading { get; } = [];

		private int downloadsTick;

		private void ShowDownloads()
		{
			var folders = Utils.MediaMind.Downloads.Files.GroupBy(f => f.LibraryIds[0] + (f.Watched ? "" : "-")).ToList();
			foreach (var gone in Downloading.Where(d => folders.All(g => g.Key != d.Key)).ToList())
				Downloading.Remove(gone);
			foreach (var folder in folders)
			{
				var line = Downloading.FirstOrDefault(d => d.Key == folder.Key);
				if (line is null)
				{
					line = new DownloadsLineViewModel(folder.Key);
					Downloading.Add(line);
				}
				line.Update(folder.ToList());
			}
			NotifySummary();
		}

		private int ItemCount => Rows.Count + Prompts.Count + Arrivals.Count + PageActivities.Count + Downloading.Count;

		public Visibility StripVisibility => ItemCount > 0 ? Visibility.Visible : Visibility.Collapsed;

		public bool HasItems => ItemCount > 0;

		// The bottom bar's list: open only when the user opens it, never by itself.
		private bool isExpanded;
		public bool IsExpanded
		{
			get => isExpanded;
			set
			{
				if (SetProperty(ref isExpanded, value))
					NotifySummary();
			}
		}

		public Visibility PanelVisibility => isExpanded && ItemCount > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string ToggleGlyph => isExpanded ? "" : "";

		public string ToggleTip => (isExpanded ? "MediaMind_TasksHide" : "MediaMind_TasksShow").GetLocalizedResource();

		// The one line the bar shows: what needs the user first, then what is running, then the latest result.
		public string SummaryText { get; private set; } = string.Empty;

		public bool SummaryNeedsYou { get; private set; }

		public string MoreText => ItemCount > 1 ? Utils.MediaMind.Counts.Format("MediaMind_TasksMore".GetLocalizedResource(), ItemCount - 1) : string.Empty;

		public Visibility AttentionVisibility => SummaryNeedsYou ? Visibility.Visible : Visibility.Collapsed;

		public Visibility BusyVisibility => !SummaryNeedsYou && IsWorking ? Visibility.Visible : Visibility.Collapsed;

		public Visibility IdleVisibility => !SummaryNeedsYou && !IsWorking ? Visibility.Visible : Visibility.Collapsed;

		private bool IsWorking => PageActivities.Count > 0 || Rows.Any(r => !r.IsFinished);

		// The progress of the first running task, page actions first (the user just started those).
		public Visibility SummaryProgressVisibility => IsWorking ? Visibility.Visible : Visibility.Collapsed;

		public bool SummaryIndeterminate => PageActivities.Count > 0
			? PageActivities[0].ActivityIndeterminate
			: Rows.FirstOrDefault(r => !r.IsFinished)?.IsIndeterminate ?? true;

		public double SummaryProgress => PageActivities.Count > 0
			? PageActivities[0].ActivityValue
			: Rows.FirstOrDefault(r => !r.IsFinished)?.Progress ?? 0;

		private static string Line(params string[] parts)
			=> string.Join("   ", parts.Where(p => !string.IsNullOrEmpty(p)));

		private void NotifySummary()
		{
			SummaryNeedsYou = false;
			if (Prompts.FirstOrDefault(p => p.IsAsking || p.IsError) is { } prompt)
			{
				SummaryText = Line(prompt.Text, prompt.WhereText);
				SummaryNeedsYou = true;
			}
			else if (Rows.FirstOrDefault(r => r.IsFailed) is { } failed)
			{
				SummaryText = Line(failed.Title, failed.WhereText, failed.PhaseText);
				SummaryNeedsYou = true;
			}
			else if (PageActivities.FirstOrDefault() is { } page)
				SummaryText = Line(page.ActivityTitle, page.ActivityWhere, page.ActivityDetail);
			else if (Rows.FirstOrDefault(r => !r.IsFinished) is { } running)
				SummaryText = Line(running.Title, running.WhereText, running.PhaseText);
			else if (Rows.FirstOrDefault(r => r.DuplicateGroups > 0) is { } found)
			{
				SummaryText = Line(found.Title, found.WhereText, found.ReviewDuplicatesText);
				SummaryNeedsYou = true;
			}
			else if (Arrivals.FirstOrDefault() is { } arrivals)
			{
				SummaryText = Line(arrivals.Text, arrivals.WhereText);
				SummaryNeedsYou = arrivals.OpenVisibility == Visibility.Visible;
			}
			else if (Rows.FirstOrDefault() is { } done)
				SummaryText = done.CompactText;
			else if (Prompts.FirstOrDefault() is { } answered)
				SummaryText = Line(answered.Text, answered.WhereText);
			else if (Downloading.FirstOrDefault() is { } coming)
				SummaryText = coming.Text;
			else
				SummaryText = "MediaMind_TasksIdle".GetLocalizedResource();

			OnPropertyChanged(nameof(SummaryText));
			OnPropertyChanged(nameof(SummaryNeedsYou));
			OnPropertyChanged(nameof(MoreText));
			OnPropertyChanged(nameof(AttentionVisibility));
			OnPropertyChanged(nameof(BusyVisibility));
			OnPropertyChanged(nameof(IdleVisibility));
			OnPropertyChanged(nameof(SummaryProgressVisibility));
			OnPropertyChanged(nameof(SummaryIndeterminate));
			OnPropertyChanged(nameof(SummaryProgress));
			OnPropertyChanged(nameof(StripVisibility));
			OnPropertyChanged(nameof(HasItems));
			OnPropertyChanged(nameof(PanelVisibility));
			OnPropertyChanged(nameof(ToggleGlyph));
			OnPropertyChanged(nameof(ToggleTip));
		}

		public ScanActivityViewModel(IMediaMindEngineService engine)
		{
			engine.JobUpdated += (_, job) => MainWindow.Instance.DispatcherQueue.TryEnqueue(() => OnJobUpdated(job));
			engine.JobsListed += (_, ids) => MainWindow.Instance.DispatcherQueue.TryEnqueue(() => ForgetEnded(ids));
			Rows.CollectionChanged += (_, _) => NotifySummary();
			Prompts.CollectionChanged += (_, _) => NotifySummary();
			Arrivals.CollectionChanged += (_, _) => NotifySummary();
			PageActivities.CollectionChanged += (_, _) => NotifySummary();
			Utils.MediaMind.Downloads.Changed += (_, _) => ShowDownloads();
			NotifySummary();

			timer = MainWindow.Instance.DispatcherQueue.CreateTimer();
			timer.Interval = TimeSpan.FromSeconds(1);
			timer.Tick += (_, _) => Tick();
			timer.Start();
		}

		// Jobs that ended while the connection was down: their line would turn for ever.
		private void ForgetEnded(IReadOnlySet<string> running)
		{
			foreach (var row in Rows.Where(r => !r.IsFinished && !running.Contains(r.JobId)).ToList())
				Dismiss(row);
			foreach (var line in Arrivals.Where(a => a.IsRunning && !running.Contains(a.JobId)).ToList())
				Arrivals.Remove(line);
		}

		// Background work with nothing to report: its line goes when it ends.
		public static bool IsSilentWhenDone(string jobType)
			=> jobType is "ingest" or "copies-recheck";

		private void OnJobUpdated(JobSnapshot job)
		{
			// Only a notification (MediaMindArrivalNotifier).
			if (job.Type == "arrivals-summary")
				return;

			// A watched folder's arrivals have their own one-line summary, not a progress row.
			if (job.Type == "arrivals")
			{
				UpdateArrivals(job);
				return;
			}

			// Every scan the user ran, wherever it was shown, ends with the offer to watch the folder.
			// A few files scanned again (No faces found) is not a scan of the folder.
			if (job.State == "succeeded" && job.Type is "faces" or "dedupe" && job.TriggeredBy != "watcher" && !ScanJobRowViewModel.ResultTrue(job, "rescan") && offeredJobs.Add(job.Id))
				_ = OfferWatchAsync(job.LibraryId);

			var row = Rows.FirstOrDefault(r => r.JobId == job.Id);
			if (ShownOnPage.ContainsKey(job.Id))
			{
				if (row is not null)
					Dismiss(row);
				return;
			}
			if (job.State == "succeeded" && IsSilentWhenDone(job.Type))
			{
				if (row is not null)
					Dismiss(row);
				return;
			}
			if (row is null)
			{
				// A job that ended before anything was shown needs no card.
				if (job.State is "succeeded" or "failed" or "cancelled" && job.Type != "faces")
					return;

				row = new ScanJobRowViewModel(job.Id, job.LibraryId, JobTitle(job.Type), LibraryName(job.LibraryId));
				Rows.Add(row);
				OnPropertyChanged(nameof(StripVisibility));
			}

			row.Update(job);

			// The same action again while its last result is still up (deleting copies one set at a
			// time): one line with the running total, not a card per click.
			if (Rows.FirstOrDefault(row.CanMergeWith) is { } earlier)
			{
				row.Absorb(earlier);
				Rows.Remove(earlier);
			}
			NotifySummary();
		}

		private void UpdateArrivals(JobSnapshot job)
		{
			var line = Arrivals.FirstOrDefault(a => a.JobId == job.Id);
			if (job.TriggeredBy != "watcher" || job.State == "cancelled")
			{
				if (line is not null)
					Arrivals.Remove(line);
				return;
			}

			if (line is null)
			{
				line = Arrivals.FirstOrDefault(a => a.LibraryId == job.LibraryId && !a.IsRunning);
				if (line is null)
				{
					line = new ArrivalsLineViewModel(job.Id, job.LibraryId);
					Arrivals.Add(line);
				}
				else
				{
					line.JobId = job.Id;
				}
			}
			line.Update(job, NameOf(job.LibraryId) ?? LibraryName(job.LibraryId));
		}

		public void Dismiss(ArrivalsLineViewModel line)
			=> Arrivals.Remove(line);

		private void Tick()
		{
			if (downloadsTick++ % 4 == 0)
				_ = Utils.MediaMind.Downloads.RefreshAsync();

			foreach (var prompt in Prompts.Where(p => DateTimeOffset.UtcNow > p.CloseAt).ToList())
				Prompts.Remove(prompt);

			foreach (var line in Arrivals.Where(a => DateTimeOffset.UtcNow > a.CloseAt).ToList())
				Arrivals.Remove(line);

			foreach (var row in Rows.ToList())
			{
				// A page that followed the job showed its result itself (its last update can beat the
				// page's claim on it, so the row may exist already).
				if (ShownOnPage.ContainsKey(row.JobId))
				{
					Dismiss(row);
					continue;
				}
				row.Tick();
				if (row.IsFinished && !row.IsFailed && DateTimeOffset.UtcNow - row.FinishedAt > FinishedLinger)
					Dismiss(row);
			}
			NotifySummary();
		}

		public void Dismiss(ScanJobRowViewModel row)
		{
			Rows.Remove(row);
			OnPropertyChanged(nameof(StripVisibility));
		}

		// Asked only for a folder nothing watches yet; names the subfolders already watched.
		private async Task OfferWatchAsync(string libraryId)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				var status = await engine.Api.Libraries.WatchStatusOfLibraryAsync(libraryId);
				if (status.Watched || status.CoveredBy is not null || Prompts.Any(p => p.Path == status.Path && (p.IsAsking || p.IsBusy)))
					return;
				foreach (var done in Prompts.Where(p => p.Path == status.Path).ToList())
					Prompts.Remove(done);
				Prompts.Add(WatchPromptViewModel.Ask(status));
			}
			// Best-effort: the scan's own result is already on screen.
			catch (Exception)
			{
			}
		}

		public async Task AnswerAsync(WatchPromptViewModel prompt, bool watch)
		{
			if (!watch)
			{
				Prompts.Remove(prompt);
				return;
			}
			// Which folders inside, as the toolbar's Watch asks; Cancel leaves the question standing.
			if (await Utils.MediaMind.FolderChoicesDialog.ShowAsync(prompt.Path, Utils.MediaMind.FolderChoicesFor.Watch) is not { } chosen)
				return;
			prompt.ShowBusy();
			// Just scanned for people: its new pictures are sorted against them too.
			await SetWatchAsync(prompt.Path, true, prompt, faces: true);
			if (chosen.Restored > 0)
				await Utils.MediaMind.FolderChoicesDialog.ScanAgainAsync(prompt.Path, watching: true);
		}

		// "Look for faces too" on a copies-only line.
		public async Task AddFacesAsync(WatchPromptViewModel prompt)
		{
			prompt.ShowBusy();
			await SetWatchAsync(prompt.Path, true, prompt, faces: true);
		}

		// The toolbar button: the result shows on the strip, where the scan prompts appear too.
		public async Task SetWatchAsync(string path, bool watch, WatchPromptViewModel? prompt = null, bool? faces = null)
		{
			if (prompt is null)
			{
				foreach (var old in Prompts.Where(p => p.Path == path).ToList())
					Prompts.Remove(old);
				prompt = WatchPromptViewModel.Busy(path);
				Prompts.Add(prompt);
			}
			try
			{
				// From the prompt after a scan (faces is set) the folder has just been checked.
				var check = watch && faces is null;
				var status = check
					? await Utils.MediaMind.WatchedFolders.StartAsync(path)
					: await Utils.MediaMind.WatchedFolders.SetAsync(path, watch, faces);
				prompt.ShowDone(status, watch, check);
			}
			catch (Exception ex)
			{
				prompt.ShowError(ex.Message);
			}
		}

		public void Dismiss(WatchPromptViewModel prompt)
			=> Prompts.Remove(prompt);

		public void ShowCovered(WatchStatus status)
		{
			foreach (var old in Prompts.Where(p => p.Path == status.Path).ToList())
				Prompts.Remove(old);
			var prompt = WatchPromptViewModel.Busy(status.Path);
			prompt.ShowDone(status, true);
			Prompts.Add(prompt);
		}

		// Every job type of the engine has words here (backend tests/test_pages.py checks it).
		public static string JobTitle(string jobType) => jobType switch
		{
			"faces" => "MediaMind_JobType_Faces".GetLocalizedResource(),
			"dedupe" => "MediaMind_JobType_Dedupe".GetLocalizedResource(),
			"organize-execute" => "MediaMind_JobType_Organize".GetLocalizedResource(),
			"people-move" => "MediaMind_JobRunning_PeopleMove".GetLocalizedResource(),
			"ingest" => "MediaMind_JobRunning_NewFiles".GetLocalizedResource(),
			"copies-recheck" => "MediaMind_JobRunning_CopiesRecheck".GetLocalizedResource(),
			"people-move-plan" or "inbox-move-plan" => "MediaMind_JobRunning_MovePlan".GetLocalizedResource(),
			"teach-sort" => "MediaMind_JobRunning_Sort".GetLocalizedResource(),
			"auto-file" => "MediaMind_JobRunning_AutoFile".GetLocalizedResource(),
			"dedupe-execute" or "inbox-remove-copies" => "MediaMind_JobRunning_RemoveCopies".GetLocalizedResource(),
			"video-fingerprints" => "MediaMind_JobRunning_VideoFingerprints".GetLocalizedResource(),
			"misplaced-move" => "MediaMind_JobRunning_MisplacedMove".GetLocalizedResource(),
			"auto-file-undo" => "MediaMind_JobRunning_AutoFileUndo".GetLocalizedResource(),
			"folder-choices" => "MediaMind_JobRunning_FolderChoices".GetLocalizedResource(),
			"provider-download" => "MediaMind_JobRunning_ModelDownload".GetLocalizedResource(),
			"global-move-execute" or "people-move-everywhere" or "faces-merge-execute" or "faces-materialize-execute" => "MediaMind_JobRunning_PeopleMove".GetLocalizedResource(),
			"people-export" => "MediaMind_JobRunning_PeopleExport".GetLocalizedResource(),
			"people-recheck" => "MediaMind_JobRunning_PeopleRecheck".GetLocalizedResource(),
			"studio-collage" => "MediaMind_JobRunning_Collage".GetLocalizedResource(),
			// Never a raw code on screen.
			_ => "MediaMind_JobRunning_Other".GetLocalizedResource(),
		};

		// The folder's name is looked up once; the row shows the id-less title until it arrives.
		private string LibraryName(string libraryId)
		{
			if (libraryNames.TryGetValue(libraryId, out var name))
				return name;

			_ = LoadLibraryNamesAsync();
			return string.Empty;
		}

		private async Task LoadLibraryNamesAsync()
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;

				foreach (var library in await engine.Api.Libraries.ListAsync())
					libraryNames[library.Id] = library.Name;

				await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() =>
				{
					foreach (var row in Rows)
						row.LibraryName = NameOf(row.LibraryId);
				});
			}
			// Best-effort: the title just stays without the folder name.
			catch (Exception)
			{
			}
		}

		public string? NameOf(string libraryId)
			=> libraryNames.TryGetValue(libraryId, out var name) ? name : null;
	}

	// One running (or just finished) job, worded for a person.
	public sealed partial class ScanJobRowViewModel : ObservableObject
	{
		private readonly string jobTitle;
		private JobSnapshot? last;
		private string? lastKey;
		private DateTimeOffset lastChange = DateTimeOffset.UtcNow;

		public string JobId { get; }

		public DateTimeOffset FinishedAt { get; private set; } = DateTimeOffset.MaxValue;

		public bool IsFinished { get; private set; }

		public bool IsFailed { get; private set; }

		public string JobType { get; private set; } = string.Empty;

		// Jobs that stop cleanly: scans only read files (a stopped scan saves nothing), and a
		// stopped move puts back what it already moved. Deleting and organizing have no undo on a
		// stop yet, so they don't offer one.
		private static readonly HashSet<string> Cancellable = ["faces", "dedupe", "teach-sort", "people-move-plan", "people-move", "studio-collage"];

		public bool IsMove => JobType == "people-move";

		public bool IsCollage => JobType == "studio-collage";

		private bool cancelRequested;

		public Visibility CancelVisibility
			=> !IsFinished && !cancelRequested && Cancellable.Contains(JobType) ? Visibility.Visible : Visibility.Collapsed;

		public void MarkCancelling()
		{
			cancelRequested = true;
			PhaseText = (IsMove ? "MediaMind_JobStoppingMove" : "MediaMind_JobStopping").GetLocalizedResource();
			DetailText = string.Empty;
			OnPropertyChanged(nameof(CancelVisibility));
		}

		public string LibraryId { get; }

		public ScanJobRowViewModel(string jobId, string libraryId, string jobTitle, string libraryName)
		{
			JobId = jobId;
			LibraryId = libraryId;
			this.jobTitle = jobTitle;
			LibraryName = libraryName;
			title = BuildTitle();
		}

		private string? libraryName;
		public string? LibraryName
		{
			get => libraryName;
			set
			{
				if (SetProperty(ref libraryName, value))
					Title = BuildTitle();
			}
		}

		// Who it is for; the folder has its own line (WhereText), and is named here only while that is not known.
		private string person = string.Empty;

		private string BuildTitle()
			=> (person.Length > 0 ? person : folder.Length > 0 ? string.Empty : LibraryName) is { Length: > 0 } about
				? Utils.MediaMind.Counts.Format("MediaMind_ScanTitle".GetLocalizedResource(), jobTitle, about)
				: jobTitle;

		// The folder it works in right now, as a path; the whole of it on hover.
		private string folder = string.Empty;

		public string WhereText { get; private set; } = string.Empty;

		public string WhereTip { get; private set; } = string.Empty;

		public Visibility WhereVisibility => WhereText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private void SetWhere(JobSnapshot job)
		{
			if ((job.Folder ?? string.Empty) == folder && (job.Person ?? string.Empty) == person)
				return;
			folder = job.Folder ?? string.Empty;
			person = job.Person ?? string.Empty;
			WhereText = Utils.MediaMind.MediaMindPaths.Short(folder);
			WhereTip = Utils.MediaMind.MediaMindPaths.OnMappedDrive(folder);
			Title = BuildTitle();
			OnPropertyChanged(nameof(WhereText));
			OnPropertyChanged(nameof(WhereTip));
			OnPropertyChanged(nameof(WhereVisibility));
			OnPropertyChanged(nameof(CompactText));
		}

		private string title;
		public string Title
		{
			get => title;
			private set => SetProperty(ref title, value);
		}

		private string phaseText = string.Empty;
		public string PhaseText
		{
			get => phaseText;
			private set => SetProperty(ref phaseText, value);
		}

		// Everything the scan does, ticked off as it goes; empty for jobs without a plan.
		private string stepsText = string.Empty;
		public string StepsText
		{
			get => stepsText;
			private set
			{
				if (SetProperty(ref stepsText, value))
					OnPropertyChanged(nameof(StepsVisibility));
			}
		}

		public Visibility StepsVisibility => string.IsNullOrEmpty(StepsText) ? Visibility.Collapsed : Visibility.Visible;

		private string percentText = string.Empty;
		public string PercentText
		{
			get => percentText;
			private set => SetProperty(ref percentText, value);
		}

		// "✓ Find copies    ● Find faces    ○ Sort into people": done, running, still to come.
		public static string StepLine(JobSnapshot job)
			=> job.Steps is not { } steps ? string.Empty : string.Join("      ", steps.Select((step, i)
				=> $"{(i < job.Step ? "✓" : i == job.Step ? "●" : "○")} {$"MediaMind_ScanStep_{step}".GetLocalizedResource()}"));

		// "Step 2 of 4: Looking for faces — 12 of 90"
		public static string StepSentence(JobSnapshot job, string doing)
			=> job.Steps is not { Count: > 1 } steps ? doing
				: Utils.MediaMind.Counts.Format("MediaMind_ScanStepOf".GetLocalizedResource(), job.Step + 1, steps.Count, doing);

		private string countersText = string.Empty;
		public string CountersText
		{
			get => countersText;
			private set => SetProperty(ref countersText, value);
		}

		private string detailText = string.Empty;
		public string DetailText
		{
			get => detailText;
			private set
			{
				if (SetProperty(ref detailText, value))
					OnPropertyChanged(nameof(DetailVisibility));
			}
		}

		public Visibility DetailVisibility => string.IsNullOrEmpty(DetailText) ? Visibility.Collapsed : Visibility.Visible;

		private string heartbeatText = string.Empty;
		public string HeartbeatText
		{
			get => heartbeatText;
			private set
			{
				if (SetProperty(ref heartbeatText, value))
					OnPropertyChanged(nameof(HeartbeatVisibility));
			}
		}

		public Visibility HeartbeatVisibility => string.IsNullOrEmpty(HeartbeatText) ? Visibility.Collapsed : Visibility.Visible;

		private double progress;
		public double Progress
		{
			get => progress;
			private set => SetProperty(ref progress, value);
		}

		private bool isIndeterminate = true;
		public bool IsIndeterminate
		{
			get => isIndeterminate;
			private set => SetProperty(ref isIndeterminate, value);
		}

		// A queued job does no work yet: no moving bar, no spinner (the engine's queue, docs/WORK_SCHEDULING.md).
		public bool IsQueued { get; private set; }

		public Visibility ProgressVisibility => IsFinished || IsQueued ? Visibility.Collapsed : Visibility.Visible;

		public Visibility DismissVisibility => IsFailed || DuplicateGroups > 0 || IsFinished && cancelRequested ? Visibility.Visible : Visibility.Collapsed;

		// Sets of copies the people scan's first stage found (result["duplicates"]["groups"]).
		public int DuplicateGroups { get; private set; }

		public Visibility ReviewDuplicatesVisibility => DuplicateGroups > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string ReviewDuplicatesText => Utils.MediaMind.Counts.Format("MediaMind_ScanReviewDuplicates".GetLocalizedResource(), DuplicateGroups);

		// A people scan reports them under "duplicates"; a duplicates-only scan at the top.
		private static int DuplicateGroupsIn(JobSnapshot job)
			=> job.Type == "dedupe"
				? ResultInt(job, "groups")
				: job.Result is not null && job.Result.TryGetValue("duplicates", out var value)
					&& value is JsonElement { ValueKind: JsonValueKind.Object } d
					&& d.TryGetProperty("groups", out var groups) && groups.TryGetInt32(out var n) ? n : 0;

		private static int ResultInt(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var value) && value is JsonElement element
				&& element.TryGetInt32(out var n) ? n : 0;

		internal static bool ResultTrue(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var value) && value is JsonElement { ValueKind: JsonValueKind.True };

		// What the job did, in its own words: a removal never reports "0 faces found" (2026-09-28).
		private static string FinishedMessage(JobSnapshot job, IReadOnlyDictionary<string, long>? stats)
		{
			string F(string key, params object[] args) => Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);
			return job.Type switch
			{
				"faces" when ResultTrue(job, "rescan") => F("MediaMind_NoFaceScanDone", ResultInt(job, "found"), ResultInt(job, "files")),
				"faces" => F("MediaMind_ScanFinished", stats?.GetValueOrDefault("files") ?? 0, stats?.GetValueOrDefault("faces") ?? 0, stats?.GetValueOrDefault("unreadable") ?? 0),
				"dedupe" => F("MediaMind_JobDoneDuplicates", ResultInt(job, "groups")),
				"people-export" => F("MediaMind_JobDoneExported", ResultInt(job, "files")),
				"people-recheck" => F("MediaMind_JobDoneRecheck", ResultInt(job, "added"), ResultInt(job, "taken_back")),
				"studio-collage" => F("MediaMind_JobDoneCollage"),
				_ => DoneKeyOf(job) is { } key ? F(key, DoneCountOf(job)) : "MediaMind_JobDone".GetLocalizedResource(),
			};
		}

		// Results that are a plain count, so repeats of the same action can add up on one line.
		private static string? DoneKeyOf(JobSnapshot job) => job.Type switch
		{
			"inbox-remove-copies" when ResultInt(job, "handled") == 0 => null,
			"dedupe-execute" or "inbox-remove-copies" => ResultTrue(job, "permanent") ? "MediaMind_JobDoneDeleted" : "MediaMind_JobDoneRecycled",
			"people-move" or "global-move-execute" or "auto-file" => "MediaMind_JobDoneMoved",
			_ => null,
		};

		private static int DoneCountOf(JobSnapshot job)
			=> ResultInt(job, job.Type is "dedupe-execute" or "inbox-remove-copies" ? "handled" : "moved");

		private string? doneKey;
		private int doneCount;

		private bool CanMerge => IsFinished && !IsFailed && !cancelRequested && doneKey is not null;

		public bool CanMergeWith(ScanJobRowViewModel other)
			=> other != this && CanMerge && other.CanMerge && other.JobType == JobType && other.LibraryId == LibraryId && other.doneKey == doneKey;

		public void Absorb(ScanJobRowViewModel earlier)
		{
			doneCount += earlier.doneCount;
			PhaseText = Utils.MediaMind.Counts.Format(doneKey!.GetLocalizedResource(), doneCount);
			FinishedAt = DateTimeOffset.UtcNow;
			OnPropertyChanged(nameof(CompactText));
		}

		public Visibility RunningVisibility => IsFinished || IsQueued ? Visibility.Collapsed : Visibility.Visible;

		public Visibility QueuedVisibility => !IsFinished && IsQueued ? Visibility.Visible : Visibility.Collapsed;

		public Visibility SucceededVisibility => IsFinished && !IsFailed ? Visibility.Visible : Visibility.Collapsed;

		public Visibility FailedVisibility => IsFailed ? Visibility.Visible : Visibility.Collapsed;

		public Visibility StatusVisibility => IsFailed ? Visibility.Collapsed : Visibility.Visible;

		// The bar's one line for a finished job: the result and the folder it happened in.
		public string CompactText => (WhereText.Length > 0 ? WhereText : LibraryName) is { Length: > 0 } where ? $"{PhaseText} ({where})" : PhaseText;

		public void Update(JobSnapshot job)
		{
			last = job;
			SetWhere(job);
			if (JobType != job.Type)
			{
				JobType = job.Type;
				OnPropertyChanged(nameof(CancelVisibility));
			}

			// Anything that moves counts as alive; the heartbeat only speaks when nothing does.
			var queued = job.State == "queued";
			if (queued != IsQueued)
			{
				IsQueued = queued;
				OnPropertyChanged(nameof(ProgressVisibility));
				OnPropertyChanged(nameof(RunningVisibility));
				OnPropertyChanged(nameof(QueuedVisibility));
			}

			var key = $"{job.Phase}|{job.Detail}|{job.Done}";
			if (key != lastKey)
			{
				lastKey = key;
				lastChange = DateTimeOffset.UtcNow;
			}

			var stats = job.Stats;
			// "0 faces found · 0 not scanned" while files are still being listed or identified read as a
			// stopped scan (2026-10-11, a slow vault): the counters start with the face search.
			var countersMeanSomething = job.Phase is not ("" or "scanning" or "reading" or "hashing" or "duplicates");
			CountersText = countersMeanSomething && stats is not null && stats.TryGetValue("faces", out var faces)
				? Utils.MediaMind.Counts.Format("MediaMind_ScanCounters".GetLocalizedResource(), faces, stats.GetValueOrDefault("unreadable"))
				: string.Empty;

			switch (job.State)
			{
				case "succeeded":
					DuplicateGroups = DuplicateGroupsIn(job);
					doneKey = DoneKeyOf(job);
					doneCount = DoneCountOf(job);
					Finish(false, FinishedMessage(job, stats));
					OnPropertyChanged(nameof(ReviewDuplicatesVisibility));
					OnPropertyChanged(nameof(ReviewDuplicatesText));
					return;
				case "failed":
					Finish(true, Utils.MediaMind.Counts.Format("MediaMind_ScanStopped".GetLocalizedResource(), job.Error));
					return;
				case "cancelled":
					Finish(false, CancelledMessage(job));
					return;
			}

			var planned = job.State == "running" && job.Steps is { Count: > 0 };
			PhaseText = job.State == "queued" ? "MediaMind_ScanQueued".GetLocalizedResource() : StepSentence(job, PhaseSentence(job));
			StepsText = planned ? StepLine(job) : string.Empty;
			PercentText = planned ? $"{(int)job.Percent}%" : string.Empty;
			DetailText = string.IsNullOrEmpty(job.Detail) || job.Phase is "scanning" or "reading"
				? string.Empty
				: Utils.MediaMind.Counts.Format("MediaMind_ScanNow".GetLocalizedResource(), job.Detail);

			// A planned scan has one bar for the whole job; an inner step's count only shows in words.
			var counted = job.Total > 0 && job.Phase is not "scanning";
			IsIndeterminate = !planned && !counted;
			Progress = planned ? job.Percent : counted ? Math.Min(100d, job.Done * 100d / job.Total) : 0;
			OnPropertyChanged(nameof(ProgressVisibility));
		}

		// What a stop left behind, in plain words: nothing for a scan, the files put back for a move.
		private static string CancelledMessage(JobSnapshot job)
		{
			if (job.Type != "people-move")
				return "MediaMind_JobStoppedNothingChanged".GetLocalizedResource();
			var back = job.Result is not null && job.Result.TryGetValue("rolled_back", out var value) && value is JsonElement element
				&& element.TryGetInt32(out var n) ? n : 0;
			return back > 0
				? Utils.MediaMind.Counts.Format("MediaMind_JobStoppedPutBack".GetLocalizedResource(), back)
				: "MediaMind_JobStoppedNothingMoved".GetLocalizedResource();
		}

		private void Finish(bool failed, string message)
		{
			IsFinished = true;
			IsFailed = failed;
			FinishedAt = DateTimeOffset.UtcNow;
			PhaseText = message;
			// The finished message carries its own counts.
			CountersText = string.Empty;
			StepsText = string.Empty;
			PercentText = string.Empty;
			DetailText = string.Empty;
			HeartbeatText = string.Empty;
			IsIndeterminate = false;
			Progress = 100;
			OnPropertyChanged(nameof(ProgressVisibility));
			OnPropertyChanged(nameof(DismissVisibility));
			OnPropertyChanged(nameof(CancelVisibility));
			OnPropertyChanged(nameof(RunningVisibility));
			OnPropertyChanged(nameof(SucceededVisibility));
			OnPropertyChanged(nameof(FailedVisibility));
			OnPropertyChanged(nameof(StatusVisibility));
		}

		private static string PhaseSentence(JobSnapshot job)
		{
			string F(string key, params object[] args) => Utils.MediaMind.Counts.Format($"MediaMind_ScanPhase_{key}".GetLocalizedResource(), args);

			return job.Phase switch
			{
				"scanning" => F("scanning", string.IsNullOrEmpty(job.Detail) ? $"{job.Done} files found so far" : job.Detail),
				"reading" => F("reading", job.Done, job.Total),
				"hashing" => F("hashing", job.Done, job.Total),
				"detecting" => F("detecting", job.Done, job.Total),
				"retrying" => F("retrying", job.Done, job.Total),
				"clustering" => F("clustering"),
				"saving" => F("saving"),
				"sorting" => F("sorting"),
				"checking" when !string.IsNullOrEmpty(job.Detail) && job.Type is "people-move" or "people-move-plan" or "teach-sort"
					=> F("checkingFolders", job.Done, job.Total),
				"checking" => F("checking", job.Done, job.Total),
				"comparing" => F("comparing", job.Done, job.Total),
				"moving" => F("moving", job.Done, job.Total),
				"deleting" => F("deleting", job.Done, job.Total),
				"undoing" => F("undoing", job.Done, job.Total),
				"reviewable" => F("reviewable"),
				"rendering" => F("rendering", job.Done, job.Total),
				"zipping" => F("zipping", job.Done, job.Total),
				"new-files" => F("newFiles", job.Done, job.Total),
				"new-copies" => F("newCopies"),
				"new-faces" => F("newFaces", job.Done, job.Total),
				"duplicates" => job.Total > 0 ? F("duplicates", job.Done, job.Total) : F("duplicatesStart"),
				// An unmapped phase still reads as a sentence, never as a raw code with "0 of 0".
				_ when job.Total > 0 => F("other", job.Phase, job.Done, job.Total),
				_ => job.Phase,
			};
		}

		// Once a second: a file that takes long says so, instead of the strip looking frozen.
		public void Tick()
		{
			if (IsFinished || last is null)
				return;

			var quiet = (DateTimeOffset.UtcNow - lastChange).TotalSeconds;
			HeartbeatText = quiet >= 10 && last.Phase is "hashing" or "detecting" or "retrying"
				? Utils.MediaMind.Counts.Format("MediaMind_ScanStillWorking".GetLocalizedResource(), (int)quiet)
				: string.Empty;
		}
	}
}

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// One line on the strip: the offer to watch a scanned folder, then what the answer did.
	public sealed partial class WatchPromptViewModel : ObservableObject
	{
		private static readonly TimeSpan DoneLinger = ArrivalsLineViewModel.Shown;
		private static readonly TimeSpan OfferLinger = TimeSpan.FromSeconds(20);

		public string Path { get; }

		public string WhereText { get; }

		public string WhereTip { get; }

		private WatchPromptViewModel(string path)
		{
			Path = path;
			WhereText = Utils.MediaMind.MediaMindPaths.Short(path, 90);
			WhereTip = Utils.MediaMind.MediaMindPaths.OnMappedDrive(path);
		}

		private static string F(string key, params object?[] args)
			=> Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);

		public static WatchPromptViewModel Ask(WatchStatus status)
		{
			var name = Utils.MediaMind.WatchedFolders.FolderName(status.Path);
			var some = status.WatchedInside.Count > 0;
			return new(status.Path)
			{
				Text = some
					? F(status.WatchedInside.Count == 1 ? "MediaMind_WatchAskRestOne" : "MediaMind_WatchAskRest", Utils.MediaMind.WatchedFolders.NameList(status.WatchedInside), name)
					: F("MediaMind_WatchAsk", name),
				WatchText = some ? F("MediaMind_WatchAllOf", name) : F("MediaMind_Watch"),
				IsAsking = true,
			};
		}

		public static WatchPromptViewModel Busy(string path)
		{
			var prompt = new WatchPromptViewModel(path);
			prompt.ShowBusy();
			return prompt;
		}

		// Kept on screen while open: auto-closes only after a result.
		public DateTimeOffset CloseAt { get; private set; } = DateTimeOffset.MaxValue;

		private string text = string.Empty;
		public string Text
		{
			get => text;
			private set => SetProperty(ref text, value);
		}

		public string WatchText { get; private init; } = string.Empty;

		private bool isAsking;
		public bool IsAsking
		{
			get => isAsking;
			private set
			{
				if (SetProperty(ref isAsking, value))
				{
					OnPropertyChanged(nameof(AskVisibility));
					OnPropertyChanged(nameof(CloseVisibility));
				}
			}
		}

		private bool isBusy;
		public bool IsBusy
		{
			get => isBusy;
			private set
			{
				if (SetProperty(ref isBusy, value))
				{
					OnPropertyChanged(nameof(BusyVisibility));
					OnPropertyChanged(nameof(CloseVisibility));
					OnPropertyChanged(nameof(IconVisibility));
				}
			}
		}

		private bool isError;
		public bool IsError
		{
			get => isError;
			private set
			{
				if (SetProperty(ref isError, value))
				{
					OnPropertyChanged(nameof(ErrorVisibility));
					OnPropertyChanged(nameof(IconVisibility));
				}
			}
		}

		public Visibility ErrorVisibility => IsError ? Visibility.Visible : Visibility.Collapsed;

		public Visibility IconVisibility => IsError || IsBusy ? Visibility.Collapsed : Visibility.Visible;

		public Visibility AskVisibility => IsAsking ? Visibility.Visible : Visibility.Collapsed;

		public Visibility BusyVisibility => IsBusy ? Visibility.Visible : Visibility.Collapsed;

		public Visibility CloseVisibility => !IsAsking && !IsBusy ? Visibility.Visible : Visibility.Collapsed;

		// Watching started copies only: "Look for faces too" sits on the line.
		private bool canAddFaces;
		public bool CanAddFaces
		{
			get => canAddFaces;
			private set
			{
				if (SetProperty(ref canAddFaces, value))
					OnPropertyChanged(nameof(AddFacesVisibility));
			}
		}

		public Visibility AddFacesVisibility => CanAddFaces ? Visibility.Visible : Visibility.Collapsed;

		public void ShowBusy()
		{
			IsAsking = false;
			CanAddFaces = false;
			CloseAt = DateTimeOffset.MaxValue;
			IsBusy = true;
			Text = F("MediaMind_WatchWorking", Utils.MediaMind.WatchedFolders.FolderName(Path));
		}

		public void ShowDone(WatchStatus status, bool watched, bool checking = false)
		{
			IsBusy = false;
			Text = checking
				? F("MediaMind_WatchStartedChecking", Utils.MediaMind.WatchedFolders.FolderName(status.Path))
				: watched
				? Utils.MediaMind.WatchedFolders.StartedText(status)
				: F("MediaMind_WatchStopped", Utils.MediaMind.WatchedFolders.FolderName(status.Path));
			CanAddFaces = watched && status.Watched && !status.Faces && status.DuplicatesOnlyBy is null;
			CloseAt = DateTimeOffset.UtcNow + (CanAddFaces ? OfferLinger : DoneLinger);
		}

		public void ShowError(string message)
		{
			IsBusy = false;
			IsError = true;
			Text = F("MediaMind_WatchFailed", Utils.MediaMind.WatchedFolders.FolderName(Path), message);
		}
	}

	// "3 files still downloading in Arrivals", with their names on hover.
	public sealed partial class DownloadsLineViewModel(string key) : ObservableObject
	{
		public string Key { get; } = key;

		public string Text { get; private set; } = string.Empty;

		public string DetailText { get; private set; } = string.Empty;

		public string NamesText { get; private set; } = string.Empty;

		// The folder most of them lie in, to open.
		public string FolderPath { get; private set; } = string.Empty;

		public void Update(List<DownloadingFile> files)
		{
			Text = Utils.MediaMind.Counts.Format(Strings.MediaMind_DownloadingLine.GetLocalizedResource(), files.Count, files[0].Folder);
			DetailText = (files[0].Watched ? Strings.MediaMind_DownloadingWatched : Strings.MediaMind_DownloadingNotWatched).GetLocalizedResource();
			NamesText = string.Join("\n", files.Take(20).Select(f => SystemIO.Path.GetFileName(f.Path)));
			FolderPath = Utils.MediaMind.MediaMindPaths.OnMappedDrive(files.GroupBy(f => SystemIO.Path.GetDirectoryName(f.Path) ?? "").OrderByDescending(g => g.Count()).First().Key);
			OnPropertyChanged(string.Empty);
		}
	}
}
