// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Windows.Storage;

namespace Files.App.ViewModels.People
{
	// What the People page says before anything is searched for: who is worth a look and why, who
	// belongs together by their folders, and the lenses everyone can be seen through.
	public sealed partial class PeopleHomePageViewModel
	{
		public const string Everyone = "all";

		private const string SortSettingKey = "MediaMindPeopleSort";

		// From this many files on it matters that they were filed from one look, or have no folder.
		private const int ManyFiles = 5;

		// Key, its name on the chip, and the tab of a person's page where it is dealt with.
		private static readonly (string Key, string Label, int Tab)[] Lenses =
		[
			("questions", "MediaMind_PH_LensQuestions", PersonPageViewModel.FacesTab),
			("one_look", "MediaMind_PH_LensOneLook", PersonPageViewModel.FacesTab),
			("outside", "MediaMind_PH_LensOutside", PersonPageViewModel.FilesTab),
			("no_folder", "MediaMind_PH_LensNoFolder", PersonPageViewModel.FilesTab),
			("unnamed", "MediaMind_PH_LensUnnamed", PersonPageViewModel.FilesTab),
		];

		private static IReadOnlyDictionary<string, PeopleInsight> insights = new Dictionary<string, PeopleInsight>();

		private async Task LoadInsightsAsync(MediaMindApiClient api, int version)
		{
			try
			{
				var fresh = await api.PeopleView.InsightsAsync();
				if (version != refreshVersion || !fresh.Ready || fresh.People is null)
					return;
				await OnUiAsync(() =>
				{
					insights = fresh.People;
					Rebuild();
				});
			}
			// The page is complete without them; the chips that need them stay away.
			catch (Exception ex)
			{
				App.Logger?.LogWarning(ex, "MediaMind: could not read what is worth a look");
			}
		}

		// How much of it there is for a person: 0 when the lens does not show them.
		private static int Measure(string lens, PeopleEntry entry)
		{
			var known = insights.GetValueOrDefault(entry.Id);
			return lens switch
			{
				"questions" => known?.Questions ?? 0,
				"one_look" => known is { Looks: <= 1 } && known.Filed >= ManyFiles ? known.Filed : 0,
				"outside" => entry.Name is not null && entry.Home is not null ? entry.ElsewhereFiles ?? 0 : 0,
				"no_folder" => entry.Name is not null && entry.Home is null && entry.Files >= ManyFiles ? entry.Files ?? 0 : 0,
				"unnamed" => entry.Name is null ? entry.Files ?? entry.MediaCount : 0,
				_ => 1,
			};
		}

		// Named from a group of faces: the user never said yes to one of them.
		private static bool IsUnchecked(PeopleEntry entry)
			=> insights.GetValueOrDefault(entry.Id) is { Looks: 0 };

		public ObservableCollection<FilterChipViewModel> LensChips { get; } = [];

		private string lens = Everyone;
		public string Lens
		{
			get => lens;
			set
			{
				if (SetProperty(ref lens, value))
					Rebuild(false);
			}
		}

		public int TabFor => Lenses.FirstOrDefault(l => l.Key == Lens).Tab;

		// most | name | newest
		private string sort = LoadSort();
		public string Sort
		{
			get => sort;
			set
			{
				if (!SetProperty(ref sort, value))
					return;
				try
				{
					ApplicationData.Current.LocalSettings.Values[SortSettingKey] = value;
				}
				// Settings unavailable: the order holds for this visit.
				catch (Exception)
				{
				}
				Rebuild(false);
			}
		}

		private static string LoadSort()
		{
			try
			{
				return ApplicationData.Current.LocalSettings.Values[SortSettingKey] as string ?? "most";
			}
			catch (Exception)
			{
				return "most";
			}
		}

		// Through a lens, whoever has most of it first. Otherwise pinned first, then the named, then
		// as the user sorts them, so a face seen once sinks below the people who matter.
		private IEnumerable<PeopleEntry> Ordered(IEnumerable<PeopleEntry> entries)
		{
			if (Lens != Everyone)
				return entries.OrderByDescending(e => Measure(Lens, e));
			var ordered = entries.OrderBy(e => e.Pinned ? 0 : 1).ThenBy(e => e.Name is null ? 1 : 0);
			return Sort switch
			{
				"name" => ordered.ThenBy(e => e.Name ?? e.AutoLabel, StringComparer.CurrentCultureIgnoreCase),
				"newest" => ordered.ThenByDescending(e => e.Last),
				_ => ordered.ThenByDescending(e => e.Files ?? e.MediaCount),
			};
		}

