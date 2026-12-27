// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;

namespace Files.App.ViewModels.People
{
	// Group pictures: who they are pictured with, where those files lie, and moving any of them to one
	// folder after another. A file already in the folder chosen leaves the list, so what is shown is
	// always what is left to do.
	public sealed partial class PersonPageViewModel
	{
		private const string Rest = "rest", There = "there";

		private bool placesRead;

		public ObservableCollection<PersonGroupViewModel> Groups { get; } = [];

		public string GroupsLabel => placesRead
			? Counts.Format("MediaMind_PP_TabGroupsN".GetLocalizedResource(), files.Count(f => f.InGroup))
			: "MediaMind_PP_TabGroups".GetLocalizedResource();

		public Visibility GroupsLoadingVisibility => placesRead ? Visibility.Collapsed : Visibility.Visible;

		public Visibility NoGroupsVisibility => placesRead && Groups.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility GroupsVisibility => Groups.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		private async Task LoadPlacesAsync(MediaMindApiClient api, int mine)
		{
			PersonPlacesResult fresh;
			try
			{
				fresh = await api.PeopleView.PersonPlacesAsync(Person);
			}
			catch (Exception ex)
			{
				if (mine == load && !placesRead)
					SayFailed(ex);
				return;
			}
			if (mine != load || !fresh.Ready)
				return;
			placesShown = placesAsked;
			TakePlaces(fresh);
		}

		private int placesAsked, placesShown;

		// The same for the files on screen, right after an answer: it never waits for the longer read.
		private async Task LoadPlacesNowAsync()
		{
			if (!placesRead)
				return;
			var mine = ++placesAsked;
			try
			{
				var fresh = await (await ApiAsync()).PeopleView.PersonPlacesAsync(Person, true);
				if (mine <= placesShown || isLeft || !fresh.Ready)
					return;
				placesShown = mine;
				TakePlaces(fresh);
			}
			// The longer read is on its way, and says so if it fails too.
			catch (Exception ex)
			{
				App.Logger?.LogWarning(ex, "MediaMind: could not read a person's counts");
			}
		}

		private void TakePlaces(PersonPlacesResult fresh)
		{
			var why = fresh.Why ?? [];
			foreach (var file in files)
				file.Why = why.GetValueOrDefault(file.Id.ToString(System.Globalization.CultureInfo.InvariantCulture), string.Empty);
			// With a filter on, a file can have come into it or left it.
			if (FileFilter == All)
			{
				foreach (var group in FileGroups)
					group.Describe();
				BuildFileChips();
				FilesChanged();
			}
			else
				BuildFiles(true);

			TakeGroups(fresh.Groups ?? []);
		}

		private void TakeGroups(IReadOnlyList<PersonPlaceGroup> groups)
		{
			foreach (var file in files)
				file.InGroup = false;
			var sets = groups
				.Select(g => new PersonGroupViewModel(g,
					string.Join(", ", g.Names.Where(n => !string.Equals(n, Name, StringComparison.CurrentCultureIgnoreCase))),
					g.Files.Where(fileById.ContainsKey).Select(id => fileById[id]).OrderByDescending(f => f.Modified).ToList()))
				.Where(g => g.Files.Count > 0)
				.OrderByDescending(g => g.Files.Count).ThenBy(g => g.Names, StringComparer.CurrentCultureIgnoreCase)
				.ToList();
			foreach (var file in sets.SelectMany(g => g.Files))
				file.InGroup = true;
			if (sets.Count > 1)
				sets.Insert(0, new(null, "MediaMind_PP_GroupsAll".GetLocalizedResource(), files.Where(f => f.InGroup).ToList()));

			placesRead = true;
			var was = pickedGroup?.Key;
			Groups.SyncTo(sets, g => g.Key, (old, now) => old.SameAs(now));
			var again = was is null ? null : Groups.FirstOrDefault(g => g.Key == was);
			pickedGroup = again ?? Groups.FirstOrDefault();
			OnPropertyChanged(nameof(PickedGroup));
			BuildGroupFiles(again is not null);
			OnPropertyChanged(nameof(GroupsLabel));
			OnPropertyChanged(nameof(GroupsLoadingVisibility));
			OnPropertyChanged(nameof(NoGroupsVisibility));
			OnPropertyChanged(nameof(GroupsVisibility));
		}

		// ---- the set on screen --------------------------------------------------------------

