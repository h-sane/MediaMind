// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// MediaMind: the in-page person pop-up on the People page (docs/PEOPLE_TAB_V3_DESIGN.md).
	// One person: their face, an editable name and tags, and every file they are in: the ones in
	// their own folder and the ones anywhere else their face was found (group pictures, a wedding
	// folder). Several people picked together: the files with any of them, or with all of them in
	// the same picture. An Export button zips what is shown. Opening it never navigates, so the
	// People page underneath (scroll, mode, filters) stays exactly as it was. The Folders view
	// opens it for a folder too: the files right in it, or everything below it.
	public sealed partial class PersonDetailViewModel : ObservableObject, IDisposable
	{
		private static readonly string[] SingleParts = ["all", "home", "elsewhere"];

		private int load;
		private string? exportJob;
		private IReadOnlyList<string> savedTags;

		// The person of a one-person pop-up; null for several people or a folder.
		public PeopleTileViewModel? Tile { get; }

		// Everyone shown; one for a person's own pop-up, none for a folder.
		public IReadOnlyList<PeopleTileViewModel> People { get; }

		// The folder shown, when the Folders view opened it.
		public string? Folder { get; }

		public bool IsFolder => Folder is not null;

		public bool IsGroup => !IsFolder && People.Count > 1;

		private bool IsSingle => Tile is not null;

		public Visibility SingleVisibility => IsSingle ? Visibility.Visible : Visibility.Collapsed;

		public Visibility GroupVisibility => IsSingle ? Visibility.Collapsed : Visibility.Visible;

		private ObservableCollection<PersonMediaThumbViewModel> items = [];
		public ObservableCollection<PersonMediaThumbViewModel> Items
		{
			get => items;
			private set => SetProperty(ref items, value);
		}

		public string Path => Tile?.Address ?? Folder ?? string.Empty;

		// Everyone in the picked photo.
		public FileFacesViewModel FileFaces { get; } = new() { Suggests = true };

		// The names shown on top of a group: "Nettle, Jasper and 3 more".
		public string GroupTitle { get; }

		// The choices above the files: All / In their folder / Elsewhere for one person,
		// with any of them / all of them together for several.
		public IReadOnlyList<string> PartChoices { get; }

		private int partIndex;
		public int PartIndex
		{
			get => partIndex;
			set
			{
				if (value < 0 || !SetProperty(ref partIndex, value))
					return;
				_ = LoadAsync();
			}
		}

		private string Part => IsSingle ? SingleParts[Math.Clamp(PartIndex, 0, SingleParts.Length - 1)] : "all";

		private bool Together => IsGroup && PartIndex == 1;

		// A folder: everything below it (the second choice), or only the files right in it.
		private bool Below => IsFolder && PartIndex == 1;

		private IReadOnlyList<string> Ids => People.Select(p => p.Entry.Id).ToList();

		private PersonMediaThumbViewModel? checking;

		public Visibility CheckVisibility => checking is null ? Visibility.Collapsed : Visibility.Visible;

		// Opens with this person's face picked, so "Not them" is one click.
		public async Task CheckAsync(PersonMediaThumbViewModel? thumb)
		{
			checking = thumb;
			OnPropertyChanged(nameof(CheckVisibility));
			if (thumb is null)
				FileFaces.Clear();
			else if (thumb.FaceId is long id)
			{
				await FileFaces.LoadAsync(thumb.LibraryId, id);
				if (checking == thumb)
					FileFaces.Select(FileFaces.Faces.FirstOrDefault(f => f.IsAsked));
			}
			else
			{
				await FileFaces.LoadByPathAsync(thumb.AbsPath);
				if (checking == thumb)
					FileFaces.Select(FileFaces.Faces.FirstOrDefault(f => f.Face.Name is { } n && People.Any(p => string.Equals(p.Entry.Name, n, StringComparison.CurrentCultureIgnoreCase))));
			}
		}

		// A face put right can take a file out of what is shown (or into it): the list is read
		// again and only the files that left are taken out, so the grid keeps its place.
		public void AfterCorrection(FaceCorrection correction)
			=> _ = LoadAsync(keepPlace: true);

		private string name;
		public string Name
		{
			get => name;
			set => SetProperty(ref name, value);
		}

		private string tagsText;
		public string TagsText
		{
			get => tagsText;
			set => SetProperty(ref tagsText, value);
		}

		// Tags the folders give, shown beside the person's own: "From folders: orbit, bands".
		public string FolderTagsText { get; }

		public Visibility FolderTagsVisibility => IsSingle && FolderTagsText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string? Home => Tile?.Entry.Home ?? Folder;

		public Visibility HomeVisibility => Home is null ? Visibility.Collapsed : Visibility.Visible;

		private bool isLoading = true;
		public bool IsLoading
		{
			get => isLoading;
			private set
			{
				if (SetProperty(ref isLoading, value))
					OnPropertyChanged(nameof(LoadingVisibility));
			}
		}

		public Visibility LoadingVisibility => IsLoading ? Visibility.Visible : Visibility.Collapsed;

		private string? errorText;
		public string? ErrorText
		{
			get => errorText;
			private set
			{
				if (SetProperty(ref errorText, value))
					OnPropertyChanged(nameof(ErrorVisibility));
			}
		}

		public Visibility ErrorVisibility => ErrorText is null ? Visibility.Collapsed : Visibility.Visible;

		private string countText = string.Empty;
		public string CountText
		{
			get => countText;
			private set => SetProperty(ref countText, value);
		}

		private string exportText = string.Empty;
		public string ExportText
		{
			get => exportText;
			private set
			{
				if (SetProperty(ref exportText, value))
					OnPropertyChanged(nameof(ExportTextVisibility));
			}
		}

		public Visibility ExportTextVisibility => ExportText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private bool canExport;
		public bool CanExport
		{
			get => canExport;
			private set => SetProperty(ref canExport, value);
		}

		// Where the last zip went, for "Show it".
		public string? ExportedZip { get; private set; }

		public Visibility ShowZipVisibility => ExportedZip is null ? Visibility.Collapsed : Visibility.Visible;

		public PersonDetailViewModel(PeopleTileViewModel tile)
			: this(new[] { tile })
		{
		}

		public PersonDetailViewModel(IReadOnlyList<PeopleTileViewModel> people)
		{
			People = people;
			Tile = people.Count == 1 ? people[0] : null;
			name = Tile?.Entry.Name ?? string.Empty;
			savedTags = Tile?.Entry.Tags ?? [];
			tagsText = string.Join(", ", savedTags);
			FolderTagsText = Tile?.Entry.FolderTags is { Count: > 0 } folderTags
				? Utils.MediaMind.Counts.Format("MediaMind_PersonFolderTags".GetLocalizedResource(), string.Join(", ", folderTags))
				: string.Empty;

			var names = people.Select(p => p.Text).ToList();
			GroupTitle = names.Count <= 3
				? string.Join(", ", names)
				: Utils.MediaMind.Counts.Format("MediaMind_PeopleGroupTitle".GetLocalizedResource(), string.Join(", ", names.Take(3)), names.Count - 3);

			PartChoices = Tile?.Entry is { } entry
				? new[]
				{
					PartLabel("MediaMind_PeoplePartAll", entry.Files ?? entry.MediaCount),
					PartLabel("MediaMind_PeoplePartHome", entry.HomeFiles),
					PartLabel("MediaMind_PeoplePartElsewhere", entry.ElsewhereFiles),
				}
				: new[]
				{
					"MediaMind_PeoplePartAny".GetLocalizedResource(),
					"MediaMind_PeoplePartTogether".GetLocalizedResource(),
				};

			Start();
		}

		// A folder from the Folders view: below true opens on everything below it.
		public PersonDetailViewModel(string folder, string folderName, bool below)
		{
			People = [];
			Folder = folder;
			name = folderName;
			savedTags = [];
			tagsText = string.Empty;
			FolderTagsText = string.Empty;
			GroupTitle = folderName;
			PartChoices = new[]
			{
				"MediaMind_FolderPartHere".GetLocalizedResource(),
				"MediaMind_FolderPartBelow".GetLocalizedResource(),
			};
			partIndex = below ? 1 : 0;
			Start();
		}

		private void Start()
		{
			FileFaces.Corrected += AfterCorrection;
			Ioc.Default.GetRequiredService<IMediaMindEngineService>().JobUpdated += Engine_JobUpdated;
			_ = LoadAsync();
		}

		private static string PartLabel(string key, int? count)
			=> count is int n
				? Utils.MediaMind.Counts.Format("MediaMind_PeoplePartCount".GetLocalizedResource(), key.GetLocalizedResource(), n)
				: key.GetLocalizedResource();

		private async Task LoadAsync(bool keepPlace = false)
		{
			var mine = Interlocked.Increment(ref load);
			if (!keepPlace)
				await OnUiAsync(() => IsLoading = true);
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
				{
					Fail();
					return;
				}

				List<PersonMediaThumbViewModel> thumbs;
				var result = Folder is { } folder
					? await engine.Api.PeopleView.FolderFilesAsync(folder, Below)
					: await engine.Api.PeopleView.FilesAsync(Ids, Part, Together);
				if (result.Ready)
					thumbs = FromRows(result);
				else if (Tile is { } tile)
					thumbs = await FromLibrariesAsync(engine.Api, tile); // not on the one index yet: the old per-library list
				else
				{
					Fail();
					return;
				}

				if (mine != load)
					return; // a newer choice is already on its way

				await OnUiAsync(() =>
				{
					if (keepPlace)
					{
						var still = thumbs.Select(t => t.AbsPath).ToHashSet(StringComparer.OrdinalIgnoreCase);
						foreach (var gone in Items.Where(t => !still.Contains(t.AbsPath)).ToList())
							Items.Remove(gone);
					}
					else
					{
						// One new list, not thousands of adds: the grid draws once.
						Items = new ObservableCollection<PersonMediaThumbViewModel>(thumbs);
						checking = null;
						OnPropertyChanged(nameof(CheckVisibility));
					}

					CountText = Utils.MediaMind.Counts.Format("MediaMind_PersonDetailCount".GetLocalizedResource(), Items.Count);
					CanExport = result.Ready && Items.Count > 0;
					ErrorText = null;
					IsLoading = false;
				});
			}
			// Cause and effect: a failed load says so in the pop-up instead of showing an empty grid.
			catch (Exception)
			{
				if (mine == load)
					Fail();
			}
		}

		// The engine sends each file as [id, folder index, name, kind, size, mtime] with the
		// folders listed once, so thousands of files cost one short answer.
		private static List<PersonMediaThumbViewModel> FromRows(PeopleFilesResult result)
		{
			var dirs = result.Dirs ?? [];
			var thumbs = new List<PersonMediaThumbViewModel>(result.Files?.Count ?? 0);
			foreach (var row in result.Files ?? [])
			{
				if (row.Count < 4)
					continue;
				var dir = row[1].GetInt32();
				if (dir < 0 || dir >= dirs.Count)
					continue;
				var path = System.IO.Path.Combine(dirs[dir], row[2].GetString() ?? string.Empty);
				thumbs.Add(new PersonMediaThumbViewModel(path, row[3].GetString() ?? string.Empty));
			}
			return thumbs;
		}

		// A linked identity spans libraries; show every member's photos, once each.
		private static async Task<List<PersonMediaThumbViewModel>> FromLibrariesAsync(MediaMindApiClient api, PeopleTileViewModel tile)
		{
			var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
			var thumbs = new List<PersonMediaThumbViewModel>();
			foreach (var member in tile.Entry.Members)
			{
				var media = await api.Persons.MediaAsync(member.LibraryId, member.LocalPersonId);
				foreach (var item in media)
					if (seen.Add(item.AbsPath))
						thumbs.Add(new PersonMediaThumbViewModel(item, member.LibraryId));
			}
			return thumbs;
		}

		private void Fail()
			=> _ = OnUiAsync(() =>
			{
				ErrorText = "MediaMind_PeopleActionFailed".GetLocalizedResource();
				IsLoading = false;
			});

		private static Task OnUiAsync(Action action)
			=> MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(action);

		// Commits the header name box (Enter / clicking away). Renames every library's
		// person the identity is made of, so a linked identity stays one name.
		public async Task<bool> RenameAsync(string newName)
		{
			newName = newName.Trim();
			if (Tile is not { } tile || string.IsNullOrEmpty(newName) || newName == (tile.Entry.Name ?? string.Empty))
				return false;

			ErrorText = null;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
				{
					ErrorText = "MediaMind_NameSaveFailed".GetLocalizedResource();
					return false;
				}

				foreach (var member in tile.Entry.Members)
					await engine.Api.Persons.RenameAsync(member.LibraryId, member.LocalPersonId, newName);

				Name = newName;
				return true;
			}
			catch (Exception)
			{
				ErrorText = "MediaMind_NameSaveFailed".GetLocalizedResource();
				return false;
			}
		}

		// Commits the tags box: "family, friends". Returns true when they changed, so the page
		// can read the list again (search and the tag row use them).
		public async Task<bool> SaveTagsAsync(string text)
		{
			var tags = text.Split([',', ';'], StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
				.Distinct(StringComparer.CurrentCultureIgnoreCase)
				.ToList();
			if (Tile is not { } tile || tags.SequenceEqual(savedTags, StringComparer.CurrentCulture))
				return false;

			ErrorText = null;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
				{
					ErrorText = "MediaMind_PeopleActionFailed".GetLocalizedResource();
					return false;
				}

				var saved = await engine.Api.PeopleView.SetTagsAsync(tile.Entry.Id, tags);
				savedTags = saved.Tags ?? tags;
				TagsText = string.Join(", ", savedTags);
				return true;
			}
			catch (Exception)
			{
				ErrorText = "MediaMind_PeopleActionFailed".GetLocalizedResource();
				return false;
			}
		}

		// "Nettle.zip", "Nettle + Jasper (together).zip": never over a file that is already there.
		public string ZipPathIn(string folder)
		{
			var names = Folder is not null ? Name : string.Join(" + ", People.Select(p => p.Text));
			if (Folder is null && names.Length > 60)
				names = Utils.MediaMind.Counts.Format("MediaMind_PeopleZipMany".GetLocalizedResource(), People[0].Text, People.Count - 1);
			var suffix = Below ? " (" + "MediaMind_FolderZipBelow".GetLocalizedResource() + ")"
				: Together ? " (" + "MediaMind_PeopleZipTogether".GetLocalizedResource() + ")"
				: Part == "home" ? " (" + "MediaMind_PeopleZipHome".GetLocalizedResource() + ")"
				: Part == "elsewhere" ? " (" + "MediaMind_PeopleZipElsewhere".GetLocalizedResource() + ")"
				: string.Empty;
			var stem = new string((names + suffix).Select(c => System.IO.Path.GetInvalidFileNameChars().Contains(c) ? '_' : c).ToArray()).Trim();
			var path = System.IO.Path.Combine(folder, stem + ".zip");
			for (var n = 2; System.IO.File.Exists(path) || System.IO.File.Exists(path + ".part"); n++)
				path = System.IO.Path.Combine(folder, $"{stem} ({n}).zip");
			return path;
		}

		// Zips what is shown into that folder, as a job the engine runs (it shows in Activity too).
		public async Task ExportAsync(string folder)
		{
			if (!CanExport)
				return;
			var zip = ZipPathIn(folder);
			CanExport = false;
			ExportedZip = null;
			OnPropertyChanged(nameof(ShowZipVisibility));
			ExportText = Utils.MediaMind.Counts.Format("MediaMind_PeopleExporting".GetLocalizedResource(), System.IO.Path.GetFileName(zip));
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					throw new InvalidOperationException();
				var job = Folder is { } exportFolder
					? await engine.Api.PeopleView.ExportFolderAsync(exportFolder, Below, zip)
					: await engine.Api.PeopleView.ExportAsync(Ids, Part, Together, zip);
				exportJob = job.Id;
				if (job.State is "succeeded" or "failed" or "cancelled")
					Finished(job);
			}
			catch (Exception)
			{
				exportJob = null;
				ExportText = "MediaMind_PeopleExportFailed".GetLocalizedResource();
				CanExport = Items.Count > 0;
			}
		}

		private void Engine_JobUpdated(object? sender, JobSnapshot job)
		{
			if (exportJob is null || job.Id != exportJob)
				return;
			if (job.State is "succeeded" or "failed" or "cancelled")
				_ = OnUiAsync(() => Finished(job));
			else if (job.Total > 0)
				_ = OnUiAsync(() => ExportText = Utils.MediaMind.Counts.Format("MediaMind_PeopleExportProgress".GetLocalizedResource(), job.Done, job.Total));
		}

		private void Finished(JobSnapshot job)
		{
			if (exportJob != job.Id)
				return;
			exportJob = null;
			CanExport = Items.Count > 0;
			if (job.State != "succeeded")
			{
				ExportText = "MediaMind_PeopleExportFailed".GetLocalizedResource();
				return;
			}

			ExportedZip = ResultText(job, "zip");
			OnPropertyChanged(nameof(ShowZipVisibility));
			var files = ResultNumber(job, "files");
			var skipped = ResultNumber(job, "skipped");
			ExportText = skipped > 0
				? Utils.MediaMind.Counts.Format("MediaMind_PeopleExportedSkipped".GetLocalizedResource(), files, System.IO.Path.GetFileName(ExportedZip ?? string.Empty), skipped)
				: Utils.MediaMind.Counts.Format("MediaMind_PeopleExported".GetLocalizedResource(), files, System.IO.Path.GetFileName(ExportedZip ?? string.Empty));
		}

		private static string? ResultText(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var v)
				&& v is System.Text.Json.JsonElement { ValueKind: System.Text.Json.JsonValueKind.String } e
				? e.GetString()
				: null;

		private static long ResultNumber(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var v)
				&& v is System.Text.Json.JsonElement { ValueKind: System.Text.Json.JsonValueKind.Number } e
				? e.GetInt64()
				: 0;

		public void Dispose()
		{
			FileFaces.Corrected -= AfterCorrection;
			Ioc.Default.GetRequiredService<IMediaMindEngineService>().JobUpdated -= Engine_JobUpdated;
		}
	}

	// One photo in the person pop-up. The bitmap is created when the virtualizing
	// grid first binds the tile; videos show the person's face crop instead.
	public sealed partial class PersonMediaThumbViewModel : ObservableObject
	{
		private static readonly SemaphoreSlim faceGate = new(4);

		private static readonly SemaphoreSlim videoGate = new(4);

		private readonly string libraryId;
		private bool noPreview;

		public string AbsPath { get; }

		public string LibraryId => libraryId;

		public long? FaceId { get; }

		public bool IsVideo { get; }

		public string FileName => System.IO.Path.GetFileName(AbsPath);

		public Visibility VideoBadgeVisibility => IsVideo ? Visibility.Visible : Visibility.Collapsed;

		// A video with no frame to show (the drive is away, or the scan could not read it).
		public Visibility NoPreviewVisibility => noPreview ? Visibility.Visible : Visibility.Collapsed;

		private bool requested;
		private BitmapImage? image;
		public BitmapImage? Image
		{
			get
			{
				if (!requested)
				{
					requested = true;
					if (!IsVideo)
						image = new BitmapImage { DecodePixelWidth = 240, UriSource = Utils.MediaMind.MediaMindPaths.FileUri(AbsPath) };
					else if (FaceId is not null)
						_ = LoadFaceAsync();
					else
						_ = LoadFrameAsync();
				}

				return image;
			}
			private set => SetProperty(ref image, value);
		}

		public PersonMediaThumbViewModel(PersonMediaItem item, string libraryId)
		{
			AbsPath = item.AbsPath;
			FaceId = item.FaceId;
			IsVideo = item.Kind == "video";
			noPreview = IsVideo && item.FaceId is null;
			this.libraryId = libraryId;
		}

		// A file from the one index's list: no face of its own, so a video shows a frame.
		public PersonMediaThumbViewModel(string absPath, string kind)
		{
			AbsPath = absPath;
			IsVideo = kind == "video";
			libraryId = string.Empty;
		}

		private async Task LoadFrameAsync()
		{
			await videoGate.WaitAsync();
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;

				var bitmap = await (await engine.Api.Fs.ThumbnailAsync(AbsPath, 240)).ToBitmapAsync();
				if (bitmap is not null)
					await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => Image = bitmap);
				else
					await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => ShowNoPreview());
			}
			// The drive is away or the video cannot be read: the film icon says so.
			catch (Exception)
			{
				await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => ShowNoPreview());
			}
			finally
			{
				videoGate.Release();
			}
		}

		private void ShowNoPreview()
		{
			noPreview = true;
			OnPropertyChanged(nameof(NoPreviewVisibility));
		}

		private async Task LoadFaceAsync()
		{
			if (FaceId is not { } faceId)
				return;

			await faceGate.WaitAsync();
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;

				var bitmap = await (await engine.Api.Persons.FaceThumbnailAsync(libraryId, faceId, 240)).ToBitmapAsync();
				if (bitmap is not null)
					await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => Image = bitmap);
			}
			// Best-effort: the tile keeps its empty backdrop.
			catch (Exception)
			{
			}
			finally
			{
				faceGate.Release();
			}
		}
	}
}