		private bool IsIn(PeopleEntry entry)
			=> Measure(Lens, entry) > 0 && (groupPeople is null || groupPeople.Contains(entry.Id));

		// The line under a face says what the lens is about.
		private string? NoteOf(PeopleEntry entry)
			=> Lens switch
			{
				"questions" => Counts.Format("MediaMind_PH_NoteQuestions".GetLocalizedResource(), Measure(Lens, entry)),
				"one_look" => Counts.Format((IsUnchecked(entry) ? "MediaMind_PH_NoteNoLook" : "MediaMind_PH_NoteOneLook").GetLocalizedResource(), Measure(Lens, entry)),
				"outside" => Counts.Format("MediaMind_PH_NoteOutside".GetLocalizedResource(), Measure(Lens, entry)),
				_ => null,
			};

		// Nothing asked for yet: the page shows what is worth knowing. Otherwise the answer comes first.
		private bool IsPlain => Lens == Everyone && SearchText.Trim().Length == 0 && !IsFoldersMode;

		public Visibility PlainVisibility => IsPlain && groupPath is null ? Visibility.Visible : Visibility.Collapsed;

		public string MainTitle => Counts.Format((SearchText.Trim().Length > 0 ? "MediaMind_PH_Found" : groupPath is not null ? "MediaMind_PH_Here" : Lens == Everyone ? "MediaMind_PH_Everyone" : "MediaMind_PeopleCountOnly").GetLocalizedResource(), MainPeople.Count);

		public Visibility MainTitleVisibility => IsFoldersMode ? Visibility.Collapsed : Visibility.Visible;

		public Visibility NobodyVisibility
			=> !IsFoldersMode && MainPeople.Count == 0 && overview?.Entries.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ChipsVisibility => IsFoldersMode || groupPath is not null || LensChips.Count < 2 ? Visibility.Collapsed : Visibility.Visible;

		// ---- worth a look ------------------------------------------------------------------

		public ObservableCollection<PeopleTipViewModel> Tips { get; } = [];

		public Visibility TipsVisibility => PlainVisibility == Visibility.Visible && Tips.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		private void BuildHome()
		{
			BuildGroups();

			var chips = new List<FilterChipViewModel> { new(Everyone, "MediaMind_PH_LensAll".GetLocalizedResource(), overview!.Entries.Count, Lens == Everyone) };
			var tips = new List<PeopleTipViewModel>();
			foreach (var (key, label, tab) in Lenses)
			{
				var who = overview.Entries.Where(e => Measure(key, e) > 0).ToList();
				if (who.Count > 0 || Lens == key)
					chips.Add(new(key, label.GetLocalizedResource(), who.Count, Lens == key));
				// The one it matters most for, with the button that opens where it is put right.
				if (key is not ("questions" or "one_look" or "outside") || who.Count == 0)
					continue;
				var top = who.MaxBy(e => Measure(key, e))!;
				if (tips.Any(t => t.Person.Entry.Id == top.Id))
					top = who.Where(e => tips.All(t => t.Person.Entry.Id != e.Id)).MaxBy(e => Measure(key, e));
				if (top is null)
					continue;
				tips.Add(new(key, TileOf(top), Counts.Format(("MediaMind_PH_Tip_" + (key == "one_look" && IsUnchecked(top) ? "no_look" : key)).GetLocalizedResource(), Measure(key, top)),
					("MediaMind_PH_TipDo_" + key).GetLocalizedResource(), tab));
			}
			LensChips.SyncTo(chips, c => c.Key, (a, b) => a.Text == b.Text && a.IsOn == b.IsOn);
			Tips.SyncTo(tips, t => t.Key, (a, b) => a.Text == b.Text && a.Person == b.Person);
			foreach (var name in new[] { nameof(PlainVisibility), nameof(TipsVisibility), nameof(MainTitleVisibility), nameof(ChipsVisibility), nameof(GroupsVisibility), nameof(GroupPlaceVisibility), nameof(GroupTitle), nameof(GroupPath), nameof(GroupTrail) })
				OnPropertyChanged(name);
		}

		// ---- groups: people whose own folders lie in one bigger folder ----------------------------

		private string? groupPath;
		private HashSet<string>? groupPeople;

		public ObservableCollection<PeopleFamilyViewModel> Groups { get; } = [];

		public Visibility GroupsVisibility => IsPlain && Groups.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		// The group on screen, when one was opened.
		public Visibility GroupPlaceVisibility => groupPath is null || IsFoldersMode ? Visibility.Collapsed : Visibility.Visible;

		public string GroupTitle => FamilyAt(groupPath)?.Name ?? string.Empty;

		public string GroupPath => groupPath is null ? string.Empty : MediaMindPaths.OnMappedDrive(groupPath);

