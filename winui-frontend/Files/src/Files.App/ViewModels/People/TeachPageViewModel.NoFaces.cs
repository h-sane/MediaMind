// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// "No faces found": the pictures and videos in which the scan found no face. The counts line
	// said "6 with no faces" with nowhere to see them (2026-09-27). Same one-at-a-time layout as
	// Group pictures: the list, the file itself (zoom, videos play), and what to do with it.
	public sealed partial class TeachPageViewModel
	{
		public ObservableCollection<TeachNoFaceItem> NoFaceFiles { get; } = [];

		public bool IsShowingNoFaces => SelectedFilter?.Kind == TeachFilterKind.NoFaces;

		public Visibility NoFacesVisibility => IsShowingNoFaces ? Visibility.Visible : Visibility.Collapsed;

		private async Task<List<NoFaceFile>> LoadNoFacesAsync(MediaMindApiClient api)
		{
			try
			{
				var files = await api.Teach.NoFacesAsync(LibraryId, SelectedFolder?.Path);
				try
				{
					peopleFolders = files.Count > 0 ? await api.Teach.NoFaceFoldersAsync(LibraryId) : [];
				}
				// Without them, Move to a folder… still works.
				catch (Exception)
				{
					peopleFolders = [];
				}
				return files;
			}
			// The page works without it: the tab just doesn't show.
			catch (Exception)
			{
				return [];
			}
		}

		private List<GroupFolderOption> peopleFolders = [];

		// The people's folders in this library, one click each; not the one the file is already in.
		public ObservableCollection<GroupFolderOption> NoFaceFolders { get; } = [];

		public Visibility NoFaceFoldersVisibility => NoFaceFolders.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		private void FillNoFaceFolders()
		{
			NoFaceFolders.Clear();
			if (CurrentNoFace is { } item)
				foreach (var f in peopleFolders.Where(f => !string.Equals(f.Name, item.File.FolderPerson, StringComparison.OrdinalIgnoreCase)))
					NoFaceFolders.Add(f);
			OnPropertyChanged(nameof(NoFaceFoldersVisibility));
		}

		// Answered and still being moved: left out of what a refresh reads meanwhile.
		private readonly HashSet<long> movingNoFaces = [];

		private void SetNoFaces(IEnumerable<NoFaceFile> files)
		{
			var index = CurrentNoFace is { } current ? NoFaceFiles.IndexOf(current) : 0;
			var keepId = CurrentNoFace?.File.FileId;
			var known = allNoFaces.ToDictionary(f => f.File.FileId);
			allNoFaces = files.Where(f => InFolder(f.Path) && !movingNoFaces.Contains(f.FileId))
				.Select(f => known.TryGetValue(f.FileId, out var old) && old.File == f ? old : new TeachNoFaceItem(LibraryId, f))
				.ToList();
			PickNoFaceSection();
			NoFaceFiles.SyncTo(allNoFaces.Where(f => f.File.Scanned != ShowingNotScanned).ToList(), f => f.File.FileId);
			RaiseNoFaceSections();
			CurrentNoFace = NoFaceFiles.FirstOrDefault(f => f.File.FileId == keepId)
				?? (NoFaceFiles.Count > 0 ? NoFaceFiles[Math.Clamp(index, 0, NoFaceFiles.Count - 1)] : null);
		}

		private TeachNoFaceItem? currentNoFace;
		public TeachNoFaceItem? CurrentNoFace
		{
			get => currentNoFace;
			set
			{
				if (!SetProperty(ref currentNoFace, value))
					return;
				noFaceVideoFailed = false;
				selectedNoFaces = value is null ? [] : [value];
				RaiseNoFaceSelection();
				OnPropertyChanged(nameof(NoFaceAnswerVisibility));
				OnPropertyChanged(nameof(NoFaceAddLabel));
				OnPropertyChanged(nameof(NoFaceAddVisibility));
				OnPropertyChanged(nameof(NoFaceAddAllLabel));
				OnPropertyChanged(nameof(NoFaceAddAllVisibility));
				FillNoFaceFolders();
				RaiseNoFaceMedia();
				_ = LoadNoFacePreviewAsync(value);
			}
		}

		public string NoFaceFileName => CurrentNoFace?.FileName ?? string.Empty;

		// In someone's folder: adding it to them is the likely answer, so it comes first.
		public string NoFaceAddLabel => CurrentNoFace?.File.FolderPerson is { } name
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceAddTo.GetLocalizedResource(), name)
			: string.Empty;

		public Visibility NoFaceAddVisibility => CurrentNoFace?.File.FolderPerson is null ? Visibility.Collapsed : Visibility.Visible;

		private List<TeachNoFaceItem> NoFacesOfSamePerson()
			=> CurrentNoFace?.File.FolderPerson is { } name
				? NoFaceFiles.Where(f => string.Equals(f.File.FolderPerson, name, StringComparison.OrdinalIgnoreCase)).ToList()
				: [];

		public string NoFaceAddAllLabel => CurrentNoFace?.File.FolderPerson is { } name
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceAddAllTo.GetLocalizedResource(), NoFacesOfSamePerson().Count, name)
			: string.Empty;

		public Visibility NoFaceAddAllVisibility => NoFacesOfSamePerson().Count > 1 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility NoFaceAnswerVisibility => CurrentNoFace is null ? Visibility.Collapsed : Visibility.Visible;

		public bool NoFaceIsVideo => CurrentNoFace?.IsVideo == true;

		private bool noFaceVideoFailed;

		public Visibility NoFacePlayerVisibility => NoFaceIsVideo && !noFaceVideoFailed ? Visibility.Visible : Visibility.Collapsed;

		public Visibility NoFaceImageVisibility => NoFaceIsVideo && !noFaceVideoFailed ? Visibility.Collapsed : Visibility.Visible;

		private BitmapImage? noFacePreview;
		public BitmapImage? NoFacePreview
		{
			get => noFacePreview;
			private set => SetProperty(ref noFacePreview, value);
		}

		private bool noFacePreviewLoading;
		public bool NoFacePreviewLoading
		{
			get => noFacePreviewLoading;
			private set => SetProperty(ref noFacePreviewLoading, value);
		}

		private void RaiseNoFaceMedia()
		{
			OnPropertyChanged(nameof(NoFaceIsVideo));
			OnPropertyChanged(nameof(NoFacePlayerVisibility));
			OnPropertyChanged(nameof(NoFaceImageVisibility));
		}

		public void ReportNoFaceVideoFailed()
		{
			if (noFaceVideoFailed || CurrentNoFace is not { IsVideo: true } item)
				return;
			noFaceVideoFailed = true;
			RaiseNoFaceMedia();
			_ = LoadNoFacePreviewAsync(item);
		}

		public void ReportNoFaceVideo(bool loading)
			=> NoFacePreviewLoading = loading;

		// A picture is shown whole, from the file; a video's still (when it can't play) and a file
		// Windows can't decode come from the engine's large thumbnail.
		private async Task LoadNoFacePreviewAsync(TeachNoFaceItem? item)
		{
			NoFacePreview = null;
			if (item is null || item.IsVideo && !noFaceVideoFailed)
			{
				NoFacePreviewLoading = item is not null;
				return;
			}
			NoFacePreviewLoading = true;
			BitmapImage? bitmap = null;
			try
			{
				if (!item.IsVideo)
					bitmap = await (await Task.Run(() => SystemIO.File.ReadAllBytesAsync(item.File.AbsPath))).ToBitmapAsync();
			}
			// Offline drive, or a format Windows can't decode: the thumbnail below.
			catch (Exception)
			{
			}
			try
			{
				if (bitmap is null && await ApiAsync() is { } api)
					bitmap = await (await api.Teach.FileThumbnailAsync(LibraryId, item.File.Path, 1024)).ToBitmapAsync();
			}
			catch (Exception)
			{
			}
			if (CurrentNoFace != item)
				return;
			NoFacePreview = bitmap;
			NoFacePreviewLoading = false;
		}

		public void SelectNextNoFace(int step)
		{
			if (NoFaceFiles.Count == 0)
				return;
			var index = CurrentNoFace is { } current ? NoFaceFiles.IndexOf(current) : -1;
			CurrentNoFace = NoFaceFiles[Math.Clamp(index + step, 0, NoFaceFiles.Count - 1)];
		}

		public Task KeepNoFaceAsync() => AnswerNoFacesAsync(SelectedNoFaces.ToList(), null);

		public Task AddNoFaceToPersonAsync(bool all)
			=> CurrentNoFace?.File.FolderPerson is { } name
				? AnswerNoFacesAsync(all ? NoFacesOfSamePerson() : [CurrentNoFace], name)
				: Task.CompletedTask;

		// Nothing on disk changes: the list answers at once and the engine is told behind, so the
		// file isn't asked about again.
		private async Task AnswerNoFacesAsync(List<TeachNoFaceItem> items, string? person)
		{
			if (items.Count == 0)
				return;
			await RunAsync(Strings.MediaMind_ActivityLoading.GetLocalizedResource(), async api =>
			{
				await api.Teach.AnswerNoFacesAsync(LibraryId, new NoFaceAnswerBody(items.Select(i => i.File.Path).ToList(), person));
				if (person is not null)
					ShowStatus(InfoBarSeverity.Success,
						Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceAddedTitle.GetLocalizedResource(), items.Count, person), string.Empty);
			}, optimistic: () => DropNoFaces(items));
		}

		// Answered files leave the list and the next one shows.
		private void DropNoFaces(List<TeachNoFaceItem> items)
		{
			var index = CurrentNoFace is { } current ? NoFaceFiles.IndexOf(current) : 0;
			foreach (var item in items)
			{
				NoFaceFiles.Remove(item);
				allNoFaces.Remove(item);
			}
			CurrentNoFace = NoFaceFiles.Count > 0 ? NoFaceFiles[Math.Clamp(index, 0, NoFaceFiles.Count - 1)] : null;
			RaiseNoFaceSections();
			Filters.FirstOrDefault(f => f.Kind == TeachFilterKind.NoFaces)?.SetNoFaceCount(allNoFaces.Count);
		}

		// Into a folder the user picked; the engine moves it copy-then-delete, never overwriting.
		// Where it lands answers it: in someone's folder it is added to them, anywhere else kept, so it
		// isn't asked about again once the watcher indexes it there. `person` names a person's folder.
		public async Task MoveNoFacesAsync(IReadOnlyList<TeachNoFaceItem> picked, string folder, string? person = null)
		{
			var items = picked.Where(i => movingNoFaces.Add(i.File.FileId)).ToList();
			if (items.Count == 0)
				return;
			// "photo.jpg", or "12 files".
			var what = items.Count == 1
				? items[0].FileName
				: Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceFileCount.GetLocalizedResource(), items.Count);
			try
			{
				await RunAsync(Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceMoving.GetLocalizedResource(), what), async api =>
				{
					var report = await api.FsOps.MoveAsync(items.Select(i => i.File.AbsPath).ToList(), folder);
					var landed = report.Entries.Select(e => e.Destination).Where(d => !string.IsNullOrEmpty(d)).ToList();
					if (landed.Count > 0)
						await api.Teach.NoFacesMovedAsync(LibraryId, new NoFaceMovedBody(landed));
					// Their old places leave the index now, also when some could not be moved; the watcher
					// indexes the new ones.
					await api.Teach.ForgetMissingAsync(LibraryId, items.Select(i => i.File.AbsPath).ToList());
					if (!report.Ok)
						throw new InvalidOperationException(report.Entries.FirstOrDefault(e => !string.IsNullOrEmpty(e.Error))?.Error ?? string.Empty);
					ShowStatus(InfoBarSeverity.Success, person is null
						? Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceMovedTitle.GetLocalizedResource(), what)
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceMovedToTitle.GetLocalizedResource(), what, person),
						Utils.MediaMind.MediaMindPaths.OnMappedDrive(folder));
				}, optimistic: () => DropNoFaces(items), queue: $"nofaces:{items[0].File.FileId}");
			}
			finally
			{
				foreach (var item in items)
					movingNoFaces.Remove(item.File.FileId);
				_ = RefreshAsync();
			}
		}

		// After the page deleted it (Recycle Bin where the drive has one): the counts and list follow.
		public Task AfterNoFacesDeletedAsync(List<TeachNoFaceItem> items)
			=> RunAsync(Strings.MediaMind_ActivityLoading.GetLocalizedResource(), async api =>
			{
				await api.Teach.ForgetMissingAsync(LibraryId, items.Select(i => i.File.AbsPath).ToList());
				ShowStatus(InfoBarSeverity.Success,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceDeletedTitle.GetLocalizedResource(), items.Count == 1
						? items[0].FileName
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceFileCount.GetLocalizedResource(), items.Count)), string.Empty);
			}, optimistic: () => DropNoFaces(items));
	}

	public sealed partial class TeachNoFaceItem : ObservableObject
	{
		public NoFaceFile File { get; }

		private readonly string libraryId;

		public string FileName => SystemIO.Path.GetFileName(File.Path);

		public bool IsVideo => File.Kind == "video";

		// Why the scan never got through it; empty when it did, or when nothing is known.
		public string Reason => File.Scanned || File.Reason.Length > 0 ? File.Reason : Strings.MediaMind_NoFaceNotScannedYet.GetLocalizedResource();

		// What a screen reader says for the row.
		public override string ToString() => FileName;

		public Visibility ReasonVisibility => Reason.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		// Where it is and what it is: "Photos\Old   2.4 MB   video".
		public string Detail
		{
			get
			{
				var folder = SystemIO.Path.GetDirectoryName(File.Path.Replace('/', '\\'));
				var parts = new List<string>();
				if (!string.IsNullOrEmpty(folder))
					parts.Add(folder);
				parts.Add(File.Size.ToSizeString());
				if (IsVideo)
					parts.Add(Strings.MediaMind_NoFaceVideo.GetLocalizedResource());
				return string.Join("\n", parts);
			}
		}

		private BitmapImage? thumbnail;
		public BitmapImage? Thumbnail
		{
			get => thumbnail;
			private set => SetProperty(ref thumbnail, value);
		}

		private bool thumbnailRequested;

		public TeachNoFaceItem(string libraryId, NoFaceFile file)
		{
			this.libraryId = libraryId;
			File = file;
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
					Thumbnail = await (await engine.Api.Teach.FileThumbnailAsync(libraryId, File.Path, 192)).ToBitmapAsync();
			}
			// A file that can't be decoded still gets its row and choices.
			catch (Exception)
			{
			}
		}
	}
}