		private PersonGroupViewModel? pickedGroup;
		public PersonGroupViewModel? PickedGroup
		{
			get => pickedGroup;
			set
			{
				if (value is null || !SetProperty(ref pickedGroup, value))
					return;
				groupFilter = Rest;
				BuildGroupFiles(false);
			}
		}

		public string GroupTitle => pickedGroup is null ? string.Empty
			: pickedGroup.Group is null ? pickedGroup.Names
			: Counts.Format("MediaMind_PP_GroupTitle".GetLocalizedResource(), Name, pickedGroup.Names);

		// A new list is a new view for the grid; a refresh changes the one on screen in place.
		private ObservableCollection<PersonFolderGroup> groupFolders = [];
		public ObservableCollection<PersonFolderGroup> GroupFolders
		{
			get => groupFolders;
			private set => SetProperty(ref groupFolders, value);
		}

		public ObservableCollection<FilterChipViewModel> GroupChips { get; } = [];

		// rest (not in the chosen folder yet) | there | all. Without a folder everything shows.
		private string groupFilter = Rest;
		public string GroupFilter
		{
			get => GroupDest is null ? All : groupFilter;
			set
			{
				groupFilter = value;
				BuildGroupFiles(false);
			}
		}

		public string NoGroupFilesText { get; private set; } = string.Empty;

		public Visibility NoGroupFilesVisibility => pickedGroup is not null && GroupFolders.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		private void BuildGroupFiles(bool inPlace)
		{
			if (!placesRead)
				return;
			// Between a refresh of the files and of the sets, a set can still hold one that is gone.
			var all = pickedGroup?.Files.Where(f => dirOf.ContainsKey(f.Id)).ToList() ?? [];
			var inside = GroupDest is string dest ? DirsIn(dest) : [];
			var there = all.Count(f => inside.Contains(dirOf[f.Id]));
			var filter = GroupFilter;
			var fresh = Foldered(all.Where(f => IsTyped(f) && (filter == All || inside.Contains(dirOf[f.Id]) == (filter == There))));
			if (inPlace)
				ShowInPlace(GroupFolders, fresh);
			else
				GroupFolders = new ObservableCollection<PersonFolderGroup>(fresh);
			foreach (var group in GroupFolders)
				group.Describe();

			var chips = new List<FilterChipViewModel>();
			if (GroupDest is string folder)
			{
				chips.Add(new(Rest, "MediaMind_PP_GroupRest".GetLocalizedResource(), all.Count - there, filter == Rest));
				chips.Add(new(There, Counts.Format("MediaMind_PP_GroupThere".GetLocalizedResource(), PersonGroupViewModel.FolderName(folder)), there, filter == There));
			}
			chips.Add(new(All, "MediaMind_PP_FilterAll".GetLocalizedResource(), all.Count, filter == All));
			GroupChips.SyncTo(chips, c => c.Key, (a, b) => a.Text == b.Text && a.IsOn == b.IsOn);

			NoGroupFilesText = filter == Rest && there == all.Count && GroupDest is string done
				? Counts.Format("MediaMind_PP_GroupAllThere".GetLocalizedResource(), PersonGroupViewModel.FolderName(done))
				: "MediaMind_PP_NoFiles".GetLocalizedResource();
			foreach (var name in new[] { nameof(GroupTitle), nameof(NoGroupFilesText), nameof(NoGroupFilesVisibility), nameof(GroupDestText),
				nameof(GroupDestTip), nameof(GroupEvery), nameof(GroupEveryVisibility) })
				OnPropertyChanged(name);
		}

		// Folders are named by drive letter or by share: both are read as one.
		private HashSet<int> DirsIn(string folder)
		{
			var root = MediaMindPaths.OnMappedDrive(folder).TrimEnd('\\') + "\\";
			return Enumerable.Range(0, dirs.Count)
				.Where(d => (MediaMindPaths.OnMappedDrive(dirs[d].Path).TrimEnd('\\') + "\\").StartsWith(root, StringComparison.OrdinalIgnoreCase))
				.ToHashSet();
		}

		// ---- where they go --------------------------------------------------------------------

		// Chosen on this page, by set of people; otherwise where they usually go.
		private readonly Dictionary<string, string> chosenFolders = [];

		public string? GroupDest => pickedGroup is null ? null : chosenFolders.GetValueOrDefault(pickedGroup.Key) ?? pickedGroup.Usual;

