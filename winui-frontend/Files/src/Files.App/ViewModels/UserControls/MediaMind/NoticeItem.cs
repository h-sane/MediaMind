// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// One entry on the Suggestions page: something that still waits in a folder (GET /v1/notices),
	// a few of its pictures, and one button to the page where it is done. Nothing is answered here.
	public sealed partial class NoticeItem : ObservableObject
	{
		public NoticeItem(Notice notice)
		{
			data = notice;
		}

		private Notice data;
		public Notice Data => data;

		public string Key => data.Key;

		public bool IsDuplicates => data.Kind == "duplicates";

		// New pictures in one person's own folder that show only other people: opens that folder.
		public bool IsMisplaced => data.Kind == "misplaced";

		// What waits, in a line: "Kestrel: 12 files ready to move, 3 to check".
		public string Title => data.Kind switch
		{
			"person" => (data.Name ?? string.Empty) + ": " + string.Join(", ", PersonParts()),
			"review" => Format(Strings.MediaMindNotice_Review, data.Count),
			"groups" => Format(Strings.MediaMindNotice_Groups, data.Count),
			"duplicates" => Format(Strings.MediaMindNotice_Duplicates, data.Count),
			"misplaced" => Utils.MediaMind.Counts.Format(Strings.MediaMindNotice_Misplaced.GetLocalizedResource(), data.Name ?? string.Empty, data.Count),
			_ => string.Empty,
		};

		private IEnumerable<string> PersonParts()
		{
			if (data.Ready > 0)
				yield return Format(Strings.MediaMindNotice_Ready, data.Ready);
			if (data.Check > 0)
				yield return Format(Strings.MediaMindNotice_Check, data.Check);
			if (data.Other > 0)
				yield return Format(Strings.MediaMindNotice_Other, data.Other);
			if (data.Confirm > 0)
				yield return Format(Strings.MediaMindNotice_Confirm, data.Confirm);
		}

		private static string Format(string key, int count)
			=> Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), count);

		public string FolderName => data.LibraryName;

		public string FolderPath => data.Path;

		public string ButtonText => (IsMisplaced ? Strings.MediaMindNotice_OpenFolder
			: IsDuplicates ? Strings.MediaMindNotice_OpenDuplicates : Strings.MediaMindNotice_OpenTeach).GetLocalizedResource();

		public string ButtonHelp => IsMisplaced
			? string.Format(Strings.MediaMindNotice_OpenFolderHelp.GetLocalizedResource(), data.Name ?? string.Empty)
			: Utils.MediaMind.Counts.Format(
				(IsDuplicates ? Strings.MediaMindNotice_OpenDuplicatesHelp : Strings.MediaMindNotice_OpenTeachHelp).GetLocalizedResource(), data.LibraryName);

		// The first entry of each folder carries the folder's name above it.
		private bool showFolderHeader;
		public bool ShowFolderHeader
		{
			get => showFolderHeader;
			set
			{
				if (SetProperty(ref showFolderHeader, value))
					OnPropertyChanged(nameof(FolderHeaderVisibility));
			}
		}

		public Visibility FolderHeaderVisibility => ShowFolderHeader ? Visibility.Visible : Visibility.Collapsed;

		// Who's who shows first the tab with this entry's files (Ready, Check, Other faces, To confirm).
		public int Section => data.Ready > 0 ? 0 : data.Check > 0 ? 1 : data.Other > 0 ? 2 : data.Confirm > 0 ? 3 : 0;

		public string FilterKey => data.Kind switch
		{
			"person" => data.PersonId is long id ? $"p{id}" : $"n{data.Name}",
			"review" => "review",
			"groups" => "groups",
			_ => string.Empty,
		};

		public void Update(Notice fresh)
		{
			var samplesChanged = !fresh.SamplePaths.SequenceEqual(data.SamplePaths, StringComparer.OrdinalIgnoreCase);
			data = fresh;
			OnPropertyChanged(nameof(Data));
			OnPropertyChanged(nameof(Title));
			OnPropertyChanged(nameof(FolderName));
			OnPropertyChanged(nameof(FolderPath));
			OnPropertyChanged(nameof(ButtonHelp));
			if (samplesChanged && thumbsLoaded)
			{
				thumbsLoaded = false;
				_ = LoadThumbsAsync();
			}
		}

		// ---- Pictures ----

		public ObservableCollection<BitmapImage> Thumbs { get; } = [];

		private bool thumbsLoaded;
		private int loading;

		public async Task LoadThumbsAsync()
		{
			if (thumbsLoaded || Interlocked.Exchange(ref loading, 1) == 1)
				return;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is not { } api)
					return;
				var paths = data.SamplePaths.ToList();
				var images = new List<BitmapImage>();
				foreach (var path in paths)
				{
					try
					{
						var bytes = await api.Fs.ThumbnailAsync(path, 128);
						var image = await SuggestionsViewModel.UiDispatcher.EnqueueOrInvokeAsync<BitmapImage?>(() => bytes.ToBitmapAsync());
						if (image is not null)
							images.Add(image);
					}
					catch (Exception ex)
					{
						Ioc.Default.GetRequiredService<ILogger<App>>().LogDebug(ex, "A suggestion's picture could not be loaded.");
					}
				}
				await SuggestionsViewModel.UiDispatcher.EnqueueOrInvokeAsync(() =>
				{
					Thumbs.Clear();
					foreach (var image in images)
						Thumbs.Add(image);
				});
				thumbsLoaded = true;
			}
			finally
			{
				Interlocked.Exchange(ref loading, 0);
			}
		}
	}
}
