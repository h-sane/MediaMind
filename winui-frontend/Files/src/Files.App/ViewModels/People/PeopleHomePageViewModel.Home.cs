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

		// Something the user did with them: never hidden.
		private static bool IsKept(PeopleEntry entry)
			=> entry.Pinned || entry.CollectionId is not null || entry.Tags is { Count: > 0 };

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
				// A face seen once and nowhere else, likely a stranger, waits until it turns up again.
				"unnamed" => entry.Name is null && (entry.Again != 0 || IsKept(entry)) ? entry.Files ?? entry.MediaCount : 0,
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
			=> Measure(Lens, entry) > 0 && (groupPeople is null || groupPeople.Contains(entry.Id))
				&& (entry.Name is not null || !NamedOnly);

		// Everyone means the people who have a name. A face nobody named, often a stranger seen
		// once, is under "Not named yet" and found by searching.
		private bool NamedOnly
			=> Lens == Everyone && groupPath is null && SearchText.Trim().Length == 0 && overview!.Entries.Any(e => e.Name is not null);

		// The line under a face says what the lens is about.
		private string? NoteOf(PeopleEntry entry)
			=> Lens switch
			{
				"questions" => Counts.Format("MediaMind_PH_NoteQuestions".GetLocalizedResource(), Measure(Lens, entry)),
				"one_look" => Counts.Format((IsUnchecked(entry) ? "MediaMind_PH_NoteNoLook" : "MediaMind_PH_NoteOneLook").GetLocalizedResource(), Measure(Lens, entry)),
				"outside" => Counts.Format("MediaMind_PH_NoteOutside".GetLocalizedResource(), Measure(Lens, entry)),
				"unnamed" when entry.Again > 0 => Counts.Format("MediaMind_PH_NoteAgain".GetLocalizedResource(), entry.Again),
				_ => null,
			};

		// Nothing asked for yet: the page shows what is worth knowing. Otherwise the answer comes first.
		private bool IsPlain => Lens == Everyone && SearchText.Trim().Length == 0;

		public Visibility PlainVisibility => IsPlain && groupPath is null ? Visibility.Visible : Visibility.Collapsed;

		public string MainTitle
			=> SearchText.Trim().Length == 0 && groupPath is not null && visitorCount > 0
				? Counts.Format("MediaMind_PH_HereAndSeen".GetLocalizedResource(), MainPeople.Count - visitorCount, visitorCount)
				: Counts.Format((SearchText.Trim().Length > 0 ? "MediaMind_PH_Found" : groupPath is not null ? "MediaMind_PH_Here" : Lens == Everyone ? "MediaMind_PH_Everyone" : "MediaMind_PeopleCountOnly").GetLocalizedResource(), MainPeople.Count);

		public Visibility NobodyVisibility
			=> MainPeople.Count == 0 && overview?.Entries.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ChipsVisibility => groupPath is not null || LensChips.Count < 2 ? Visibility.Collapsed : Visibility.Visible;

		// ---- worth a look ------------------------------------------------------------------

		public ObservableCollection<PeopleTipViewModel> Tips { get; } = [];

		public Visibility TipsVisibility => PlainVisibility == Visibility.Visible && Tips.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		private void BuildHome()
		{
			BuildGroups();

			var named = overview!.Entries.Count(e => e.Name is not null);
			var chips = new List<FilterChipViewModel> { new(Everyone, "MediaMind_PH_LensAll".GetLocalizedResource(), named > 0 ? named : overview.Entries.Count, Lens == Everyone) };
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
			foreach (var name in new[] { nameof(PlainVisibility), nameof(TipsVisibility), nameof(ChipsVisibility), nameof(GroupsVisibility), nameof(GroupPlaceVisibility), nameof(GroupFolderVisibility), nameof(GroupPinText), nameof(PinnedVisibility), nameof(GroupTitle), nameof(GroupPath), nameof(GroupTrail), nameof(LooseVisibility), nameof(LooseTitle) })
				OnPropertyChanged(name);
		}

		// ---- groups: people whose own folders lie in one bigger folder, and collections ---------------

		// A folder's path, or "c:{id}" for a collection the user made: both narrow the grid to their people.
		private const string CollectionPrefix = "c:";

		private string? groupPath;
		private HashSet<string>? groupPeople;
		private int visitorCount;

		public ObservableCollection<PeopleFamilyViewModel> Groups { get; } = [];

		// Folders right inside the group on screen that nobody's pictures are set to go to.
		public ObservableCollection<PeopleFamilyViewModel> LooseFolders { get; } = [];

		public Visibility LooseVisibility => IsPlain && groupPath is not null && LooseFolders.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string LooseTitle => string.Format("MediaMind_PH_Loose".GetLocalizedResource(), LooseFolders.Count);

		public Visibility GroupsVisibility => IsPlain && Groups.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		// The group on screen, when one was opened.
		public Visibility GroupPlaceVisibility => groupPath is null ? Visibility.Collapsed : Visibility.Visible;

		private bool IsFolderGroup => groupPath is not null && !groupPath.StartsWith(CollectionPrefix, StringComparison.Ordinal);

		// "Show all its files" and "Open folder": only a folder has them.
		public Visibility GroupFolderVisibility => IsFolderGroup ? Visibility.Visible : Visibility.Collapsed;

		public string GroupTitle => FamilyAt(groupPath)?.Name ?? string.Empty;

		public string GroupPath => IsFolderGroup ? MediaMindPaths.OnMappedDrive(groupPath!) : string.Empty;

		public string GroupPinText => (groupPath is not null && IsPinned(groupPath) ? "MediaMind_PeopleUnpin" : "MediaMind_PeoplePin").GetLocalizedResource();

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
			SharedFolders.Clear();
			Rebuild(false);
			_ = LoadSharedAsync();
		}

		// The folders this group keeps pictures of several of its people in.
		public ObservableCollection<SharedFolderItem> SharedFolders { get; } = [];

		private async Task LoadSharedAsync()
		{
			if (!IsFolderGroup || groupPath is not string group)
				return;
			await RunAsync(async api => await ShowSharedAsync(group, (await api.PeopleView.GroupSharedAsync(group)).Folders));
		}

		public Task SetSharedAsync(string? add, string? remove)
			=> IsFolderGroup && groupPath is string group
				? RunAsync(async api => await ShowSharedAsync(group, (await api.PeopleView.SetGroupSharedAsync(group, add, remove)).Folders))
				: Task.CompletedTask;

		private Task ShowSharedAsync(string group, IReadOnlyList<string> folders)
			=> OnUiAsync(() =>
			{
				if (group != groupPath)
					return;
				SharedFolders.Clear();
				foreach (var folder in folders)
					SharedFolders.Add(new SharedFolderItem(folder));
			});

		public static string CollectionPlace(string id) => CollectionPrefix + id;

		// Everything in the group's folder, people or not, in the pop-up.
		public void OpenGroupFiles()
		{
			if (IsFolderGroup)
				ShowDetail(new PersonDetailViewModel(groupPath!, GroupTitle, true));
		}

		public Task ToggleGroupPinAsync()
			=> groupPath is null ? Task.CompletedTask : TogglePinAsync(IsPinned(groupPath), [PinKey(groupPath)], PinKey(groupPath));

		private static string PinKey(string place)
			=> place.StartsWith(CollectionPrefix, StringComparison.Ordinal) ? place : "f:" + place;

		public bool IsPinned(string place)
			=> overview?.Pins.Any(p => string.Equals(p.Key, PinKey(place), StringComparison.OrdinalIgnoreCase)) == true;

		// Whether a pinned folder still holds a group of people; otherwise it opens as a folder.
		public bool IsGroup(string place) => FamilyAt(place) is not null;

		private PeopleFamilyViewModel PinnedPlace(PeoplePin pin)
		{
			var path = pin.Kind == "folder" ? pin.Key[2..] : pin.Key;
			if (FamilyAt(path) is PeopleFamily family)
				return Card(family);
			return new PeopleFamilyViewModel(path, pin.Label ?? "MediaMind_PeopleUnavailable".GetLocalizedResource());
		}

		private PeopleFamily? FamilyAt(string? path)
		{
			if (path is null)
				return null;
			if (!path.StartsWith(CollectionPrefix, StringComparison.Ordinal))
				return overview?.Families?.FirstOrDefault(f => string.Equals(f.Path, path, StringComparison.OrdinalIgnoreCase));
			if (!nodesById.TryGetValue(path[CollectionPrefix.Length..], out var node) || node.Kind != "collection")
				return null;
			var people = PeopleIn(node).Distinct().ToList();
			return new PeopleFamily(path, node.Name, null, people, people.Count, 0);
		}

		private static IEnumerable<string> PeopleIn(PeopleNode node)
			=> node.PersonIds.Concat(node.Subgroups.SelectMany(PeopleIn));

		// Named people who turn up in this folder's files but live elsewhere come after its own.
		private void AddVisitors(List<PeopleTileViewModel> main)
		{
			visitorCount = 0;
			if (Lens != Everyone)
				return;
			foreach (var visitor in FamilyAt(groupPath)?.Visitors ?? [])
			{
				if (!entriesById.TryGetValue(visitor.Id, out var entry) || !Matches(entry))
					continue;
				var tile = TileOf(entry);
				tile.Note = Counts.Format("MediaMind_PH_NoteSeenHere".GetLocalizedResource(), visitor.Files);
				main.Add(tile);
				visitorCount++;
			}
		}

		// Its own people and those of the groups inside it.
		private static IEnumerable<string> PeopleInGroup(PeopleFamily family, ILookup<string, PeopleFamily> inside)
			=> family.Homes.Concat(inside[family.Path].SelectMany(f => PeopleInGroup(f, inside)));

		private PeopleFamilyViewModel Card(PeopleFamily family)
		{
			var inside = (overview!.Families ?? []).Where(f => f.Parent is not null).ToLookup(f => f.Parent!, StringComparer.OrdinalIgnoreCase);
			return new(family, PeopleInGroup(family, inside).Where(entriesById.ContainsKey).Select(id => entriesById[id])
				.OrderByDescending(e => e.Files ?? 0).Take(PeopleFamilyViewModel.Shown).Select(TileOf).ToList(), inside[family.Path].Count());
		}

		private void BuildGroups()
		{
			var families = overview!.Families ?? [];
			var inside = families.Where(f => f.Parent is not null).ToLookup(f => f.Parent!, StringComparer.OrdinalIgnoreCase);
			// It is gone, or its people moved: back to everyone.
			if (groupPath is not null && FamilyAt(groupPath) is null)
				groupPath = null;
			groupPeople = FamilyAt(groupPath) is PeopleFamily now ? PeopleInGroup(now, inside).ToHashSet() : null;

			var shown = groupPath is null ? families.Where(f => f.Parent is null).ToList() : inside[groupPath].ToList();
			// One folder around everything says nothing: what is in it does.
			while (groupPath is null && shown.Count == 1 && shown[0].Homes.Count == 0 && inside[shown[0].Path].Any())
				shown = inside[shown[0].Path].ToList();

			Groups.SyncTo(shown
				.OrderByDescending(f => f.Total).ThenBy(f => f.Name, StringComparer.CurrentCultureIgnoreCase)
				.Select(Card)
				.ToList(), g => g.Path, (a, b) => a.SameAs(b));
			LooseFolders.SyncTo((FamilyAt(groupPath)?.Loose ?? []).Select(f => new PeopleFamilyViewModel(f)).ToList(), f => f.Path, (a, b) => a.SameAs(b));
		}

		// ---- coming back to it --------------------------------------------------------------------------

		// By address: everyone, and each group that was opened.
		private static readonly Dictionary<string, (string Search, string Lens, double Scroll)> places = [];

		public void Leave(string address, double scroll)
			=> places[address] = (SearchText, Lens, scroll);

		// As it was left: a look at somebody and Back is where one was. Returns how far it was scrolled.
		public double Return(string address)
		{
			if (!places.TryGetValue(address, out var left))
				return 0;
			searchText = left.Search;
			lens = left.Lens;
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

		// A pinned folder that is no group any more: just its name, and it opens as a folder.
		public PeopleFamilyViewModel(string path, string name)
		{
			Path = path;
			Text = name;
			People = [];
			CountText = "MediaMind_PH_PinnedFolder".GetLocalizedResource();
		}

		public Visibility FolderIconVisibility => People.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		// Faces in it still have no name: a click goes where they are named.
		public bool HasFacesToName { get; }

		public PeopleFamilyViewModel(PeopleLooseFolder folder)
		{
			Path = folder.Path;
			Text = folder.Name;
			People = [];
			// Also with nobody known there: Who's who is where the faces that are not grouped yet are.
			HasFacesToName = !folder.DuplicatesOnly && (folder.Unnamed > 0 || folder.Named == 0);
			var (key, people) = folder.DuplicatesOnly ? ("MediaMind_PH_LooseCopies", 0)
				: folder.Unnamed > 0 ? ("MediaMind_PH_LooseToName", folder.Unnamed)
				: folder.Named > 0 ? ("MediaMind_PH_LooseShared", folder.Named)
				: ("MediaMind_PH_LooseNobody", 0);
			CountText = Counts.Format(key.GetLocalizedResource(), folder.Files, people);
		}

		public bool SameAs(PeopleFamilyViewModel other)
			=> Text == other.Text && CountText == other.CountText && People.SequenceEqual(other.People);

		public PeopleFamilyViewModel(PeopleFamily family, IReadOnlyList<PeopleTileViewModel> people, int inside)
		{
			Path = family.Path;
			Text = family.Name;
			People = people;
			// A collection is picked by hand, so it has no files of its own to count.
			CountText = family.Files == 0
				? Counts.Format("MediaMind_PeopleCountOnly".GetLocalizedResource(), family.Total)
				: Counts.Format((inside > 0 ? "MediaMind_PH_GroupCountInside" : "MediaMind_PeopleFolderCount").GetLocalizedResource(), family.Total, family.Files, inside);
		}
	}

	public sealed class SharedFolderItem(string path)
	{
		public string Path { get; } = path;

		public string Name { get; } = System.IO.Path.GetFileName(path.TrimEnd('\\', '/'));
	}
}
