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

		// to: a folder, "stay", or null to be asked each time. From now on and in every folder; it
		// moves nothing by itself.
		public async Task SetRuleAsync(PersonGroupViewModel group, string? to)
		{
			if (!await RunAsync(api => api.PeopleView.SetGroupRuleAsync(group.Group.Names, to)))
				return;
			Say(to switch
			{
				null => "MediaMind_PP_RuleSavedAsk".GetLocalizedResource(),
				"stay" => "MediaMind_PP_RuleSavedStay".GetLocalizedResource(),
				_ => Counts.Format("MediaMind_PP_RuleSaved".GetLocalizedResource(), System.IO.Path.GetFileName(to.TrimEnd('\\', '/'))),
			});
			await LoadAsync();
		}
	}
}
