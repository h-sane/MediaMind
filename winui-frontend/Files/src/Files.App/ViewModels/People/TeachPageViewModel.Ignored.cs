// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// "Ignored files": the files the user chose to ignore in Needs your check (2026-12-14). None of
	// their faces count anywhere. The whole list can be moved into one folder at once, and each file
	// can be brought back, its faces returning with the names they had.
	public sealed partial class TeachPageViewModel
	{
		public bool IsChoosingFolders { get; private set; }

		// Which folders inside this one count at all (Choose folders beside the folder row).
		public async Task ChooseFoldersAsync()
		{
			if (libraryPath.Length == 0)
				return;
			IsChoosingFolders = true;
			var result = await FolderChoicesDialog.ShowAsync(libraryPath, FolderChoicesFor.Ignore);
			IsChoosingFolders = false;
			if (result is null || result.Ignored + result.Restored == 0)
				return;
			if (result.Restored > 0)
				await FolderChoicesDialog.ScanAgainAsync(libraryPath);
			await LoadAsync(firstLoad: true);
			ShowStatus(InfoBarSeverity.Success,
				Strings.MediaMind_FoldersSavedTitle.GetLocalizedResource(),
				string.Join(" ", new[]
				{
					result.Ignored > 0 ? Counts.Format(Strings.MediaMind_FoldersSavedRemoved.GetLocalizedResource(), result.Removed) : string.Empty,
					result.Restored > 0 ? Counts.Format(Strings.MediaMind_FoldersSavedReturned.GetLocalizedResource(), result.Returned) : string.Empty,
				}.Where(t => t.Length > 0)));
		}

		public ObservableCollection<TeachIgnoredItem> IgnoredFiles { get; } = [];

		public bool IsShowingIgnored => SelectedFilter?.Kind == TeachFilterKind.Ignored;

		public Visibility IgnoredVisibility => IsShowingIgnored ? Visibility.Visible : Visibility.Collapsed;

		public string IgnoredMoveAllLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_IgnoredMoveAll.GetLocalizedResource(), IgnoredFiles.Count);

		public bool CanMoveIgnored => IgnoredFiles.Count > 0;

		private async Task<List<IgnoredFile>> LoadIgnoredAsync(MediaMindApiClient api)
		{
			try
			{
				return await api.Teach.IgnoredAsync(LibraryId, SelectedFolder?.Path);
			}
			// An engine without the route, or a timeout: the tab just doesn't show.
			catch (Exception)
			{
				return [];
			}
		}

		// Moving or being brought back: left out of what a refresh reads meanwhile.
		private readonly HashSet<long> leavingIgnored = [];

		private void SetIgnored(IEnumerable<IgnoredFile> files)
		{
			var known = IgnoredFiles.ToDictionary(f => f.File.FileId);
			var fresh = files.Where(f => InFolder(f.Path) && !leavingIgnored.Contains(f.FileId))
				.Select(f => known.TryGetValue(f.FileId, out var old) && old.File.AbsPath == f.AbsPath ? old : new TeachIgnoredItem(LibraryId, f))
				.ToList();
			IgnoredFiles.SyncTo(fresh, f => f.File.FileId);
			OnIgnoredCountChanged();
		}

		private void OnIgnoredCountChanged()
		{
			OnPropertyChanged(nameof(IgnoredMoveAllLabel));
			OnPropertyChanged(nameof(CanMoveIgnored));
			Filters.FirstOrDefault(f => f.Kind == TeachFilterKind.Ignored)?.SetNoFaceCount(IgnoredFiles.Count);
		}

		private void DropIgnored(IReadOnlyCollection<TeachIgnoredItem> items)
		{
			foreach (var item in items)
				IgnoredFiles.Remove(item);
			OnIgnoredCountChanged();
		}

		// "Ignore this file" from a tab that shows one whole file (the viewer, Group pictures, No faces
		// found). `leave` takes it off that tab; its faces leave every grid here at once, and the page
		// reads again afterwards, so it shows under Ignored files (or comes back if the engine said no).
		public Task<bool> IgnoreFileAsync(string path, string absPath, Action leave)
			=> RunAsync(Strings.MediaMind_ActivityLoading.GetLocalizedResource(), async api =>
			{
				await api.Teach.IgnoreFilesAsync(LibraryId, [path]);
				ShowStatus(InfoBarSeverity.Success,
					Utils.MediaMind.Counts.Format(Strings.MediaMind_IgnoredFileTitle.GetLocalizedResource(), SystemIO.Path.GetFileName(path)), string.Empty);
			}, optimistic: () =>
			{
				leave();
				allFaces.RemoveAll(f => string.Equals(f.Face.AbsPath, absPath, StringComparison.OrdinalIgnoreCase));
				reviewFilter?.SetCount(Review.Items.Count);
				ApplyFilter(keepOrder: true);
			});

		// The files picked in No faces found, together.
		public Task<bool> IgnoreNoFacesAsync()
		{
			var items = SelectedNoFaces.ToList();
			return items.Count switch
			{
				0 => Task.FromResult(false),
				1 => IgnoreFileAsync(items[0].File.Path, items[0].File.AbsPath, () => DropNoFaces(items)),
				_ => RunAsync(Strings.MediaMind_ActivityLoading.GetLocalizedResource(), async api =>
				{
					await api.Teach.IgnoreFilesAsync(LibraryId, items.Select(i => i.File.Path).ToList());
					ShowStatus(InfoBarSeverity.Success, Utils.MediaMind.Counts.Format(Strings.MediaMind_IgnoredFileTitle.GetLocalizedResource(),
						Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceFileCount.GetLocalizedResource(), items.Count)), string.Empty);
				}, optimistic: () => DropNoFaces(items)),
			};
		}

		public Task<bool> IgnoreCurrentGroupAsync()
			=> CurrentGroup is { } item
				? IgnoreFileAsync(item.Question.Path, item.Question.AbsPath, () => DropGroup(item))
				: Task.FromResult(false);

		// Stop ignoring: the files' faces come back, so the whole page reads again afterwards.
		public async Task RestoreIgnoredAsync(IReadOnlyList<TeachIgnoredItem> items)
		{
			if (items.Count == 0)
				return;
			var ids = items.Select(i => i.File.FileId).ToList();
			foreach (var id in ids)
				leavingIgnored.Add(id);
			try
			{
				await RunAsync(Strings.MediaMind_ActivityLoading.GetLocalizedResource(), async api =>
				{
					await api.Teach.RestoreIgnoredAsync(LibraryId, items.Select(i => i.File.Path).ToList());
					ShowStatus(InfoBarSeverity.Success, items.Count == 1
						? Utils.MediaMind.Counts.Format(Strings.MediaMind_IgnoredRestoredOne.GetLocalizedResource(), items[0].FileName)
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_IgnoredRestoredMany.GetLocalizedResource(), items.Count), string.Empty);
				}, optimistic: () => DropIgnored(items.ToList()));
			}
			finally
			{
				foreach (var id in ids)
					leavingIgnored.Remove(id);
			}
		}

		// Every file on the list into the folder the user picked. The engine moves them copy-then-delete,
		// never overwriting; they stay ignored wherever they land, and leave this list when that is
		// outside the folder being sorted.
		public async Task MoveAllIgnoredAsync(string folder)
		{
			var items = IgnoredFiles.ToList();
			if (items.Count == 0)
				return;
			var ids = items.Select(i => i.File.FileId).ToList();
			foreach (var id in ids)
				leavingIgnored.Add(id);
			try
			{
				await RunAsync(Utils.MediaMind.Counts.Format(Strings.MediaMind_IgnoredMoving.GetLocalizedResource(), items.Count), async api =>
				{
					var report = await api.FsOps.MoveAsync(items.Select(i => i.File.AbsPath).ToList(), folder);
					// Its old place leaves the index now, also for the files that did move when some didn't.
					await api.Teach.ForgetMissingAsync(LibraryId, items.Select(i => i.File.AbsPath).ToList());
					if (!report.Ok)
						throw new InvalidOperationException(report.Entries.FirstOrDefault(e => !string.IsNullOrEmpty(e.Error))?.Error ?? string.Empty);
					ShowStatus(InfoBarSeverity.Success,
						Utils.MediaMind.Counts.Format(Strings.MediaMind_IgnoredMovedTitle.GetLocalizedResource(), items.Count),
						Utils.MediaMind.MediaMindPaths.OnMappedDrive(folder));
				}, optimistic: () => DropIgnored(items), queue: "ignored:move");
			}
			finally
			{
				foreach (var id in ids)
					leavingIgnored.Remove(id);
				_ = RefreshAsync();
			}
		}
	}

	public sealed partial class TeachIgnoredItem : ObservableObject
	{
		public IgnoredFile File { get; }

		private readonly string libraryId;

		public string FileName => SystemIO.Path.GetFileName(File.Path);

		public bool IsVideo => File.Kind == "video";

		// Where it is and how big: "Photos\Old   2.4 MB".
		public string Detail
		{
			get
			{
				var folder = SystemIO.Path.GetDirectoryName(File.Path.Replace('/', '\\'));
				var size = File.Size.ToSizeString();
				var parts = string.IsNullOrEmpty(folder) ? size : $"{folder}   {size}";
				return IsVideo ? $"{parts}   {Strings.MediaMind_NoFaceVideo.GetLocalizedResource()}" : parts;
			}
		}

		private BitmapImage? thumbnail;
		public BitmapImage? Thumbnail
		{
			get => thumbnail;
			private set => SetProperty(ref thumbnail, value);
		}

		private bool thumbnailRequested;

		public TeachIgnoredItem(string libraryId, IgnoredFile file)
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
			// A file that can't be decoded still gets its row.
			catch (Exception)
			{
			}
		}
	}
}