		// The bigger groups it is in, outermost first.
		public IReadOnlyList<PeopleFamilyViewModel> GroupTrail
		{
			get
			{
				var trail = new List<PeopleFamilyViewModel>();
				for (var at = FamilyAt(FamilyAt(groupPath)?.Parent); at is not null; at = FamilyAt(at.Parent))
					trail.Insert(0, new PeopleFamilyViewModel(at, [], 0));
				return trail;
			}
		}

		public void OpenGroupFolder(string? path)
		{
			groupPath = path;
			Rebuild(false);
		}

		// Everything in the group's folder, people or not, in the pop-up.
		public void OpenGroupFiles()
		{
			if (groupPath is not null)
				ShowDetail(new PersonDetailViewModel(groupPath, GroupTitle, true));
		}

		private PeopleFamily? FamilyAt(string? path)
			=> path is null ? null : overview?.Families?.FirstOrDefault(f => string.Equals(f.Path, path, StringComparison.OrdinalIgnoreCase));

		private void BuildGroups()
		{
			var families = overview!.Families ?? [];
			var inside = families.Where(f => f.Parent is not null).ToLookup(f => f.Parent!, StringComparer.OrdinalIgnoreCase);
			IEnumerable<string> PeopleOf(PeopleFamily family)
				=> family.Homes.Concat(inside[family.Path].SelectMany(PeopleOf));

			// It is gone, or its people moved: back to everyone.
			if (groupPath is not null && FamilyAt(groupPath) is null)
				groupPath = null;
			groupPeople = FamilyAt(groupPath) is PeopleFamily now ? PeopleOf(now).ToHashSet() : null;

			var shown = groupPath is null ? families.Where(f => f.Parent is null).ToList() : inside[groupPath].ToList();
			// One folder around everything says nothing: what is in it does.
			while (groupPath is null && shown.Count == 1 && shown[0].Homes.Count == 0 && inside[shown[0].Path].Any())
				shown = inside[shown[0].Path].ToList();

			Groups.SyncTo(shown
				.OrderByDescending(f => f.Total).ThenBy(f => f.Name, StringComparer.CurrentCultureIgnoreCase)
				.Select(f => new PeopleFamilyViewModel(f, PeopleOf(f).Where(entriesById.ContainsKey).Select(id => entriesById[id])
					.OrderByDescending(e => e.Files ?? 0).Take(PeopleFamilyViewModel.Shown).Select(TileOf).ToList(), inside[f.Path].Count()))
				.ToList(), g => g.Path, (a, b) => a.Text == b.Text && a.CountText == b.CountText && a.People.SequenceEqual(b.People));
		}

		// ---- coming back to it --------------------------------------------------------------------------

		// By address: everyone, and each group that was opened.
		private static readonly Dictionary<string, (string Search, string Lens, List<string> Nodes, double Scroll)> places = [];

		public void Leave(string address, double scroll)
			=> places[address] = (SearchText, Lens, navStack.ToList(), scroll);

		// As it was left: a look at somebody and Back is where one was. Returns how far it was scrolled.
		public double Return(string address)
		{
			if (!places.TryGetValue(address, out var left))
				return 0;
			searchText = left.Search;
			lens = left.Lens;
			navStack.Clear();
			navStack.AddRange(left.Nodes);
			OnPropertyChanged(nameof(SearchText));
			Rebuild(false);
			return left.Scroll;
		}
	}

	// "Fern: 31 faces wait for a yes or no", and the button that opens them.
	public sealed class PeopleTipViewModel(string key, PeopleTileViewModel person, string text, string action, int tab)
	{
		public override string ToString() => Person.Text + ": " + Text;

		public string Key { get; } = key;

		public PeopleTileViewModel Person { get; } = person;

		public string Text { get; } = text;

		public string Action { get; } = action;

		public int Tab { get; } = tab;
	}

	// A bigger folder that holds the folders of several people, by their faces.
	public sealed class PeopleFamilyViewModel
	{
		public const int Shown = 5;

		public string Path { get; }

		public string Text { get; }

		public string CountText { get; }

		public IReadOnlyList<PeopleTileViewModel> People { get; }

		public override string ToString() => Text;

		public PeopleFamilyViewModel(PeopleFamily family, IReadOnlyList<PeopleTileViewModel> people, int inside)
		{
			Path = family.Path;
			Text = family.Name;
			People = people;
			CountText = Counts.Format((inside > 0 ? "MediaMind_PH_GroupCountInside" : "MediaMind_PeopleFolderCount").GetLocalizedResource(), family.Total, family.Files, inside);
		}
	}
}
