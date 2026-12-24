// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// People folders (docs/PEOPLE_FOLDERS_AUTOFILE_PLAN.md): how many files are sorted, a person's
	// own folder and moving their pictures there, and group pictures that need a place. The folder
	// belongs to the name, so it is the same in every scanned folder. Backend:
	// api/routes/people_folders.py.
	public sealed partial class TeachPageViewModel
	{
		// --- counts (files, not faces) ---

		private TeachStats? stats;

		public string StatsText => stats is null ? string.Empty
			: Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachStats.GetLocalizedResource(), stats.Total, stats.Sorted, stats.Unsorted, stats.NoFaces)
				+ (Utils.MediaMind.Downloads.CountIn(LibraryId) is > 0 and var coming
					? "  " + Utils.MediaMind.Counts.Format(Strings.MediaMind_DownloadingHere.GetLocalizedResource(), coming) : string.Empty);

		// "Sorted" says someone in a file is named, not that it is in its place: this line says how
		// many still lie in the folder itself and why. Hidden when none do.
		public string LooseText
		{
			get
			{
				if (stats?.Here is not { } here || here.Files - here.Home <= 0)
					return string.Empty;
				var parts = new (int Count, string Format)[]
				{
					(here.Ready, Strings.MediaMind_TeachLooseReady.GetLocalizedResource()),
					(here.Copies, Strings.MediaMind_TeachLooseCopies.GetLocalizedResource()),
					(here.ReadyElsewhere, Strings.MediaMind_TeachLooseReadyElsewhere.GetLocalizedResource()),
					(here.Confirm, Strings.MediaMind_TeachLooseConfirm.GetLocalizedResource()),
					(here.Check, Strings.MediaMind_TeachLooseCheck.GetLocalizedResource()),
					(here.NoFolder, Strings.MediaMind_TeachLooseNoFolder.GetLocalizedResource()),
					(here.GroupsWaiting, Strings.MediaMind_TeachLooseGroupsWaiting.GetLocalizedResource()),
					(here.GroupsNoFolder, Strings.MediaMind_TeachLooseGroupsNoFolder.GetLocalizedResource()),
					(here.GroupsKept, Strings.MediaMind_TeachLooseGroupsKept.GetLocalizedResource()),
					(here.AddedNoMove, Strings.MediaMind_TeachLooseAddedNoMove.GetLocalizedResource()),
					(here.Unnamed, Strings.MediaMind_TeachLooseUnnamed.GetLocalizedResource()),
					(here.NoFaces, Strings.MediaMind_TeachLooseNoFaces.GetLocalizedResource()),
					(here.Kept, Strings.MediaMind_TeachLooseKept.GetLocalizedResource()),
					(here.Ignored, Strings.MediaMind_TeachLooseIgnored.GetLocalizedResource()),
				};
				var why = string.Join(", ", parts.Where(p => p.Count > 0).Select(p => Utils.MediaMind.Counts.Format(p.Format, p.Count)));
				return Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachLoose.GetLocalizedResource(), here.Files - here.Home, why);
			}
		}

		public Visibility LooseVisibility => LooseText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private async Task LoadStatsAsync()
		{
			try
			{
				if (await ApiAsync() is { } api)
					stats = await api.Teach.StatsAsync(LibraryId, SelectedFolder?.Path);
			}
			// Counts are extra: the page works without them.
			catch (Exception)
			{
				stats = null;
			}
			MainWindow.Instance.DispatcherQueue.TryEnqueue(() =>
			{
				OnPropertyChanged(nameof(StatsText));
				OnPropertyChanged(nameof(LooseText));
				OnPropertyChanged(nameof(LooseVisibility));
			});
		}

		// --- the selected person's folder ---

		private TeachPerson? SelectedPerson
			=> SelectedFilter is { Kind: TeachFilterKind.Person, PersonId: long id } ? lastPeople.FirstOrDefault(p => p.PersonId == id) : null;

		public string PrimaryFolderText => SelectedPerson?.PrimaryLocation ?? Strings.MediaMind_TeachNoFolderYet.GetLocalizedResource();

		public double PrimaryFolderOpacity => SelectedPerson?.PrimaryLocation is null ? 0.7 : 1.0;

		// Only what is ready in the folder on screen moves; nothing comes from other folders.
		public bool CanMoveFiles => SelectedInboxPerson is { Ready: > 0, Folder: not null }
			&& !LibraryQueue.IsPending(LibraryId, MoveKey(SelectedPersonName));

		// Null: everyone's.
		private static string MoveKey(string? person)
			=> "move:" + person?.ToLowerInvariant();

		// No folder yet: one can be made here instead of picked.
		public Visibility CreateFolderVisibility => SelectedPerson is { PrimaryLocation: null } ? Visibility.Visible : Visibility.Collapsed;

		private string newFolderName = string.Empty;
		public string NewFolderName
		{
			get => newFolderName;
			set
			{
				if (SetProperty(ref newFolderName, value))
					OnPropertyChanged(nameof(CanCreateFolder));
			}
		}

		private string newFolderParent = string.Empty;
		public string NewFolderParent
		{
			get => newFolderParent;
			set
			{
				if (SetProperty(ref newFolderParent, value))
					OnPropertyChanged(nameof(NewFolderWhereText));
			}
		}

		public string NewFolderWhereText => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachNewFolderWhere.GetLocalizedResource(), newFolderParent);

		public bool CanCreateFolder => newFolderName.Trim().Length > 0 && newFolderParent.Length > 0;

		// The new folder is named after the person and goes beside other people's folders (the
		// place most of them share), else into the folder on screen.
		public void PrepareNewFolder()
		{
			if (SelectedPerson is not { } person)
				return;
			NewFolderName = person.Name;
			NewFolderParent = lastPeople
				.Select(p => p.PrimaryLocation is { Length: > 0 } l ? SystemIO.Path.GetDirectoryName(l.TrimEnd('\\')) : null)
				.OfType<string>()
				.GroupBy(p => p, StringComparer.OrdinalIgnoreCase)
				.OrderByDescending(g => g.Count())
				.Select(g => g.Key)
				.FirstOrDefault() ?? WorkingFolder;
		}

		public Task CreatePrimaryFolderAsync()
		{
			if (SelectedPerson is not { PersonId: long id } person || !CanCreateFolder)
				return Task.CompletedTask;
			var path = SystemIO.Path.Combine(newFolderParent, newFolderName.Trim());
			return RunAsync(Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityCreatingFolder.GetLocalizedResource(), person.Name), async api =>
			{
				var result = await api.Teach.SetPrimaryLocationAsync(LibraryId, id, path, create: true);
				ShowStatus(InfoBarSeverity.Success,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachFolderCreatedTitle.GetLocalizedResource(), person.Name),
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachFolderSetMessage.GetLocalizedResource(), result.PrimaryLocation));
			});
		}

		private void OnPersonBarChanged()
		{
			OnPropertyChanged(nameof(CreateFolderVisibility));
			OnPropertyChanged(nameof(PrimaryFolderText));
			OnPropertyChanged(nameof(PrimaryFolderOpacity));
			OnPropertyChanged(nameof(CanMoveFiles));
			OnPropertyChanged(nameof(MoveFilesText));
		}

		public Task SetPrimaryFolderAsync(string path)
		{
			if (SelectedPerson is not { PersonId: long id } person)
				return Task.CompletedTask;
			return RunAsync(Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivitySettingFolder.GetLocalizedResource(), person.Name), async api =>
			{
				var result = await api.Teach.SetPrimaryLocationAsync(LibraryId, id, path);
				ShowStatus(InfoBarSeverity.Success,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachFolderSetTitle.GetLocalizedResource(), person.Name),
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachFolderSetMessage.GetLocalizedResource(), result.PrimaryLocation));
			});
		}

		// --- group pictures ---

		public ObservableCollection<TeachGroupItem> Groups { get; } = [];

		public bool IsPlacingGroups => SelectedFilter?.Kind == TeachFilterKind.Groups;

		public Visibility GroupsVisibility => IsPlacingGroups ? Visibility.Visible : Visibility.Collapsed;

		// null when the list couldn't be read this time (the index busy with a sort, the engine
		// slow): the list on screen stays as it was until the next refresh reads it. Reading it as
		// empty would hide every group picture still waiting for a choice.
		private async Task<List<GroupQuestion>?> LoadGroupsAsync(MediaMindApiClient api)
		{
			try
			{
				return await api.Teach.GroupsAsync(LibraryId);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not read group pictures; keeping the list on screen");
				return null;
			}
		}

		// Answered and still being moved: left out of what a refresh reads meanwhile.
		private readonly HashSet<long> placing = [];

		private void SetGroups(IEnumerable<GroupQuestion> questions)
		{
			// The one on screen stays selected; after an answer, the next one in the list takes its place.
			var index = CurrentGroup is { } current ? Groups.IndexOf(current) : 0;
			var keepId = CurrentGroup?.Question.FileId;
			var known = Groups.ToDictionary(g => g.Question.FileId);
			var fresh = questions.Where(q => InFolder(q.Path) && !placing.Contains(q.FileId))
				.Select(q => known.TryGetValue(q.FileId, out var old) && old.Question.AbsPath == q.AbsPath ? old : new TeachGroupItem(LibraryId, q))
				.ToList();
			Groups.SyncTo(fresh, g => g.Question.FileId);
			CurrentGroup = Groups.FirstOrDefault(g => g.Question.FileId == keepId)
				?? (Groups.Count > 0 ? Groups[Math.Clamp(index, 0, Groups.Count - 1)] : null);
		}

		private void DropGroup(TeachGroupItem item)
		{
			var index = Groups.IndexOf(item);
			if (index < 0)
				return;
			if (CurrentGroup == item)
				CurrentGroup = Groups.Count > 1 ? Groups[index + 1 < Groups.Count ? index + 1 : index - 1] : null;
			Groups.Remove(item);
		}

		// choice: "person" (into `person`'s folder), "new" (a new folder called `folderName`),
		// "existing" (the folder at `folderPath`, already there) or "stay".
		public async Task PlaceGroupAsync(TeachGroupItem item, string choice, string? person, string? folderName, bool remember, string? folderPath = null)
		{
			var id = item.Question.FileId;
			if (!placing.Add(id))
				return;
			// `remember` was read for this answer; the next picture starts unticked again.
			GroupRemember = false;
			try
			{
				await RunAsync(Strings.MediaMind_ActivityPlacingGroup.GetLocalizedResource(), async api =>
				{
					var result = await api.Teach.PlaceGroupAsync(LibraryId, new GroupPlaceBody(id, choice, person, folderName, remember, folderPath));
					Utils.MediaMind.FolderPicker.Remember(result.Dest);
					var title = choice == "stay"
						? Strings.MediaMind_TeachGroupStayed.GetLocalizedResource()
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachGroupMoved.GetLocalizedResource(), result.Moved);
					ShowStatus(InfoBarSeverity.Success, title, remember
						? Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachGroupRemembered.GetLocalizedResource(), string.Join(", ", item.Question.People))
						: string.Empty);
				}, optimistic: () => DropGroup(item), queue: $"group:{id}");
			}
			finally
			{
				// A failed one comes back with the next read.
				placing.Remove(id);
				if (choice == "new")
				{
					// Lists read before this folder existed would never show it.
					foreach (var g in Groups)
						g.ResetFolders();
					_ = LoadGroupFoldersAsync(CurrentGroup);
				}
				_ = RefreshAsync();
			}
		}
	}

	public sealed partial class TeachGroupItem : ObservableObject
	{
		public GroupQuestion Question { get; }

		private readonly string libraryId;

		public string FileName => SystemIO.Path.GetFileName(Question.Path);

		public string PeopleText => string.Join(", ", Question.People);

		public string NewFolderHint => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachGroupNewHint.GetLocalizedResource(), Question.NewFolderParent);

		private BitmapImage? thumbnail;
		public BitmapImage? Thumbnail
		{
			get => thumbnail;
			private set => SetProperty(ref thumbnail, value);
		}

		private bool thumbnailRequested;

		public bool IsVideo => Question.Kind == "video";

		// Folders already where a new group folder would go, shown relative to that place ("OT4").
		// Read for the picture on screen only (EnsureFoldersAsync): listing them for every picture
		// held the whole page for over a minute on a NAS (2026-10-12).
		public IReadOnlyList<GroupExistingFolder> ExistingFolders { get; private set; } = [];

		public bool FoldersLoaded { get; private set; }

		private Task? foldersTask;

		public void ResetFolders()
		{
			foldersTask = null;
			FoldersLoaded = false;
		}

		public Task EnsureFoldersAsync()
			=> foldersTask ??= LoadFoldersAsync();

		private async Task LoadFoldersAsync()
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is not null)
				{
					var parent = Question.NewFolderParent.TrimEnd('\\', '/');
					ExistingFolders = (await engine.Api.Teach.GroupFoldersAsync(libraryId, Question.FileId)).Folders
						.Select(p => new GroupExistingFolder(
							p.StartsWith(parent + SystemIO.Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase) ? p[(parent.Length + 1)..] : p, p))
						.ToList();
				}
			}
			// Offline drive, or answered meanwhile: a new folder can still be typed.
			catch (Exception)
			{
			}
			FoldersLoaded = true;
		}

		// A copy WinUI can bind: an IReadOnlyList from JSON as ItemsSource threw ArgumentException
		// (0x80070057) the moment the Group pictures list drew its first row (2026-09-27).
		public ObservableCollection<GroupFolderOption> Folders { get; }

		public TeachGroupItem(string libraryId, GroupQuestion question)
		{
			this.libraryId = libraryId;
			Question = question;
			Folders = new(question.Folders);
		}

		public async void EnsureThumbnail()
		{
			if (thumbnailRequested)
				return;
			thumbnailRequested = true;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is not null)
					Thumbnail = await (await engine.Api.Teach.FileThumbnailAsync(libraryId, Question.Path, 192)).ToBitmapAsync();
			}
			// A picture that can't be decoded still gets its row and choices.
			catch (Exception)
			{
			}
		}
	}
}
