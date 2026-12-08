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
	// guests here; the list leads with who is ready to move, and Move takes only this folder's
	// files. Backend: api/routes/folder_inbox.py.
	public sealed partial class TeachPageViewModel
	{
		private FolderRoleInfo? role;
		private InboxReady? inboxReady;
		private bool watched;
		private bool autoFile;

		public bool IsInbox => role is { Role: "inbox", Guessed: false };

		public Visibility InboxVisibility => IsInbox ? Visibility.Visible : Visibility.Collapsed;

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

		public string MoveAllText => Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxMoveAll.GetLocalizedResource(), ReadyTotal);

		public bool CanMoveAll => ReadyTotal > 0 && !LibraryQueue.IsPending(LibraryId, MoveKey(null));

		private InboxPerson? SelectedInboxPerson
			=> IsInbox && SelectedFilter is { Kind: TeachFilterKind.Person } f
				? inboxReady?.People.FirstOrDefault(p => string.Equals(p.Name, f.Name, StringComparison.CurrentCultureIgnoreCase))
				: null;

		// The person bar's button: in an inbox it says what it moves and where.
		public string MoveFilesText => IsInbox
			? SelectedInboxPerson is { Ready: > 0, Folder: { } folder } p
				? Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxMovePerson.GetLocalizedResource(), p.Ready, SystemIO.Path.GetFileName(folder.TrimEnd('\\')))
				: Strings.MediaMind_InboxNothingToMove.GetLocalizedResource()
			: Strings.MediaMind_TeachMoveFiles.GetLocalizedResource();

		public Visibility MembershipSwitchVisibility => IsInbox ? Visibility.Collapsed : Visibility.Visible;

		private void OnInboxChanged()
		{
			OnPropertyChanged(nameof(IsInbox));
			OnPropertyChanged(nameof(InboxVisibility));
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
			OnPropertyChanged(nameof(MoveFilesText));
			OnPropertyChanged(nameof(MembershipSwitchVisibility));
			OnPropertyChanged(nameof(CanMoveFiles));
		}

		// Part of every load; a folder the engine can't answer for stays a people folder.
		private async Task<bool> LoadInboxAsync(MediaMindApiClient api, Library? library)
		{
			try
			{
				watched = library?.Watched ?? false;
				role = await api.Teach.RoleAsync(LibraryId);
				inboxReady = IsInbox ? await api.Teach.InboxReadyAsync(LibraryId) : null;
				autoFile = IsInbox && watched && (await api.Teach.AutoFileAsync(LibraryId)).Enabled;
			}
			catch (Exception)
			{
				role = null;
				inboxReady = null;
			}
			return true;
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

		// What Move would do (one person, or everyone with null); null when it can't or was cancelled.
		public async Task<InboxMovePlan?> GetInboxPlanAsync(string? person)
		{
			if (planning || await ApiAsync() is not { } api)
				return null;
			planning = true;
			Working(1);
			BeginActivity(person is null
				? Strings.MediaMind_ActivityPlanningAll.GetLocalizedResource()
				: Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityPlanning.GetLocalizedResource(), person));
			try
			{
				var job = await FollowJobAsync(api, await api.Teach.StartInboxMovePlanAsync(LibraryId, person), cancelable: true);
				if (job.State == "cancelled")
					return null;
				if (job.State != "succeeded" || ResultAs(job, MediaMindJsonContext.Default.InboxMovePlan) is not { } plan)
					throw new InvalidOperationException(string.IsNullOrEmpty(job.Error) ? job.State : job.Error);
				return plan;
			}
			catch (Exception ex)
			{
				ShowStatus(InfoBarSeverity.Error, Strings.MediaMind_TeachActionFailed.GetLocalizedResource(), ex.Message);
				return null;
			}
			finally
			{
				planning = false;
				Working(-1);
				EndActivity();
			}
		}

		public string? SelectedPersonName => SelectedFilter is { Kind: TeachFilterKind.Person } f ? f.Name : null;

		public Task MoveInboxAsync(InboxMovePlan plan)
			=> RunAsync(plan.Person is null
				? Strings.MediaMind_ActivityMovingAll.GetLocalizedResource()
				: Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityMoving.GetLocalizedResource(), plan.Person), async api =>
			{
				var job = await FollowJobAsync(api, await api.Teach.InboxMoveAsync(LibraryId, plan.Person, plan.PlanHash), cancelable: true);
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
				var moved = job.Result is { } r && r.TryGetValue("moved", out var m) && int.TryParse(m?.ToString(), out var n) ? n : plan.Moves;
				undoManifest = job.Result is { } u && u.TryGetValue("manifest_path", out var p) && p is JsonElement { ValueKind: JsonValueKind.String } s ? s.GetString() : null;
				var where = plan.Destinations.Count == 1
					? SystemIO.Path.GetFileName(plan.Destinations[0].Folder.TrimEnd('\\'))
					: Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxFolders.GetLocalizedResource(), plan.Destinations.Count);
				ShowStatus(moved == plan.Moves ? InfoBarSeverity.Success : InfoBarSeverity.Warning,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxMovedTitle.GetLocalizedResource(), moved, where),
					Strings.MediaMind_InboxMovedMessage.GetLocalizedResource(), undo: moved > 0);
				_ = App.PeopleManager.RefreshAsync();
			}, queue: MoveKey(plan.Person));

		public Task RemoveCopiesAsync(InboxMovePlan plan)
			=> RunAsync(Strings.MediaMind_ActivityRemovingCopies.GetLocalizedResource(), async api =>
			{
				var result = await api.Teach.InboxRemoveCopiesAsync(LibraryId, plan.Person, plan.AlreadyThereFiles.Select(f => f.Path).ToList());
				ShowStatus(result.Kept == 0 ? InfoBarSeverity.Success : InfoBarSeverity.Warning,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxCopiesRemovedTitle.GetLocalizedResource(), result.Removed),
					result.Kept == 0 ? Strings.MediaMind_InboxCopiesRemovedMessage.GetLocalizedResource()
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_InboxCopiesKept.GetLocalizedResource(), result.Kept));
			}, queue: "copies:" + plan.Person);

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
