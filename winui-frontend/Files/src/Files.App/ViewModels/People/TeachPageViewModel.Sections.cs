// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.ViewModels.People
{
	// A person's page lists files, one tile each. When the sort holds some of them back, the files
	// fall in three groups: in an inbox, only this person first (Ready), so the ones to move can be
	// skimmed; in a people folder, all of their files first (Their files). Then another face the
	// sort doubts (Check) and another face nobody has looked at (Other faces). In a people folder,
	// a guest's files (their own folder is elsewhere) wait in To confirm until the user says they
	// really are that person; only then may they move out (Ready to move, then Move).
	// Backend: api/routes/folder_inbox.py.
	public sealed partial class TeachPageViewModel
	{
		private int section;
		private int readyCount;
		private int checkCount;
		private int otherCount;
		private int confirmCount;

		public int Section
		{
			get => section;
			set
			{
				if (SetProperty(ref section, value))
				{
					OnPropertyChanged(nameof(CanMoveFiles));
					ApplyFilter();
				}
			}
		}

		private bool SectionsActive => SelectedInboxPerson is { } p && p.Check.Count + p.Other.Count + (p.Confirm?.Count ?? 0) > 0;

		public Visibility SectionsVisibility => SectionsActive && FacesAreaVisibility == Visibility.Visible ? Visibility.Visible : Visibility.Collapsed;

		// The tabs belong to a person's page only: leaving it for Is this that person?, Group
		// pictures or the viewer hides them at once, not at the next reload of the list.
		private void OnSectionsShown()
		{
			OnPropertyChanged(nameof(SectionsVisibility));
			OnPropertyChanged(nameof(ConfirmRowVisibility));
		}

		public string ReadyLabel => Utils.MediaMind.Counts.Format(
			(IsInbox && SelectedInboxPerson is not { Folder: null } ? Strings.MediaMind_TeachSectionReady : Strings.MediaMind_TeachSectionTheirs).GetLocalizedResource(), readyCount);

		public string CheckLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachSectionCheck.GetLocalizedResource(), checkCount);

		public string OtherLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachSectionOther.GetLocalizedResource(), otherCount);

		public string ConfirmLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachSectionConfirm.GetLocalizedResource(), confirmCount);

		// The To confirm tab shows while files wait there, and stays while the user is on it.
		public Visibility ConfirmSectionVisibility => confirmCount > 0 || section == 3 ? Visibility.Visible : Visibility.Collapsed;

		// Under the tabs on To confirm: what the button does, and the button.
		public Visibility ConfirmRowVisibility => SectionsVisibility == Visibility.Visible && section == 3 && confirmCount > 0
			? Visibility.Visible : Visibility.Collapsed;

		public string ConfirmRowText => SelectedInboxPerson is { Folder: { } folder } p
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachConfirmHelp.GetLocalizedResource(), p.Name, SystemIO.Path.GetFileName(folder.TrimEnd('\\')))
			: string.Empty;

		public string ConfirmButtonText => SelectedCount > 0 && section == 3
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachConfirmPicked.GetLocalizedResource(), SelectedCount)
			: Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachConfirmAll.GetLocalizedResource(), confirmCount);

		public bool CanConfirm => confirmCount > 0 && !LibraryQueue.IsPending(LibraryId, "confirm");

		private void OnConfirmChanged()
		{
			OnPropertyChanged(nameof(ConfirmLabel));
			OnPropertyChanged(nameof(ConfirmSectionVisibility));
			OnPropertyChanged(nameof(ConfirmRowVisibility));
			OnPropertyChanged(nameof(ConfirmRowText));
			OnPropertyChanged(nameof(ConfirmButtonText));
			OnPropertyChanged(nameof(CanConfirm));
		}

		// The user looked at these files and says they are this person: they may now move to that
		// person's own folder. The picked tiles, or every tile on To confirm when none is picked.
		// Nothing moves here; Move on the person bar does that, as for anyone else.
		public Task ConfirmMovesAsync()
		{
			if (SelectedInboxPerson is not { } person || section != 3)
				return Task.CompletedTask;
			var tiles = selected.Count > 0 ? selected : VisibleFaces.ToList();
			var paths = tiles.Select(t => Posix(t.Face.Path)).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
			if (paths.Count == 0)
				return Task.CompletedTask;
			return RunAsync(Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityConfirming.GetLocalizedResource(), person.Name), async api =>
			{
				var done = await api.Teach.ConfirmMovesAsync(LibraryId, person.Name, paths);
				var left = Math.Max(0, (person.Confirm?.Count ?? 0) - done.Confirmed);
				ShowStatus(InfoBarSeverity.Success,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachConfirmedTitle.GetLocalizedResource(), done.Confirmed),
					Strings.MediaMind_TeachConfirmedMessage.GetLocalizedResource());
				OnUi(() =>
				{
					// Nothing left to look at: back to their files, where the move now counts them.
					if (left == 0)
						Section = 0;
				});
				await LoadReadyAsync();
			}, queue: "confirm");
		}

		private void ResetSection()
		{
			section = 0;
			OnPropertyChanged(nameof(Section));
			guestPart = 0;
			OnPropertyChanged(nameof(GuestPart));
			OnConfirmChanged();
		}

		// A guest's files in two groups: files where someone who belongs to this folder is named
		// too (a wrong name on the guest there loses no picture, the file is already someone's
		// here), and files where the guest is the only one named here (the ones to check closely).
		private int guestPart;
		private int guestWithCount;
		private int guestOnlyCount;
		private bool guestSplitShown;

		public int GuestPart
		{
			get => guestPart;
			set
			{
				if (SetProperty(ref guestPart, value))
					ApplyFilter();
			}
		}

		public Visibility GuestSplitVisibility => guestSplitShown && FacesAreaVisibility == Visibility.Visible ? Visibility.Visible : Visibility.Collapsed;

		public string GuestWithLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachGuestWithMembers.GetLocalizedResource(), guestWithCount);

		public string GuestOnlyLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachGuestOnly.GetLocalizedResource(), guestOnlyCount);

		private bool GuestSplitApplies(TeachFilterItem filter)
			=> !IsInbox && filter is { Kind: TeachFilterKind.Person, IsGuest: true, PersonId: not null } && (!SectionsActive || section == 0);

		// Called on every new list: the tabs show on a guest's own files only.
		private void UpdateGuestSplit(TeachFilterItem filter)
		{
			var shown = GuestSplitApplies(filter);
			if (shown == guestSplitShown)
				return;
			guestSplitShown = shown;
			OnPropertyChanged(nameof(GuestSplitVisibility));
		}

		// Files (by id) in which a person who belongs to this folder is named.
		private HashSet<long> FilesWithMembers()
		{
			var members = lastPeople.Where(p => !p.Guest && p.PersonId is not null).Select(p => p.PersonId!.Value).ToHashSet();
			return allFaces.Where(f => f.Face.PersonId is long id && members.Contains(id)).Select(f => f.Face.FileId).ToHashSet();
		}

		// The guest's files for the tab picked; the tabs show only on a guest's page.
		private List<TeachFaceTileViewModel> SplitGuestFiles(TeachFilterItem filter, List<TeachFaceTileViewModel> files)
		{
			if (!GuestSplitApplies(filter))
				return files;
			var withMembers = FilesWithMembers();
			var shared = files.Where(f => withMembers.Contains(f.Face.FileId)).ToList();
			var alone = files.Where(f => !withMembers.Contains(f.Face.FileId)).ToList();
			guestWithCount = shared.Count;
			guestOnlyCount = alone.Count;
			OnPropertyChanged(nameof(GuestWithLabel));
			OnPropertyChanged(nameof(GuestOnlyLabel));
			return guestPart == 1 ? alone : shared;
		}

		// A person's tile stands for the file, so an answer about them goes to every face of theirs in it.
		private List<long> FaceIdsOf(IEnumerable<TeachFaceTileViewModel> tiles)
		{
			var ids = new List<long>();
			foreach (var tile in tiles)
			{
				if (SelectedFilter?.Kind == TeachFilterKind.Person && tile.Face.PersonId is long person)
					ids.AddRange(allFaces.Concat(backgroundFaces).Where(f => f.Face.FileId == tile.Face.FileId && f.Face.PersonId == person).Select(f => f.Face.FaceId));
				else
					ids.Add(tile.Face.FaceId);
			}
			return ids.Distinct().ToList();
		}

		private static string Posix(string path) => path.Replace('\\', '/');

		// --- a member's group pictures: not on their page, said under the tabs ---

		// The engine's paths of this person's group pictures in the folder picked, "/" separated.
		private HashSet<string> GroupPathsOf(string? name)
		{
			var person = name is null ? null
				: inboxReady?.People.FirstOrDefault(p => string.Equals(p.Name, name, StringComparison.CurrentCultureIgnoreCase));
			return (person?.Groups?.All ?? []).Select(Posix).ToHashSet(StringComparer.OrdinalIgnoreCase);
		}

		private InboxPersonGroups? SelectedGroups
			=> SelectedFilter is { Kind: TeachFilterKind.Person, IsGuest: false } ? SelectedInboxPerson?.Groups : null;

		public Visibility GroupsLineVisibility => SelectedGroups is { } g && g.All.Any()
			&& FacesAreaVisibility == Visibility.Visible && (!SectionsActive || section == 0)
			? Visibility.Visible : Visibility.Collapsed;

		public string GroupsLineText
		{
			get
			{
				if (SelectedGroups is not { } g)
					return string.Empty;
				var parts = new List<string> { Strings.MediaMind_TeachGroupsNotHere.GetLocalizedResource() };
				void Add(int n, string text)
				{
					if (n > 0)
						parts.Add(Utils.MediaMind.Counts.Format(text.GetLocalizedResource(), n));
				}
				Add(g.Waiting.Count, Strings.MediaMind_TeachGroupsWaiting);
				Add(g.Answered.Count, Strings.MediaMind_TeachGroupsAnswered);
				Add(g.Rule.Count, Strings.MediaMind_TeachGroupsRule);
				Add(g.NoFolder.Count, Strings.MediaMind_TeachGroupsNoFolder);
				return string.Join(" ", parts);
			}
		}

		public Visibility AskGroupsAgainVisibility => SelectedGroups is { Answered.Count: > 0 } ? Visibility.Visible : Visibility.Collapsed;

		public string AskGroupsAgainText => Utils.MediaMind.Counts.Format(
			Strings.MediaMind_TeachGroupsAskAgain.GetLocalizedResource(), SelectedGroups?.Answered.Count ?? 0);

		public Visibility OpenGroupsVisibility => SelectedGroups is { Waiting.Count: > 0 } && Groups.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		private bool askingAgain;

		public bool CanAskGroupsAgain => !askingAgain;

		private void OnGroupsLineChanged()
		{
			OnPropertyChanged(nameof(GroupsLineVisibility));
			OnPropertyChanged(nameof(GroupsLineText));
			OnPropertyChanged(nameof(AskGroupsAgainVisibility));
			OnPropertyChanged(nameof(AskGroupsAgainText));
			OnPropertyChanged(nameof(OpenGroupsVisibility));
			OnPropertyChanged(nameof(CanAskGroupsAgain));
		}

		// Group pictures of this person answered earlier (left where they are, or put in a group
		// folder, often by a choice saved for every picture of the same people) come back to Group
		// pictures, to be asked about one by one. Nothing moves on disk.
		public async Task AskGroupsAgainAsync()
		{
			if (SelectedGroups is not { Answered.Count: > 0 } g || askingAgain)
				return;
			var paths = g.Answered.ToList();
			askingAgain = true;
			OnGroupsLineChanged();
			try
			{
				await RunAsync(Strings.MediaMind_ActivityAskingAgain.GetLocalizedResource(), async api =>
				{
					var done = await api.Teach.AskGroupsAgainAsync(LibraryId, paths);
					ShowStatus(InfoBarSeverity.Success,
						Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachGroupsAskedAgainTitle.GetLocalizedResource(), done.Pictures),
						done.Rules > 0 ? Strings.MediaMind_TeachGroupsAskedAgainRules.GetLocalizedResource() : string.Empty);
				});
			}
			finally
			{
				askingAgain = false;
				OnUi(OnGroupsLineChanged);
			}
		}

		// The Group pictures list, from a member's page.
		public void OpenGroupPictures()
		{
			if (Filters.FirstOrDefault(f => f.Kind == TeachFilterKind.Groups) is { } groups)
				SelectedFilter = groups;
		}

		// One tile for each of these files (the engine's paths): a named face in it, `name`'s when given.
		// A file whose only named face is a small one in the background still gets its tile.
		private List<TeachFaceTileViewModel> TilesOf(IEnumerable<string> paths, string? name = null)
		{
			var wanted = paths.Select(Posix).ToHashSet(StringComparer.OrdinalIgnoreCase);
			return allFaces.Concat(backgroundFaces)
				.Where(f => !string.IsNullOrEmpty(f.Face.PersonName) && wanted.Contains(Posix(f.Face.Path)) && InFolder(f.Face.Path)
					&& (name is null || string.Equals(f.Face.PersonName, name, StringComparison.CurrentCultureIgnoreCase)))
				.GroupBy(f => f.Face.FileId)
				.Select(g => g.OrderByDescending(f => f.IsExample).ThenByDescending(f => f.Face.Width).First())
				.ToList();
		}

		// One tile per file for the person; in an inbox, the group the Section tab asks for.
		private IEnumerable<TeachFaceTileViewModel> PersonFiles(TeachFilterItem filter, IEnumerable<TeachFaceTileViewModel> inFolder)
		{
			static IEnumerable<TeachFaceTileViewModel> OnePerFile(IEnumerable<TeachFaceTileViewModel> faces)
				=> faces.GroupBy(f => f.Face.FileId).Select(g => g.OrderByDescending(f => f.IsExample).ThenByDescending(f => f.Face.Width).First());

			foreach (var f in allFaces)
			{
				f.Removable = false;
				f.Hint = null;
				f.Suggestion = null;
			}
			// A name known only from other folders has no person here (PersonId null): none of the
			// faces nobody named is theirs, so they must not all show up under that name.
			// A member's group pictures (someone else is named in them too) are answered in Group
			// pictures, not here: the line under the tabs says how many and where they stand.
			HashSet<string> groupPaths = filter.IsGuest ? [] : GroupPathsOf(filter.Name);
			var mine = inFolder.Where(f => f.Face.PersonId is not null && f.Face.PersonId == filter.PersonId && !AlreadyHome(f.Face.Path)
				&& !groupPaths.Contains(Posix(f.Face.Path))).ToList();
			OnGroupsLineChanged();
			if (SelectedInboxPerson is not { } person)
				return SplitGuestFiles(filter, OnePerFile(mine).ToList());

			var byFace = allFaces.ToDictionary(f => f.Face.FaceId);
			List<TeachFaceTileViewModel> Held(IReadOnlyList<InboxHeldFile> held)
			{
				var list = new List<TeachFaceTileViewModel>();
				foreach (var h in held)
				{
					if (!byFace.TryGetValue(h.FaceId, out var tile) || !string.IsNullOrEmpty(tile.Face.PersonName) || !InFolder(tile.Face.Path))
						continue;
					tile.Removable = true;
					tile.Suggestion = string.IsNullOrEmpty(h.Suggestion) ? null : h.Suggestion;
					tile.Hint = h.Suggestion is null ? null
						: h.Suggestion.Length == 0 ? Strings.MediaMind_TeachNotSureWho.GetLocalizedResource()
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachMaybe.GetLocalizedResource(), h.Suggestion);
					list.Add(tile);
				}
				return list;
			}

			var check = Held(person.Check);
			var other = Held(person.Other);
			var waiting = (person.Confirm ?? []).Select(Posix).ToHashSet(StringComparer.OrdinalIgnoreCase);
			var confirm = OnePerFile(mine.Where(f => waiting.Contains(Posix(f.Face.Path)))).ToList();
			// An inbox's first tab is the engine's own list, never worked out again here: the row's
			// number, the buttons and what Move takes count the same files.
			// A people folder is their home already: its first tab shows all of their files there.
			var ready = IsInbox ? TilesOf(person.Files ?? [], filter.Name) : OnePerFile(mine).ToList();

			readyCount = ready.Count;
			checkCount = check.Count;
			otherCount = other.Count;
			confirmCount = confirm.Count;
			OnPropertyChanged(nameof(ReadyLabel));
			OnPropertyChanged(nameof(CheckLabel));
			OnPropertyChanged(nameof(OtherLabel));
			OnPropertyChanged(nameof(SectionsVisibility));
			OnConfirmChanged();
			return section switch { 1 => check, 2 => other, 3 => confirm, _ => SplitGuestFiles(filter, ready) };
		}
	}
}
