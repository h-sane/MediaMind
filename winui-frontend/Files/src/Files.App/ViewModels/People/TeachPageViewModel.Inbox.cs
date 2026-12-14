// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.ViewModels.People
{
	// Inboxes (backend core/folder_role.py): folders pictures arrive in (Downloads, Telegram) and get
	// sorted out of, into each person's own folder. Nobody belongs to an inbox, so there are no
	// guests here; the list leads with who is ready to move.
	// Move takes only the files in the folder on screen (and the subfolder picked in it), in an
	// inbox and in a people folder alike; there is no move from every folder at once.
	// Backend: api/routes/folder_inbox.py.
	public sealed partial class TeachPageViewModel
	{
		private FolderRoleInfo? role;
		private InboxReady? inboxReady;
		private bool watched;
		private bool autoFile;

		public bool IsInbox => role is { Role: "inbox", Guessed: false };

		public Visibility InboxVisibility => IsInbox ? Visibility.Visible : Visibility.Collapsed;

		// "Move everyone ready": always in an inbox, and in a people folder once it holds someone's files.
		public Visibility MoveAllVisibility => IsInbox || ReadyTotal > 0 ? Visibility.Visible : Visibility.Collapsed;

		// Asked once, at the top, until the user says which kind of folder this is.
		public Visibility RoleQuestionVisibility => role is { Guessed: true } && UnscannedFolder.Length == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility RoleChipVisibility => role is { Guessed: false } ? Visibility.Visible : Visibility.Collapsed;

		public string RoleChipText => (IsInbox ? Strings.MediaMind_RoleInbox : Strings.MediaMind_RolePeopleFolder).GetLocalizedResource();

		public string RoleQuestionText => role is { Role: "inbox", Reason.Length: > 0 }
			? Strings.MediaMind_RoleQuestion.GetLocalizedResource() + " " + role.Reason
			: Strings.MediaMind_RoleQuestion.GetLocalizedResource();

		public bool IsPeopleFolder => role is { Role: "people", Guessed: false };

		// The guess is the button that stands out.
		public Style InboxAnswerStyle => AnswerStyle(role is { Role: "inbox" });

		public Style PeopleAnswerStyle => AnswerStyle(role is { Role: "people" });

		private static Style AnswerStyle(bool guessed)
			=> (Style)Application.Current.Resources[guessed ? "AccentButtonStyle" : "DefaultButtonStyle"];

		public Visibility AutoFileVisibility => IsInbox && watched ? Visibility.Visible : Visibility.Collapsed;

		public bool AutoFile
		{
			get => autoFile;
			set
			{
				if (value != autoFile)
					_ = SetAutoFileAsync(value);
			}
		}

		public int ReadyTotal => inboxReady?.ReadyTotal ?? 0;

		public int NoFolderFiles => inboxReady?.NoFolderFiles ?? 0;

		public InboxReady? Ready => inboxReady;

		public string CopiesText => Utils.MediaMind.Counts.Format(Strings.MediaMind_CopiesCompare.GetLocalizedResource(), Utils.MediaMind.FoundCopies.Of(LibraryId).Count);

		public Visibility CopiesVisibility => Utils.MediaMind.FoundCopies.Of(LibraryId).Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		// A move just left exact copies behind: the page shows them when nothing else is waiting.
		public event EventHandler? CopiesFound;

		public string MoveAllText => Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxMoveAll.GetLocalizedResource(), ReadyTotal);

		public bool CanMoveAll => ReadyTotal > 0 && !LibraryQueue.IsPending(LibraryId, MoveKey(null));

		// Guests' files the user confirmed, going out to their own folders outside this one. "Move
		// everyone" keeps to folders inside this one, so these go with their own button.
		public int GuestsReadyTotal => IsInbox ? 0 : inboxReady?.GuestsReadyTotal ?? 0;

		public int ConfirmTotal => IsInbox ? 0 : inboxReady?.ConfirmTotal ?? 0;

		private const string GuestsMoveKey = "move:guests";

		public Visibility MoveGuestsVisibility => GuestsReadyTotal > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string MoveGuestsText => Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxMoveGuests.GetLocalizedResource(), GuestsReadyTotal);

		public bool CanMoveGuests => GuestsReadyTotal > 0 && !LibraryQueue.IsPending(LibraryId, GuestsMoveKey);

		private InboxPerson? SelectedInboxPerson
			=> SelectedFilter is { Kind: TeachFilterKind.Person } f
				? inboxReady?.People.FirstOrDefault(p => string.Equals(p.Name, f.Name, StringComparison.CurrentCultureIgnoreCase))
				: null;

		// The person bar's button says what it moves and where, in any folder.
		public string MoveFilesText => LibraryQueue.IsPending(LibraryId, MoveKey(SelectedPersonName))
			? Strings.MediaMind_MoveWaiting.GetLocalizedResource()
			: SelectedInboxPerson is { Ready: > 0, Folder: { } folder } p
				? Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxMovePerson.GetLocalizedResource(), p.Ready, SystemIO.Path.GetFileName(folder.TrimEnd('\\')))
				: Strings.MediaMind_InboxNothingToMove.GetLocalizedResource();

		public Visibility MembershipSwitchVisibility => IsInbox ? Visibility.Collapsed : Visibility.Visible;

		private void OnInboxChanged()
		{
			OnPropertyChanged(nameof(IsInbox));
			OnPropertyChanged(nameof(InboxVisibility));
			OnPropertyChanged(nameof(MoveAllVisibility));
			OnPropertyChanged(nameof(RoleQuestionVisibility));
			OnPropertyChanged(nameof(RoleChipVisibility));
			OnPropertyChanged(nameof(RoleChipText));
			OnPropertyChanged(nameof(RoleQuestionText));
			OnPropertyChanged(nameof(IsPeopleFolder));
			OnPropertyChanged(nameof(InboxAnswerStyle));
			OnPropertyChanged(nameof(PeopleAnswerStyle));
			OnPropertyChanged(nameof(AutoFileVisibility));
			OnPropertyChanged(nameof(AutoFile));
			OnPropertyChanged(nameof(ReadyTotal));
			OnPropertyChanged(nameof(MoveAllText));
			OnPropertyChanged(nameof(CanMoveAll));
			OnPropertyChanged(nameof(GuestsReadyTotal));
			OnPropertyChanged(nameof(ConfirmTotal));
			OnPropertyChanged(nameof(MoveGuestsVisibility));
			OnPropertyChanged(nameof(MoveGuestsText));
			OnPropertyChanged(nameof(CanMoveGuests));
			OnPropertyChanged(nameof(MoveFilesText));
			OnPropertyChanged(nameof(MembershipSwitchVisibility));
			OnPropertyChanged(nameof(CanMoveFiles));
			OnPropertyChanged(nameof(CopiesText));
			OnPropertyChanged(nameof(CopiesVisibility));
		}

		// Part of every load; a folder the engine can't answer for stays a people folder.
		private async Task<bool> LoadInboxAsync(MediaMindApiClient api, Library? library)
		{
			try
			{
				watched = library?.Watched ?? false;
				role = await api.Teach.RoleAsync(LibraryId);
				inboxReady = WithoutCopies(await api.Teach.InboxReadyAsync(LibraryId, SelectedFolder?.Path));
				autoFile = IsInbox && watched && (await api.Teach.AutoFileAsync(LibraryId)).Enabled;
			}
			catch (Exception)
			{
				role = null;
				inboxReady = null;
			}
			return true;
		}

		// A subfolder was picked: what is ready to move is counted again, for it alone.
		private async Task LoadReadyAsync()
		{
			if (await ApiAsync() is not { } api)
				return;
			var under = SelectedFolder?.Path;
			InboxReady? ready;
			try
			{
				ready = WithoutCopies(await api.Teach.InboxReadyAsync(LibraryId, under));
			}
			// Engine busy or gone: the next load of the page catches up.
			catch (Exception)
			{
				return;
			}
			OnUi(() =>
			{
				// Another subfolder was picked meanwhile: its own count is on the way.
				if (!string.Equals(under, SelectedFolder?.Path, StringComparison.OrdinalIgnoreCase))
					return;
				inboxReady = ready;
				OnInboxChanged();
				BuildFilters(lastPeople);
				ApplyFilter(keepOrder: true);
			});
		}

		// The engine counts by name; files a move already found as exact copies would not move.
		private InboxReady WithoutCopies(InboxReady ready)
		{
			var copies = Utils.MediaMind.FoundCopies.Of(LibraryId).Where(c => c.LibraryId == LibraryId).ToList();
			if (copies.Count == 0)
				return ready;
			int There(string? folder) => copies.Count(c => string.Equals(c.Folder.TrimEnd('\\'), folder?.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase));
			return ready with
			{
				ReadyTotal = Math.Max(0, ready.ReadyTotal - copies.Count),
				People = ready.People.Select(p => p with { Ready = Math.Max(0, p.Ready - There(p.Folder)) }).ToList(),
			};
		}

		// Watch was switched while the page is open: "Move by itself" comes and goes with it.
		public async Task RefreshWatchedAsync()
		{
			if (!IsInbox || await ApiAsync() is not { } api)
				return;
			try
			{
				watched = (await api.Libraries.WatchStatusOfLibraryAsync(LibraryId)).Watched;
				autoFile = watched && (await api.Teach.AutoFileAsync(LibraryId)).Enabled;
				OnUi(OnInboxChanged);
			}
			// Engine busy or gone: the next load of the page catches up.
			catch (Exception)
			{
			}
		}

		public Task SetRoleAsync(string? value)
			=> RunAsync(Strings.MediaMind_ActivityRole.GetLocalizedResource(), async api =>
			{
				role = await api.Teach.SetRoleAsync(LibraryId, value);
				OnUi(OnInboxChanged);
			});

		private Task SetAutoFileAsync(bool on)
			=> RunAsync(Strings.MediaMind_ActivityRole.GetLocalizedResource(), async api =>
			{
				autoFile = (await api.Teach.SetAutoFileAsync(LibraryId, on)).Enabled;
				ShowStatus(InfoBarSeverity.Success, (autoFile ? Strings.MediaMind_InboxAutoFileOn : Strings.MediaMind_InboxAutoFileOff).GetLocalizedResource(), string.Empty);
			});

		// The left list in an inbox: who can move now, then who needs a folder first. People only
		// named elsewhere, with nothing here, are left out: there is nothing of theirs to sort.
		private void AddInboxPeople(List<TeachFilterItem> rows, List<TeachFilterItem> shown,
			IReadOnlyList<TeachPerson> people, Func<TeachPerson, TeachFilterItem> row)
		{
			// Someone already listed keeps their place; counts changing must not reshuffle the list.
			int Place(TeachPerson p)
			{
				var at = shown.FindIndex(f => f.PersonId == p.PersonId);
				return at < 0 ? int.MaxValue : at;
			}
			var here = (inboxReady?.People ?? []).ToDictionary(p => p.Name, StringComparer.CurrentCultureIgnoreCase);
			var listed = people.Where(p => p.PersonId is not null && here.ContainsKey(p.Name)).ToList();
			var ready = listed.Where(p => here[p.Name].Folder is not null).OrderBy(Place).ThenByDescending(p => here[p.Name].Ready).ToList();
			var homeless = listed.Where(p => here[p.Name].Folder is null).OrderBy(Place).ThenByDescending(p => here[p.Name].FilesHere).ToList();
			if (ready.Count > 0)
			{
				rows.Add(TeachFilterItem.Header(Strings.MediaMind_InboxReadyHeader.GetLocalizedResource(), Strings.MediaMind_InboxReadyDetail.GetLocalizedResource()));
				foreach (var p in ready)
					rows.Add(row(p).WithDetail(InboxDetail(here[p.Name])));
			}
			if (homeless.Count > 0)
			{
				rows.Add(TeachFilterItem.Header(Strings.MediaMind_InboxNoFolderHeader.GetLocalizedResource(), Strings.MediaMind_InboxNoFolderDetail.GetLocalizedResource()));
				foreach (var p in homeless)
					rows.Add(row(p).WithDetail(InboxDetail(here[p.Name])));
			}
		}

		private static string InboxDetail(InboxPerson p)
			=> p.Folder is { } folder
				? Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxPersonReady.GetLocalizedResource(), p.FilesHere, SystemIO.Path.GetFileName(folder.TrimEnd('\\')))
				: Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxPersonNoFolder.GetLocalizedResource(), p.FilesHere);

		public string? SelectedPersonName => SelectedFilter is { Kind: TeachFilterKind.Person } f ? f.Name : null;

		// Queued at once; the engine works out the plan when this move's turn comes.
		// Guests: with no person, only the confirmed files going out to folders outside this one.
		public Task MoveInboxAsync(string? person, int expected, string where, bool guests = false)
			=> RunAsync(person is null
				? (guests ? Strings.MediaMind_ActivityMovingGuests : Strings.MediaMind_ActivityMovingAll).GetLocalizedResource()
				: Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityMoving.GetLocalizedResource(), person), async api =>
			{
				var under = SelectedFolder?.Path;
				var job = await FollowJobAsync(api, await StartWhenFreeAsync(() => api.Teach.InboxMoveAsync(LibraryId, person, under, guests)), cancelable: true);
				if (job.State == "failed")
					throw new InvalidOperationException(string.IsNullOrEmpty(job.Error) ? job.State : job.Error);
				if (job.State == "cancelled")
				{
					var back = job.Result is { } c && c.TryGetValue("rolled_back", out var b) && int.TryParse(b?.ToString(), out var nb) ? nb : 0;
					ShowStatus(InfoBarSeverity.Informational, Strings.MediaMind_TeachMoveStoppedTitle.GetLocalizedResource(), back > 0
						? Utils.MediaMind.Counts.Format(Strings.MediaMind_JobStoppedPutBack.GetLocalizedResource(), back)
						: Strings.MediaMind_JobStoppedNothingMoved.GetLocalizedResource());
					return;
				}
				var moved = job.Result is { } r && r.TryGetValue("moved", out var m) && int.TryParse(m?.ToString(), out var n) ? n : expected;
				undoManifest = job.Result is { } u && u.TryGetValue("manifest_path", out var p) && p is JsonElement { ValueKind: JsonValueKind.String } s ? s.GetString() : null;
				var copies = CopiesIn(job);
				ShowStatus(copies == 0 ? InfoBarSeverity.Success : InfoBarSeverity.Warning,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxMovedTitle.GetLocalizedResource(), moved, where),
					copies == 0 ? Strings.MediaMind_InboxMovedMessage.GetLocalizedResource()
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_CopiesFound.GetLocalizedResource(), copies),
					undo: moved > 0);
				_ = App.PeopleManager.RefreshAsync();
			}, queue: guests ? GuestsMoveKey : MoveKey(person));

		// Keeps the exact copies a move left behind for the compare view; how many there are.
		private int CopiesIn(JobSnapshot job)
		{
			if (job.Result is not { } r || !r.TryGetValue("already_there_files", out var v) || v is not JsonElement list
				|| list.Deserialize(MediaMindJsonContext.Default.ListCopyPair) is not { Count: > 0 } found)
				return 0;
			Utils.MediaMind.FoundCopies.Add(LibraryId, found);
			OnUi(() =>
			{
				OnInboxChanged();
				CopiesFound?.Invoke(this, EventArgs.Empty);
			});
			return found.Count;
		}

		// Another job here (a scan, a plan being made): wait for it instead of giving up the move.
		private async Task<JobSnapshot> StartWhenFreeAsync(Func<Task<JobSnapshot>> start)
		{
			for (var tries = 0; ; tries++)
			{
				try
				{
					return await start();
				}
				catch (MediaMindApiException ex) when (ex.StatusCode is System.Net.HttpStatusCode.Conflict && !ex.IsLibraryOffline && tries < 720)
				{
					if (tries == 0)
						ShowStatus(InfoBarSeverity.Informational, Strings.MediaMind_TeachQueuedTitle.GetLocalizedResource(), ex.Message);
					await Task.Delay(5000);
				}
			}
		}

		// The compare view closed: counts and lists follow what was decided.
		public void CopiesDecided()
		{
			OnInboxChanged();
			_ = RefreshAsync();
		}

		// The message's Undo: puts that move back, files and names (by its manifest, so a file
		// auto-filed meanwhile is not what gets undone).
		private bool statusUndo;
		private string? undoManifest;
		public Visibility StatusUndoVisibility => statusUndo ? Visibility.Visible : Visibility.Collapsed;

		public Task UndoMoveAsync()
			=> RunAsync(Strings.MediaMind_ActivityUndoingMove.GetLocalizedResource(), async api =>
			{
				var report = await api.GlobalPeople.UndoMoveAsync(undoManifest);
				undoManifest = null;
				ShowStatus(report.Ok ? InfoBarSeverity.Success : InfoBarSeverity.Warning,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxUndoneTitle.GetLocalizedResource(), report.Handled),
					report.Ok ? string.Empty : Strings.MediaMind_InboxUndonePartly.GetLocalizedResource());
				_ = App.PeopleManager.RefreshAsync();
			}, queue: "undo");
	}
}
