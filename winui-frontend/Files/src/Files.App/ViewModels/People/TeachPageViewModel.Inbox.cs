// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.Extensions.Logging;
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

		// Files not moved because their folder has an exact copy: they are answered on Duplicates.
		public string CopiesText => Utils.MediaMind.Counts.Format(Strings.MediaMind_CopiesInDuplicates.GetLocalizedResource(), inboxReady?.CopiesTotal ?? 0);

		public Visibility CopiesVisibility => inboxReady is { CopiesTotal: > 0 } ? Visibility.Visible : Visibility.Collapsed;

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

		private sealed record InboxLoad(FolderRoleInfo Role, InboxReady Ready, string? Under, bool Watched, bool AutoFile);

		// Part of every load, shown with the faces it belongs to (ApplyInbox). Null when it couldn't
		// be read this time: what is on screen stays.
		private async Task<InboxLoad?> LoadInboxAsync(MediaMindApiClient api, Library? library)
		{
			try
			{
				var under = SelectedFolder?.Path;
				var isWatched = library?.Watched ?? false;
				var kind = await api.Teach.RoleAsync(LibraryId);
				var ready = await api.Teach.InboxReadyAsync(LibraryId, under);
				var files = kind is { Role: "inbox", Guessed: false } && isWatched && (await api.Teach.AutoFileAsync(LibraryId)).Enabled;
				return new(kind, ready, under, isWatched, files);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not read what is ready to move; keeping what is on screen");
				return null;
			}
		}

		// `answered`: the user answered something while this was read, so its counts may be behind.
		private void ApplyInbox(InboxLoad? load, bool answered)
		{
			if (load is null)
				return;
			role = load.Role;
			watched = load.Watched;
			autoFile = load.AutoFile;
			if (inboxReady is null || !answered && string.Equals(load.Under, SelectedFolder?.Path, StringComparison.OrdinalIgnoreCase))
				inboxReady = load.Ready;
		}

		// Counted again without reading the whole page: a subfolder was picked, or an answer was
		// saved, so the file it freed is on Ready and in the button's number at once.
		private async Task LoadReadyAsync()
		{
			var version = writeVersion;
			if (await ApiAsync() is not { } api)
				return;
			var under = SelectedFolder?.Path;
			InboxReady? ready;
			try
			{
				ready = await api.Teach.InboxReadyAsync(LibraryId, under);
			}
			// Engine busy or gone: the next load of the page catches up.
			catch (Exception)
			{
				return;
			}
			OnUi(() =>
			{
				// Another subfolder was picked meanwhile: its own count is on the way.
				// Answered again meanwhile: that answer counts again too.
				if (version != writeVersion || !string.Equals(under, SelectedFolder?.Path, StringComparison.OrdinalIgnoreCase))
					return;
				inboxReady = ready;
				OnInboxChanged();
				BuildFilters(lastPeople);
				ApplyFilter(keepOrder: true);
			});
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

		// Group pictures that move with "Move everyone": a saved choice says which folder.
		private IReadOnlyList<string> GroupsReady => inboxReady?.GroupsReady ?? [];

		// The left list in an inbox: who can move now, who has a folder but nothing ready, then who
		// needs a folder first. The rows under Ready to move add up to the button's number. People only
		// named elsewhere, with nothing here, are left out: there is nothing of theirs to sort.
		// Each list runs from the most files ready to move down, so the biggest moves come first.
		private void AddInboxPeople(List<TeachFilterItem> rows, IReadOnlyList<TeachPerson> people, Func<TeachPerson, TeachFilterItem> row)
		{
			var by = StringComparer.CurrentCultureIgnoreCase;
			var here = (inboxReady?.People ?? []).ToDictionary(p => p.Name, StringComparer.CurrentCultureIgnoreCase);
			var listed = people.Where(p => p.PersonId is not null && here.ContainsKey(p.Name)).ToList();
			var ready = listed.Where(p => here[p.Name] is { Folder: not null, Ready: > 0 }).OrderByDescending(p => here[p.Name].Ready).ThenByDescending(p => here[p.Name].FilesHere).ThenBy(p => p.Name, by).ToList();
			var held = listed.Where(p => here[p.Name] is { Folder: not null, Ready: 0 }).OrderByDescending(p => here[p.Name].FilesHere).ThenBy(p => p.Name, by).ToList();
			var homeless = listed.Where(p => here[p.Name].Folder is null).OrderByDescending(p => here[p.Name].FilesHere).ThenBy(p => p.Name, by).ToList();
			if (ready.Count > 0 || GroupsReady.Count > 0)
			{
				rows.Add(TeachFilterItem.Header(Strings.MediaMind_InboxReadyHeader.GetLocalizedResource(), Strings.MediaMind_InboxReadyDetail.GetLocalizedResource()));
				foreach (var p in ready)
					rows.Add(row(p).WithDetail(InboxDetail(here[p.Name])));
				if (GroupsReady.Count > 0)
					rows.Add(TeachFilterItem.ForGroupsReady(GroupsReady.Count));
			}
			if (held.Count > 0)
			{
				rows.Add(TeachFilterItem.Header(Strings.MediaMind_InboxHeldHeader.GetLocalizedResource(), Strings.MediaMind_InboxHeldDetail.GetLocalizedResource()));
				foreach (var p in held)
					rows.Add(row(p).WithDetail(InboxDetail(here[p.Name])));
			}
			if (homeless.Count > 0)
			{
				rows.Add(TeachFilterItem.Header(Strings.MediaMind_InboxNoFolderHeader.GetLocalizedResource(), Strings.MediaMind_InboxNoFolderDetail.GetLocalizedResource()));
				foreach (var p in homeless)
					rows.Add(row(p).WithDetail(InboxDetail(here[p.Name])));
			}
		}

		// Where each of their files here stands. Every file is in one part, so the parts add up, and
		// each number is the one on the tab or list it names.
		private static string InboxDetail(InboxPerson p)
		{
			var parts = new (int Count, string Text)[]
			{
				(p.Files?.Count ?? p.Ready, p.Folder is null ? Strings.MediaMind_TeachFileCount : Strings.MediaMind_TeachLooseReady),
				(p.Check.Count, Strings.MediaMind_InboxPartCheck),
				(p.Other.Count, Strings.MediaMind_InboxPartOther),
				(p.Copies?.Count ?? 0, Strings.MediaMind_InboxPartCopies),
				(p.Groups?.All.Count() ?? 0, Strings.MediaMind_InboxPartGroups),
			};
			return string.Join(", ", parts.Where(x => x.Count > 0).Select(x => Utils.MediaMind.Counts.Format(x.Text.GetLocalizedResource(), x.Count)));
		}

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
				var copies = job.Result is { } d && d.TryGetValue("to_duplicates", out var c2) && int.TryParse(c2?.ToString(), out var nd) ? nd : 0;
				ShowStatus(copies == 0 ? InfoBarSeverity.Success : InfoBarSeverity.Informational,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxMovedTitle.GetLocalizedResource(), moved, where),
					copies == 0 ? Strings.MediaMind_InboxMovedMessage.GetLocalizedResource()
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_CopiesFound.GetLocalizedResource(), copies),
					undo: moved > 0, copies: copies > 0);
				_ = App.PeopleManager.RefreshAsync();
			}, queue: guests ? GuestsMoveKey : MoveKey(person));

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
