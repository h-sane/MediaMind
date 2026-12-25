// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;

namespace Files.App.ViewModels.People
{
	// Who they are pictured with, and where pictures of exactly those people go.
	public sealed partial class PersonPageViewModel
	{
		private bool placesRead;

		public ObservableCollection<PersonGroupViewModel> Groups { get; } = [];

		public string GroupsLabel => placesRead
			? Counts.Format("MediaMind_PP_TabGroupsN".GetLocalizedResource(), Groups.Count)
			: "MediaMind_PP_TabGroups".GetLocalizedResource();

		public Visibility GroupsLoadingVisibility => placesRead ? Visibility.Collapsed : Visibility.Visible;

		public Visibility NoGroupsVisibility => placesRead && Groups.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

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

			placesRead = true;
			Groups.SyncTo((fresh.Groups ?? [])
				.Select(g => new PersonGroupViewModel(g,
					g.Names.Where(n => !string.Equals(n, Name, StringComparison.CurrentCultureIgnoreCase)).ToList(),
					g.Files.Where(fileById.ContainsKey).Select(id => fileById[id]).OrderByDescending(f => f.Modified).ToList()))
				.Where(g => g.Files.Count > 0)
				.ToList(), g => g.Group.Key, (old, now) => old.SameAs(now));
			OnPropertyChanged(nameof(GroupsLabel));
			OnPropertyChanged(nameof(GroupsLoadingVisibility));
			OnPropertyChanged(nameof(NoGroupsVisibility));
		}

		// Where (a folder, "stay" or null) and how often, for exactly these people, in every folder. It
		// moves nothing by itself.
		public async Task SetWhereAsync(PersonGroupViewModel group, string? where, bool every)
		{
			every = (every && where is not null) || where == "stay";
			if (!await RunAsync(api => api.PeopleView.SetGroupRuleAsync(group.Group.Names, where, !every)))
				return;
			Say(where switch
			{
				"stay" => "MediaMind_PP_RuleSavedStay".GetLocalizedResource(),
				null => "MediaMind_PP_RuleSavedAsk".GetLocalizedResource(),
				_ => Counts.Format((every ? "MediaMind_PP_RuleSaved" : "MediaMind_PP_PickSaved").GetLocalizedResource(), PersonGroupViewModel.FolderName(where)),
			});
			await LoadAsync();
		}

		// A folder for pictures of several people of this group: listed for them from now on, and picked.
		public async Task AddSharedAsync(PersonGroupViewModel group, string folder)
		{
			if (group.Group.GroupDir is string scope && await RunAsync(api => api.PeopleView.SetGroupSharedAsync(scope, folder, null)))
				await SetWhereAsync(group, folder, group.EveryTime);
		}
	}
}
