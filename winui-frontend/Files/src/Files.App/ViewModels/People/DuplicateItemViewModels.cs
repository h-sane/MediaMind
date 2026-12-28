// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// One set of copies in the Duplicates queue.
	public sealed partial class DuplicateGroupViewModel : ObservableObject
	{
		public DuplicateGroup Group { get; }

		public IReadOnlyList<DuplicateMemberViewModel> Members { get; }

		public bool IsExact => Group.Match == "exact";

		// Videos of different lengths, the longer ones carrying on from the shorter ones.
		public bool IsLonger => Group.Match == "longer";

		// At least one of the copies is in another folder (engine: core/copy_sets.py).
		public bool IsElsewhere => Group.Files.Any(f => f.Folder is not null);

		public bool HasOffline => Members.Any(m => m.IsOffline);

		// The same files in the same state: what is on screen can stay.
		public bool Shows(DuplicateGroup fresh)
			=> fresh.Match == Group.Match && fresh.Files.SequenceEqual(Group.Files);

		public string Title => IsElsewhere && Members.Count == 2
			? string.Format(Strings.MediaMind_DupAlsoIn.GetLocalizedResource(), Members.First(m => m.File.Folder is not null).Folder)
			: string.Format(
			(IsExact ? Strings.MediaMind_DupExactCount : IsLonger ? Strings.MediaMind_DupLongerCount : Strings.MediaMind_DupLookAlikeCount).GetLocalizedResource(), Members.Count);

		public string Detail => string.Format(
			Strings.MediaMind_DupFrees.GetLocalizedResource(), Members[0].FileName, Frees.ToSizeString());

		// What removing every copy but the chosen one gives back.
		public long Frees => Members.Where(m => !m.IsKeeper).Sum(m => m.File.Size);

		public DuplicateMemberViewModel Keeper => Members.First(m => m.IsKeeper);

		public int KeeperCount => Members.Count(m => m.IsKeeper);

		public BitmapImage? Thumbnail => Members[0].Thumbnail;

		public DuplicateGroupViewModel(string libraryId, string libraryRoot, DuplicateGroup group)
		{
			Group = group;
			Members = group.Files.Select((f, i) => new DuplicateMemberViewModel(libraryId, libraryRoot, f, i + 1)).ToList();
			var keeper = Members.FirstOrDefault(m => m.File.SuggestedKeep) ?? Members[0];
			keeper.IsKeeper = true;
			Members[0].PropertyChanged += (_, e) =>
			{
				if (e.PropertyName == nameof(DuplicateMemberViewModel.Thumbnail))
					OnPropertyChanged(nameof(Thumbnail));
			};
		}

		public void ChooseKeeper(DuplicateMemberViewModel keeper)
		{
			foreach (var m in Members)
				m.IsKeeper = m == keeper;
			OnPropertyChanged(nameof(Detail));
		}

		// Ticks one more copy to keep, or unticks one; the last kept copy stays (Delete all removes every copy).
		public void ToggleKeeper(DuplicateMemberViewModel member)
		{
			if (member.IsKeeper && KeeperCount == 1)
				return;
			member.IsKeeper = !member.IsKeeper;
			OnPropertyChanged(nameof(Detail));
		}

		// The copies the user ticked stay ticked when the set is read again.
		public void KeepAsIn(DuplicateGroupViewModel before)
		{
			var kept = before.Members.Where(m => m.IsKeeper).Select(m => m.AbsPath).ToHashSet(StringComparer.OrdinalIgnoreCase);
			if (!Members.Any(m => kept.Contains(m.AbsPath)))
				return;
			foreach (var m in Members)
				m.IsKeeper = kept.Contains(m.AbsPath);
		}

		// 256: the size the engine makes ahead for every grid (core/thumbnail_filler.py).
		public void EnsureThumbnail() => Members[0].EnsureThumbnail(256);
	}

	// One copy: its preview and the facts that decide which copy to keep.
	public sealed partial class DuplicateMemberViewModel : ObservableObject
	{
		private readonly string libraryId;

		public DuplicateFile File { get; }

		// Shown on the card and used by the number keys.
		public int Number { get; }

		public string NumberText => Number.ToString();

		public string KeepBoxName => Utils.MediaMind.Counts.Format(Strings.MediaMind_DupKeepCopy.GetLocalizedResource(), Number);

		public string AbsPath { get; }

		public string FileName => SystemIO.Path.GetFileName(File.Path);

		public string Folder
		{
			get
			{
				if (File.Folder is { Length: > 0 } elsewhere)
					return elsewhere;
				var folder = SystemIO.Path.GetDirectoryName(File.Path.Replace('/', '\\'));
				return string.IsNullOrEmpty(folder) ? Strings.MediaMind_DupTopFolder.GetLocalizedResource() : folder;
			}
		}

		public string Facts => File.Width > 0 && File.Height > 0
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_DupFacts.GetLocalizedResource(), File.Width, File.Height, File.Size.ToSizeString())
			: File.Size.ToSizeString();

		// No date is known for a file the index has not read itself (its drive away, say).
		public string Modified => File.Mtime <= 0 ? string.Empty : Utils.MediaMind.Counts.Format(Strings.MediaMind_DupModified.GetLocalizedResource(),
			DateTimeOffset.FromUnixTimeMilliseconds((long)(File.Mtime * 1000)).LocalDateTime.ToString("d MMM yyyy, HH:mm"));

		public bool IsOffline => File.State == "offline";

		// Why there is no picture, on the card itself. An offline copy says so even when an earlier
		// preview still shows, since it can't be opened or removed until its drive is back.
		private string problem = string.Empty;
		public string Problem
		{
			get => problem;
			private set
			{
				if (SetProperty(ref problem, value))
				{
					OnPropertyChanged(nameof(ProblemVisibility));
					OnPropertyChanged(nameof(PlaceholderVisibility));
				}
			}
		}

		public Visibility ProblemVisibility => Problem.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility PlaceholderVisibility => Problem.Length > 0 ? Visibility.Collapsed : Visibility.Visible;

		public bool IsVideo => File.Kind == "video";

		public bool IsGif => File.Kind == "gif";

		public Visibility VideoBadgeVisibility => IsVideo ? Visibility.Visible : Visibility.Collapsed;

		private bool isKeeper;
		public bool IsKeeper
		{
			get => isKeeper;
			set
			{
				if (SetProperty(ref isKeeper, value))
				{
					OnPropertyChanged(nameof(KeepVisibility));
					OnPropertyChanged(nameof(RemoveVisibility));
				}
			}
		}

		public Visibility KeepVisibility => IsKeeper ? Visibility.Visible : Visibility.Collapsed;

		public Visibility RemoveVisibility => IsKeeper ? Visibility.Collapsed : Visibility.Visible;

		// A video's length, read from its player once it opens. When the copies of a set differ in
		// length, each length gets the colour of its part of the timeline.
		private string lengthText = string.Empty;
		public string LengthText
		{
			get => lengthText;
			set => SetProperty(ref lengthText, value);
		}

		private Microsoft.UI.Xaml.Media.Brush? lengthBrush;
		public Microsoft.UI.Xaml.Media.Brush? LengthBrush
		{
			get => lengthBrush;
			set
			{
				if (SetProperty(ref lengthBrush, value))
					OnPropertyChanged(nameof(LengthDotVisibility));
			}
		}

		public Visibility LengthDotVisibility => LengthBrush is null ? Visibility.Collapsed : Visibility.Visible;

		private BitmapImage? thumbnail;
		public BitmapImage? Thumbnail
		{
			get => thumbnail;
			private set => SetProperty(ref thumbnail, value);
		}

		private int requestedSize;
		private int shownSize;
		private Task loading = Task.CompletedTask;

		public DuplicateMemberViewModel(string libraryId, string libraryRoot, DuplicateFile file, int number)
		{
			this.libraryId = libraryId;
			File = file;
			Number = number;
			AbsPath = SystemIO.Path.Combine(libraryRoot, file.Path.Replace('/', '\\'));
			if (IsOffline)
				problem = Strings.MediaMind_DupOffline.GetLocalizedResource();
		}

		// Asks once per size; a bigger request replaces a smaller preview.
		// The task ends when the picture is there or could not be had.
		public Task EnsureThumbnail(int size)
		{
			if (requestedSize >= size)
				return loading;
			requestedSize = size;
			return loading = LoadAsync(size);
		}

		// A copy in no set of this folder's check comes by its pair, one in a set by its record, and one with
		// neither (sent from elsewhere in the app) by its path.
		public Task<byte[]> FetchThumbnailAsync(MediaMindApiClient api, int size)
			=> File.Pair is { } pair ? api.Inbox.CopyThumbnailAsync(pair, File.Side ?? "new", size)
				: libraryId.Length == 0 ? api.Fs.ThumbnailAsync(AbsPath, size)
				: api.Duplicates.ThumbnailAsync(libraryId, File.Id, size);

		private int failedSize;

		// Asks again for a picture that could not be had a moment ago (the drive answered late).
		public void RetryThumbnail()
		{
			if (failedSize == 0)
				return;
			var size = failedSize;
			failedSize = 0;
			EnsureThumbnail(size);
		}

		private async Task LoadAsync(int size)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				var bytes = await FetchThumbnailAsync(engine.Api, size);
				var bitmap = await bytes.ToBitmapAsync();
				if (bitmap is not null)
					await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() =>
					{
						// A small one asked for earlier can arrive last.
						if (size < shownSize)
							return;
						shownSize = size;
						Thumbnail = bitmap;
						if (!IsOffline)
							Problem = string.Empty;
					});
			}
			catch (Exception ex)
			{
				// A larger one is on its way or shown: that one has the word.
				if (size < requestedSize)
					return;
				requestedSize = shownSize;
				// 422: the file is there and can't be read as a picture; asking again changes nothing.
				var unreadable = ex is System.Net.Http.HttpRequestException { StatusCode: System.Net.HttpStatusCode.UnprocessableEntity };
				var text = (ex as System.Net.Http.HttpRequestException)?.StatusCode switch
				{
					System.Net.HttpStatusCode.UnprocessableEntity => Strings.MediaMind_DupUnreadable,
					System.Net.HttpStatusCode.ServiceUnavailable => Strings.MediaMind_DupOffline,
					System.Net.HttpStatusCode.NotFound => Strings.MediaMind_DupGone,
					_ => Strings.MediaMind_DupNoPicture,
				};
				if (!unreadable)
					failedSize = size;
				await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() =>
				{
					if (!IsOffline)
						Problem = text.GetLocalizedResource();
				});
			}
		}
	}
}
