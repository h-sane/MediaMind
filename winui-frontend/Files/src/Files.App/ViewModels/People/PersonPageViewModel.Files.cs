// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.ViewModels.People
{
	// Every photo and video they are in, gathered by the folder it lies in, their own first.
	public sealed partial class PersonPageViewModel
	{
		private const string All = "all";

		// The reasons of person_page.py, gathered into what can be done about them.
		private static readonly (string Key, string Label, string[] Whys)[] FileFilters =
		[
			("home", "MediaMind_PP_FilterHome", ["home", "group_home"]),
			("ready", "MediaMind_PP_FilterReady", ["ready"]),
			("no_folder", "MediaMind_PP_FilterNoFolder", ["no_folder"]),
			("others", "MediaMind_PP_WhyOthers", ["others"]),
			("group", "MediaMind_PP_FilterGroup", ["group", "ready_group"]),
			("check", "MediaMind_PP_FilterCheck", ["check"]),
			("copy", "MediaMind_PP_FilterCopy", ["copy"]),
			("kept", "MediaMind_PP_FilterKept", ["kept"]),
		];

		private List<PersonFileViewModel> files = [];
		private Dictionary<long, PersonFileViewModel> fileById = [];
		private Dictionary<long, int> dirOf = [];
		private IReadOnlyList<PersonPageDir> dirs = [];

		public static string WhyText(string why)
			=> why switch
			{
				"group_home" => "MediaMind_PP_WhyGroupHome".GetLocalizedResource(),
				"ready" => "MediaMind_PP_WhyReady".GetLocalizedResource(),
				"ready_group" => "MediaMind_PP_WhyReadyGroup".GetLocalizedResource(),
				"check" => "MediaMind_PP_WhyCheck".GetLocalizedResource(),
				"group" => "MediaMind_PP_WhyGroup".GetLocalizedResource(),
				"kept" => "MediaMind_PP_WhyKept".GetLocalizedResource(),
				"no_folder" => "MediaMind_PP_WhyNoFolder".GetLocalizedResource(),
				"others" => "MediaMind_PP_WhyOthers".GetLocalizedResource(),
				"copy" => "MediaMind_PP_WhyCopy".GetLocalizedResource(),
				_ => string.Empty,
			};

		// A new list is a new view for the grid; a refresh changes the one on screen in place.
		private ObservableCollection<PersonFolderGroup> fileGroups = [];
		public ObservableCollection<PersonFolderGroup> FileGroups
		{
			get => fileGroups;
			private set => SetProperty(ref fileGroups, value);
		}

		public ObservableCollection<FilterChipViewModel> FileChips { get; } = [];

		public ObservableCollection<PersonPlaceViewModel> Places { get; } = [];

		public string FilesLabel => Counts.Format("MediaMind_PP_TabFiles".GetLocalizedResource(), files.Count);

		// "212 files in 9 folders, 40 ready to move to their folder".
		public string SummaryText => person is null ? string.Empty
			: Counts.Format((ReadyFiles.Count > 0 ? "MediaMind_PP_SummaryReady" : "MediaMind_PP_Summary").GetLocalizedResource(), files.Count, dirs.Count, ReadyFiles.Count);

		public IReadOnlyList<PersonFileViewModel> ReadyFiles { get; private set; } = [];

		public string MoveReadyText => Counts.Format("MediaMind_PP_MoveReady".GetLocalizedResource(), ReadyFiles.Count);

		public Visibility MoveReadyVisibility => ReadyFiles.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		private string fileFilter = All;
		public string FileFilter
		{
			get => fileFilter;
			set
			{
				if (!SetProperty(ref fileFilter, value))
					return;
				chosenFolder = null;
				foreach (var chip in FileChips)
					chip.IsOn = chip.Key == value;
				BuildFiles(false);
			}
		}

		private string fileSearch = string.Empty;
		public string FileSearch
		{
			get => fileSearch;
			set
			{
				if (SetProperty(ref fileSearch, value))
					BuildLists();
			}
		}

		// newest | oldest | name | size
		private string fileSort = Remembered("FileSort", "newest");
		public string FileSort
		{
			get => fileSort;
			set
			{
				if (!SetProperty(ref fileSort, value))
					return;
				Remember("FileSort", value);
				BuildLists();
			}
		}

		// most | name | newest
		private string folderSort = Remembered("FolderSort", "most");
		public string FolderSort
		{
			get => folderSort;
			set
			{
				if (!SetProperty(ref folderSort, value))
					return;
				Remember("FolderSort", value);
				BuildLists();
			}
		}

		public Visibility NoFilesVisibility => person is not null && FileGroups.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		// Rows are [file id, folder index, name, kind, size, mtime, [index into People]].
		private void TakeFiles(PersonPageResult fresh)
		{
			var people = fresh.People ?? [];
			var first = person is null || files.Count == 0;
			var known = fileById;
			dirs = fresh.Dirs ?? [];
			files = new List<PersonFileViewModel>(fresh.Files?.Count ?? 0);
			fileById = [];
			dirOf = [];
			foreach (var row in fresh.Files ?? [])
			{
				if (row.Count < 7)
					continue;
				var dir = row[1].GetInt32();
				if (dir < 0 || dir >= dirs.Count)
					continue;
				var others = row[6].GetArrayLength() == 0 ? (IReadOnlyList<string>)[]
					: row[6].EnumerateArray().Select(i => i.GetInt32()).Where(i => i < people.Count).Select(i => people[i].Name).ToList();
				var file = new PersonFileViewModel(row[0].GetInt64(), System.IO.Path.Combine(dirs[dir].Path, row[2].GetString() ?? string.Empty),
					row[3].GetString() ?? string.Empty, row[4].GetInt64(), row[5].GetDouble(), others);
				if (known.TryGetValue(file.Id, out var old))
				{
					if (old.SameAs(file))
						file = old; // keeps its picture
					else
						file.Why = old.Why;
				}
				file.IsBusy = moving.Contains(file.Id);
				files.Add(file);
				fileById[file.Id] = file;
				dirOf[file.Id] = dir;
			}
			BuildFiles(!first);
			BuildPlaces();
		}

		// Deleted: gone from the page at once, before the engine has read anything again.
		public void TakeOut(IEnumerable<string> paths)
		{
			var gone = paths.ToHashSet(StringComparer.OrdinalIgnoreCase);
			foreach (var file in files.Where(f => gone.Contains(f.Path)).ToList())
			{
				files.Remove(file);
				fileById.Remove(file.Id);
				dirOf.Remove(file.Id);
			}
			faces.RemoveAll(f => f.Face.Path is string path && gone.Contains(path));
			BuildFiles(true);
			BuildPlaces();
			BuildGroupFiles(true);
			BuildFaces(true);
		}

		private void BuildPlaces()
		{
			var counts = dirOf.Values.GroupBy(d => d).ToDictionary(g => g.Key, g => g.Count());
			Places.SyncTo(Enumerable.Range(0, dirs.Count)
				.Where(counts.ContainsKey)
				.OrderBy(d => dirs[d].Own ? 0 : 1).ThenByDescending(d => counts[d])
				.Select(d => new PersonPlaceViewModel(dirs[d].Path, dirs[d].Name, string.Join(" \\ ", dirs[d].Above), counts[d]))
				.ToList(), p => p.Path, (a, b) => a.CountText == b.CountText);
		}

		// Folders of nobody else's that already hold most of their files.
		public IReadOnlyList<PersonPlaceViewModel> HomeSuggestions
		{
			get
			{
				var free = dirs.Where(d => !d.Own && !d.Inbox && d.Owner is null).Select(d => d.Path).ToHashSet();
				return Places.Where(p => free.Contains(p.Path)).Take(3).ToList();
			}
		}

		private bool IsShown(PersonFileViewModel file)
		{
			if (FileFilter != All && !FileFilters.First(f => f.Key == FileFilter).Whys.Contains(file.Why))
				return false;
			return IsTyped(file);
		}

		private bool IsTyped(PersonFileViewModel file)
		{
			var typed = FileSearch.Trim();
			return typed.Length == 0
				|| file.FileName.Contains(typed, StringComparison.CurrentCultureIgnoreCase)
				|| dirs[dirOf[file.Id]].Name.Contains(typed, StringComparison.CurrentCultureIgnoreCase)
				|| file.Others.Any(o => o.Contains(typed, StringComparison.CurrentCultureIgnoreCase));
		}

		private IEnumerable<PersonFileViewModel> Sorted(IEnumerable<PersonFileViewModel> some)
			=> FileSort switch
			{
				"oldest" => some.OrderBy(f => f.Modified),
				"name" => some.OrderBy(f => (object?)f.FileName, NaturalStringComparer.GetForProcessor()),
				"size" => some.OrderByDescending(f => f.Size),
				_ => some.OrderByDescending(f => f.Modified),
			};

		private void BuildLists()
		{
			BuildFiles(false);
			BuildGroupFiles(false);
		}

		// By the folder they lie in, their own first.
		private List<PersonFolderGroup> Foldered(IEnumerable<PersonFileViewModel> some)
		{
			var ordered = some.GroupBy(f => dirOf[f.Id])
				.Select(g => new PersonFolderGroup(dirs[g.Key], WhoseText(dirs[g.Key]), Sorted(g)))
				.OrderBy(g => g.Dir.Own ? 0 : 1);
			return (FolderSort switch
			{
				"name" => ordered.ThenBy(g => (object?)g.Name, NaturalStringComparer.GetForProcessor()),
				"newest" => ordered.ThenByDescending(g => g.Max(f => f.Modified)),
				_ => ordered.ThenByDescending(g => g.Count),
			}).ToList();
		}

		private static void ShowInPlace(ObservableCollection<PersonFolderGroup> on, List<PersonFolderGroup> fresh)
		{
			var shown = on.ToDictionary(g => g.Path);
			for (var i = 0; i < fresh.Count; i++)
			{
				if (!shown.TryGetValue(fresh[i].Path, out var old) || old.Whose != fresh[i].Whose)
					continue;
				old.SyncTo(fresh[i], f => f.Id);
				fresh[i] = old;
			}
			on.SyncTo(fresh, g => g.Path);
		}

		private void BuildFiles(bool inPlace)
		{
			// What it showed has been dealt with: on to the rest, not to an empty page.
			if (inPlace && FileFilter != All && files.Count > 0 && !files.Any(f => FileFilters.First(x => x.Key == FileFilter).Whys.Contains(f.Why)))
			{
				fileFilter = All;
				chosenFolder = null;
				OnPropertyChanged(nameof(FileFilter));
			}

			var fresh = Foldered(files.Where(IsShown));
			if (inPlace)
				ShowInPlace(FileGroups, fresh);
			else
				FileGroups = new ObservableCollection<PersonFolderGroup>(fresh);

			foreach (var group in FileGroups)
				group.Describe();
			BuildFileChips();
			FilesChanged();
		}

		private static string WhoseText(PersonPageDir dir)
			=> dir.Own ? "MediaMind_PP_TheirFolder".GetLocalizedResource()
				: dir.Owner is string owner ? Counts.Format("MediaMind_PP_FolderOf".GetLocalizedResource(), owner)
				: dir.Inbox ? "MediaMind_PP_Inbox".GetLocalizedResource()
				: string.Empty;

		private void BuildFileChips()
		{
			var byWhy = files.GroupBy(f => f.Why).ToDictionary(g => g.Key, g => g.Count());
			var chips = new List<FilterChipViewModel> { new(All, "MediaMind_PP_FilterAll".GetLocalizedResource(), files.Count, FileFilter == All) };
			foreach (var (key, label, whys) in FileFilters)
			{
				var count = whys.Sum(w => byWhy.GetValueOrDefault(w));
				if (count > 0 || FileFilter == key)
					chips.Add(new(key, label.GetLocalizedResource(), count, FileFilter == key));
			}
			FileChips.SyncTo(chips, c => c.Key, (a, b) => a.Text == b.Text && a.IsOn == b.IsOn);
		}

		private void FilesChanged()
		{
			ReadyFiles = files.Where(f => f.Why == "ready" && !f.IsBusy).ToList();
			OnPropertyChanged(nameof(FilesLabel));
			OnPropertyChanged(nameof(SummaryText));
			OnPropertyChanged(nameof(MoveReadyText));
			OnPropertyChanged(nameof(MoveReadyVisibility));
			OnPropertyChanged(nameof(NoFilesVisibility));
			OnPropertyChanged(nameof(FileNextText));
			OnPropertyChanged(nameof(FileNextVisibility));
			OnPropertyChanged(nameof(FileDestText));
			OnPropertyChanged(nameof(FileDestTip));
			OnPropertyChanged(nameof(FileMoveVisibility));
		}

		// ---- what can be done with the part on screen --------------------------------------------

		// Files in the wrong place, or that could be in a better one: all but copies and group pictures,
		// which have a page and a tab of their own.
		public Visibility FileMoveVisibility
			=> IsNamed && FileFilter is "ready" or "no_folder" or "others" or "check" or "kept" ? Visibility.Visible : Visibility.Collapsed;

		public string FileNextText
			=> FileFilter switch
			{
				"check" => "MediaMind_PP_NextCheck".GetLocalizedResource(),
				"copy" => "MediaMind_PP_NextCopy".GetLocalizedResource(),
				"group" => "MediaMind_PP_NextGroup".GetLocalizedResource(),
				_ => string.Empty,
			};

		public Visibility FileNextVisibility => FileNextText.Length > 0 && FileGroups.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		// Another folder than their own, for the part on screen only.
		private string? chosenFolder;

		public string? FileDest => chosenFolder ?? Home;

		public string FileDestText => FileDest is string folder ? PersonGroupViewModel.FolderName(folder) : "MediaMind_PP_WhereNone".GetLocalizedResource();

		public string FileDestTip => FileDest is string folder ? MediaMindPaths.OnMappedDrive(folder) : FileDestText;

		public void ChooseFileDest(string? folder)
		{
			chosenFolder = folder;
			FilesChanged();
		}

		// The group of a folder, bringing it into view when a filter hides it.
		public PersonFolderGroup? GroupOf(string path)
		{
			if (FileGroups.All(g => g.Path != path))
			{
				FileSearch = string.Empty;
				FileFilter = All;
			}
			return FileGroups.FirstOrDefault(g => g.Path == path);
		}

		// ---- moving ---------------------------------------------------------------------------

		// to null: their own folder.
		public async Task<PersonFilesMovePlan?> PlanMoveAsync(IReadOnlyList<PersonFileViewModel> some, string? to)
		{
			PersonFilesMovePlan? plan = null;
			// Not through Say: that drops the Undo of the last move, and closes by itself.
			var (open, text, severity) = (IsMessageOpen, MessageText, MessageSeverity);
			var checking = ++message;
			MessageSeverity = InfoBarSeverity.Informational;
			MessageText = "MediaMind_PP_Planning".GetLocalizedResource();
			IsMessageOpen = true;
			await RunAsync(async api => plan = await api.PeopleView.MovePlanAsync(new(Person, some.Select(f => f.Id).ToList(), to, false)));
			// A newer message (a failure) stays. Otherwise what was there comes back if it still had a use.
			if (checking == message)
			{
				MessageText = text;
				MessageSeverity = severity;
				IsMessageOpen = open && ((undoManifest ?? undoAnswer ?? zip) is not null || severity == InfoBarSeverity.Error);
			}
			return plan;
		}

		public async Task MoveAsync(IReadOnlyList<PersonFileViewModel> some, string? to, PersonFilesMovePlan plan)
		{
			SetMoving(some, true);
			Say(Counts.Format("MediaMind_PP_Moving".GetLocalizedResource(), plan.Moves), InfoBarSeverity.Informational);
			if (await RunAsync(async api =>
				{
					var job = await api.PeopleView.MoveFilesAsync(new(Person, some.Select(f => f.Id).ToList(), to, false, plan.PlanHash));
					if (job.State == "queued" && job.Phase == "waiting")
						Say(Counts.Format("MediaMind_PP_MoveQueued".GetLocalizedResource(), plan.Moves), InfoBarSeverity.Informational);
					Await(job, over => Moved(over, some));
				}))
				return;
			SetMoving(some, false);
		}

		// Being moved, or in line for it: a page read again meanwhile keeps them marked, and offers them no second time.
		private readonly HashSet<long> moving = [];

		private void SetMoving(IReadOnlyList<PersonFileViewModel> some, bool on)
		{
			foreach (var id in some.Select(f => f.Id))
			{
				if (on)
					moving.Add(id);
				else
					moving.Remove(id);
				if (fileById.TryGetValue(id, out var file))
					file.IsBusy = on;
			}
			FilesChanged();
		}

		private void Moved(JobSnapshot job, IReadOnlyList<PersonFileViewModel> some)
		{
			SetMoving(some, false);
			var moved = ResultNumber(job, "moved");
			var copies = ResultCount(job, "to_duplicates");
			var failed = ResultCount(job, "errors");
			if (job.State != "succeeded")
				Say(string.IsNullOrEmpty(job.Error) ? "MediaMind_PP_MoveStopped".GetLocalizedResource() : job.Error, InfoBarSeverity.Warning, ResultText(job, "manifest_path"));
			else
			{
				var text = new List<string>();
				if (moved > 0 || copies + failed == 0)
					text.Add(Counts.Format("MediaMind_PP_Moved".GetLocalizedResource(), moved, System.IO.Path.GetFileName((ResultText(job, "dest") ?? string.Empty).TrimEnd('\\', '/'))));
				if (copies > 0)
					text.Add(Counts.Format("MediaMind_PP_MovedCopies".GetLocalizedResource(), copies));
				if (failed > 0)
					text.Add(Counts.Format("MediaMind_PP_MovedFailed".GetLocalizedResource(), failed));
				Say(string.Join(" ", text), failed > 0 ? InfoBarSeverity.Warning : InfoBarSeverity.Success, moved > 0 ? ResultText(job, "manifest_path") : null);
			}
			_ = LoadAsync();
		}

		// ---- "not them" on whole files ------------------------------------------------------------

		// name null: not them. Otherwise that is who their face in these files is.
		public async Task NotThemInAsync(IReadOnlyList<PersonFileViewModel> some, string? name)
		{
			foreach (var file in some)
				file.IsBusy = true;
			var ids = some.Select(f => f.Id).ToList();
			if (await RunAsync(async api => Answered(await api.PeopleView.AnswerAsync(new(Person, name is null ? "no" : "someone", [], ids, name)), some.Count, name)))
			{
				var gone = ids.ToHashSet();
				foreach (var group in FileGroups.ToList())
				{
					foreach (var file in group.Where(f => gone.Contains(f.Id)).ToList())
						group.Remove(file);
					if (group.Count == 0)
						FileGroups.Remove(group);
					else
						group.Describe();
				}
				files.RemoveAll(f => gone.Contains(f.Id));
				BuildFileChips();
				FilesChanged();
				return;
			}
			foreach (var file in some)
				file.IsBusy = false;
		}

		// ---- zip ----------------------------------------------------------------------------------

		// some null: everything they are in.
		public Task ExportAsync(string folder, IReadOnlyList<PersonFileViewModel>? some)
		{
			var stem = new string(ShownName.Select(c => System.IO.Path.GetInvalidFileNameChars().Contains(c) ? '_' : c).ToArray()).Trim();
			var path = System.IO.Path.Combine(folder, stem + ".zip");
			for (var n = 2; System.IO.File.Exists(path) || System.IO.File.Exists(path + ".part"); n++)
				path = System.IO.Path.Combine(folder, $"{stem} ({n}).zip");
			Say(Counts.Format("MediaMind_PeopleExporting".GetLocalizedResource(), System.IO.Path.GetFileName(path)), InfoBarSeverity.Informational);
			return RunAsync(async api => Await(some is null
				? await api.PeopleView.ExportAsync([Id], All, false, path)
				: await api.PeopleView.ExportPickedAsync(some.Select(f => f.Id).ToList(), path), Exported));
		}

		private void Exported(JobSnapshot job)
		{
			if (job.State != "succeeded")
			{
				Say("MediaMind_PeopleExportFailed".GetLocalizedResource(), InfoBarSeverity.Error);
				return;
			}
			var saved = ResultText(job, "zip");
			var name = System.IO.Path.GetFileName(saved ?? string.Empty);
			var skipped = ResultNumber(job, "skipped");
			Say(skipped > 0
				? Counts.Format("MediaMind_PeopleExportedSkipped".GetLocalizedResource(), ResultNumber(job, "files"), name, skipped)
				: Counts.Format("MediaMind_PeopleExported".GetLocalizedResource(), ResultNumber(job, "files"), name), savedZip: saved);
		}
	}
}