		public string GroupDestText => GroupDest is string folder ? PersonGroupViewModel.FolderName(folder)
			: (pickedGroup?.Stays == true ? "MediaMind_PP_RuleStay" : "MediaMind_PP_WhereNone").GetLocalizedResource();

		public string GroupDestTip => GroupDest is string folder ? MediaMindPaths.OnMappedDrive(folder) : GroupDestText;

		// New files of exactly these people go there too, without being asked about.
		public bool GroupEvery => GroupDest is string folder && pickedGroup?.Group?.Rule is string rule
			&& string.Equals(MediaMindPaths.OnMappedDrive(rule), MediaMindPaths.OnMappedDrive(folder), StringComparison.OrdinalIgnoreCase);

		public Visibility GroupEveryVisibility => pickedGroup?.Group is not null && GroupDest is not null ? Visibility.Visible : Visibility.Collapsed;

		// The folders to offer: those the groups keep pictures of several people in, nearest first, then each person's own.
		public IReadOnlyList<(string Text, string Path)> GroupDestinations()
		{
			var found = new List<(string Text, string Path)>();
			void Add(string text, string path)
			{
				if (found.All(f => !string.Equals(f.Path, path, StringComparison.OrdinalIgnoreCase)))
					found.Add((text, path));
			}

			var one = pickedGroup?.Group;
			foreach (var shared in one is not null ? one.Shared ?? [] : Groups.SelectMany(g => g.Group?.Shared ?? []))
				Add(Counts.Format("MediaMind_PP_SharedIn".GetLocalizedResource(), PersonGroupViewModel.FolderName(shared.Path), shared.Group), shared.Path);
			if (Home is string home)
				Add(Counts.Format("MediaMind_PP_FolderOf".GetLocalizedResource(), Name), home);
			foreach (var folder in one?.Folders ?? [])
				if (!string.Equals(folder.Name, Name, StringComparison.CurrentCultureIgnoreCase))
					Add(Counts.Format("MediaMind_PP_FolderOf".GetLocalizedResource(), folder.Name), folder.Path);
			if (one?.Suggested is string suggested)
				Add(Counts.Format("MediaMind_PP_RuleTogether".GetLocalizedResource(), PersonGroupViewModel.FolderName(suggested)), suggested);
			if (GroupDest is string now)
				Add(PersonGroupViewModel.FolderName(now), now);
			return found;
		}

		// Moves nothing. Remembered for the next visit, unless a rule already says where they go every
		// time: that is only changed by the box beside it.
		public async Task ChooseGroupDestAsync(string folder)
		{
			if (pickedGroup is not PersonGroupViewModel group)
				return;
			chosenFolders[group.Key] = folder;
			groupFilter = Rest;
			BuildGroupFiles(false);
			if (group.Group is { } set && (set.Rule is null || group.Stays) && await RunAsync(api => api.PeopleView.SetGroupRuleAsync(set.Names, folder, true)))
				await LoadAsync();
		}

		public Task SetGroupEveryAsync(bool every)
			=> GroupDest is string folder ? SetRuleAsync(folder, every) : Task.CompletedTask;

		public Task LeaveGroupAsync()
		{
			if (pickedGroup is not null)
				chosenFolders.Remove(pickedGroup.Key);
			return SetRuleAsync("stay", true);
		}

		// For exactly these people, in every folder. It moves nothing by itself.
		private async Task SetRuleAsync(string where, bool every)
		{
			if (pickedGroup?.Group is not PersonPlaceGroup group)
				return;
			if (!await RunAsync(api => api.PeopleView.SetGroupRuleAsync(group.Names, where, !every)))
			{
				OnPropertyChanged(nameof(GroupEvery));
				return;
			}
			Say(where == "stay" ? "MediaMind_PP_RuleSavedStay".GetLocalizedResource()
				: every ? Counts.Format("MediaMind_PP_RuleSaved".GetLocalizedResource(), PersonGroupViewModel.FolderName(where))
				: "MediaMind_PP_RuleSavedAsk".GetLocalizedResource());
			await LoadAsync();
		}

		// A folder for pictures of several people of this group: offered to all of them from now on, and chosen.
		public async Task AddSharedAsync(string scope, string folder)
		{
			if (await RunAsync(api => api.PeopleView.SetGroupSharedAsync(scope, folder, null)))
				await ChooseGroupDestAsync(folder);
		}
	}
}
