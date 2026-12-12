// Copyright (c) Files Community
// Licensed under the MIT License.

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
			: Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachStats.GetLocalizedResource(), stats.Total, stats.Sorted, stats.Unsorted, stats.NoFaces);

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
			MainWindow.Instance.DispatcherQueue.TryEnqueue(() => OnPropertyChanged(nameof(StatsText)));
		}

		// --- the selected person's folder ---

		private TeachPerson? SelectedPerson
			=> SelectedFilter is { Kind: TeachFilterKind.Person, PersonId: long id } ? lastPeople.FirstOrDefault(p => p.PersonId == id) : null;

		public string PrimaryFolderText => SelectedPerson?.PrimaryLocation ?? Strings.MediaMind_TeachNoFolderYet.GetLocalizedResource();

		public double PrimaryFolderOpacity => SelectedPerson?.PrimaryLocation is null ? 0.7 : 1.0;

		public bool CanMoveFiles => (IsInbox
			? SelectedInboxPerson is { Ready: > 0, Folder: not null }
			: SelectedPerson?.PrimaryLocation is not null)
			&& !LibraryQueue.IsPending(LibraryId, MoveKey(SelectedPersonName));

		// Null: everyone's.
		private static string MoveKey(string? person)
			=> "move:" + person?.ToLowerInvariant();

		// People whose plan is being worked out; a second click on the same one is the only one ignored.
		private readonly HashSet<long> planning = [];

		private void OnPersonBarChanged()
		{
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

		// What Move files would do, for the confirm dialog; null (with the reason shown) if it can't
		// or the user cancelled. Reading every scanned folder can take a minute on a network drive,
		// so it runs as a job and the card names the folder being read.
		public async Task<PersonMovePlan?> GetMovePlanAsync()
		{
			if (SelectedPerson is not { PersonId: long id } person || await ApiAsync() is not { } api || !planning.Add(id))
				return null;
			Working(1);
			BeginActivity(Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityPlanning.GetLocalizedResource(), person.Name));
			try
			{
				var job = await FollowJobAsync(api, await api.Teach.StartMovePlanAsync(LibraryId, id), cancelable: true);
				if (job.State == "cancelled")
					return null;
				if (job.State != "succeeded" || ResultAs(job, MediaMindJsonContext.Default.PersonMovePlan) is not { } plan)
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
				planning.Remove(id);
				Working(-1);
				EndActivity();
			}
		}

		// Starts the move and follows it to the end, so the result shows here and the page reloads.
		public Task MoveFilesAsync(long personId, PersonMovePlan plan)
			=> RunAsync(Utils.MediaMind.Counts.Format(Strings.MediaMind_ActivityMoving.GetLocalizedResource(), plan.Name), async api =>
			{
				// A cancelled move stops between two files; what moved so far stays moved (and undoable).
				var job = await FollowJobAsync(api, await StartWhenFreeAsync(() => api.Teach.MoveAsync(LibraryId, personId, plan.PlanHash)), cancelable: true);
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
				CopiesIn(job);
				Utils.MediaMind.FolderPicker.Remember(plan.PrimaryLocation);
				var waiting = plan.GroupsWaiting > 0
					? " " + Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachGroupsWaiting.GetLocalizedResource(), plan.GroupsWaiting)
					: string.Empty;
				ShowStatus(moved == plan.Moves ? InfoBarSeverity.Success : InfoBarSeverity.Warning,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachMovedTitle.GetLocalizedResource(), moved, plan.Moves, plan.Name),
					Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachMovedMessage.GetLocalizedResource(), plan.PrimaryLocation) + waiting);
				_ = App.PeopleManager.RefreshAsync();
			}, queue: MoveKey(plan.Name));

		// --- group pictures ---

		public ObservableCollection<TeachGroupItem> Groups { get; } = [];

		public bool IsPlacingGroups => SelectedFilter?.Kind == TeachFilterKind.Groups;

		public Visibility GroupsVisibility => IsPlacingGroups ? Visibility.Visible : Visibility.Collapsed;

		private async Task<List<GroupQuestion>> LoadGroupsAsync(MediaMindApiClient api)
		{
			try
			{
				return await api.Teach.GroupsAsync(LibraryId);
			}
			// Nobody has a folder yet, or the drive is offline: nothing to place.
			catch (Exception)
			{
				return [];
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
