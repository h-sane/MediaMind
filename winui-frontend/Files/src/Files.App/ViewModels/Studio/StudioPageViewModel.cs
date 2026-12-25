// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;
using System.Text.Json;

namespace Files.App.ViewModels.Studio
{
	// One picture or video of the set: ticked ones go into the collage, in the list's order.
	public sealed partial class StudioPictureViewModel : ObservableObject
	{
		public DuplicateMemberViewModel Member { get; }

		public string FileName => Member.FileName;

		public string AbsPath => Member.AbsPath;

		public Action? Changed { get; set; }

		private bool inCollage;
		public bool InCollage
		{
			get => inCollage;
			set
			{
				if (SetProperty(ref inCollage, value))
					Changed?.Invoke();
			}
		}

		private string orderText = string.Empty;
		public string OrderText
		{
			get => orderText;
			set
			{
				if (SetProperty(ref orderText, value))
					OnPropertyChanged(nameof(OrderVisibility));
			}
		}

		public Visibility OrderVisibility => OrderText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public StudioPictureViewModel(DuplicateMemberViewModel member)
		{
			Member = member;
			member.EnsureThumbnail(256);
		}
	}

	// The Studio's collage maker for one Duplicates set, of its pictures or of its videos. Every change
	// asks the engine for a preview laid out exactly as Save makes the file (core/collage.py; for
	// videos a still of each, core/video_collage.py); Save writes a new file next to the first one and
	// leaves the set as it is, so its originals can be removed afterwards in Duplicates.
	public sealed partial class StudioPageViewModel : ObservableObject
	{
		private static readonly string[] Layouts = ["row", "column", "grid"];
		private static readonly string[] Colours = ["#FFFFFF", "#000000", "#E5E5E5", "#333333"];

		public string LibraryId { get; }

		public long GroupId { get; }

		public string Under { get; }

		public ObservableCollection<StudioPictureViewModel> Pictures { get; } = [];

		// Pictures sent one by one from Suggestions (their full paths), instead of a Duplicates set.
		public IReadOnlyList<string> SentPaths { get; } = [];

		private bool FromSuggestions { get; }

		// Where Back and "Back to the set" go: the same set in Duplicates, or back to Suggestions.
		public string BackAddress => FromSuggestions ? Utils.MediaMind.SuggestionsNavigation.Address : $"duplicates:{LibraryId}:{GroupId}:{Under}";

		public string BackText => (FromSuggestions ? Strings.MediaMind_StudioBackToSuggestions : Strings.MediaMind_StudioBack).GetLocalizedResource();

		// The set's videos play together in a new video (a job); otherwise its pictures make a picture.
		private bool isVideoSet;
		public bool IsVideoSet
		{
			get => isVideoSet;
			private set
			{
				if (!SetProperty(ref isVideoSet, value))
					return;
				OnPropertyChanged(nameof(ListHeading));
				OnPropertyChanged(nameof(ListHint));
				OnPropertyChanged(nameof(SaveHint));
			}
		}

		public string ListHeading => (IsVideoSet ? Strings.MediaMind_StudioVideos : Strings.MediaMind_StudioPictures).GetLocalizedResource();

		public string ListHint => (IsVideoSet ? Strings.MediaMind_StudioVideosHint : Strings.MediaMind_StudioPicturesHint).GetLocalizedResource();

		public string SaveHint => (IsVideoSet ? Strings.MediaMind_StudioSaveVideoHint : Strings.MediaMind_StudioSaveHint).GetLocalizedResource();

		private string NeedTwoText => (IsVideoSet ? Strings.MediaMind_StudioNeedTwoVideos : Strings.MediaMind_StudioNeedTwo).GetLocalizedResource();

		private string saveText = Strings.MediaMind_StudioSave.GetLocalizedResource();
		public string SaveText
		{
			get => saveText;
			private set => SetProperty(ref saveText, value);
		}

		// Set by the page from the size of the preview area, in pixels.
		public int PreviewMaxSide { get; set; } = 1200;

		public StudioPageViewModel(string libraryId, long groupId, string under)
		{
			LibraryId = libraryId;
			GroupId = groupId;
			Under = under;
			Pictures.CollectionChanged += (_, _) => SchedulePreview();
		}

		public StudioPageViewModel(IReadOnlyList<string> files)
			: this(string.Empty, 0, string.Empty)
		{
			SentPaths = files;
			FromSuggestions = true;
		}

		// --- Settings --------------------------------------------------------------------

		private int layoutIndex;
		public int LayoutIndex
		{
			get => layoutIndex;
			set
			{
				if (value >= 0 && SetProperty(ref layoutIndex, value))
				{
					OnPropertyChanged(nameof(GridVisibility));
					SchedulePreview();
				}
			}
		}

		public Visibility GridVisibility => LayoutIndex == 2 ? Visibility.Visible : Visibility.Collapsed;

		// 0 = as many columns as make it square; then 2 to 6.
		private int columnsIndex;
		public int ColumnsIndex
		{
			get => columnsIndex;
			set
			{
				if (value >= 0 && SetProperty(ref columnsIndex, value))
					SchedulePreview();
			}
		}

		// 0 = fill each cell (edges trimmed), 1 = the whole picture.
		private int cellIndex;
		public int CellIndex
		{
			get => cellIndex;
			set
			{
				if (value >= 0 && SetProperty(ref cellIndex, value))
					SchedulePreview();
			}
		}

		private double border;
		public double Border
		{
			get => border;
			set
			{
				if (SetProperty(ref border, value))
					SchedulePreview();
			}
		}

		private int colourIndex;
		public int ColourIndex
		{
			get => colourIndex;
			set
			{
				if (value >= 0 && SetProperty(ref colourIndex, value))
					SchedulePreview();
			}
		}

		// --- State shown on the page ---------------------------------------------------

		private BitmapImage? preview;
		public BitmapImage? Preview
		{
			get => preview;
			private set => SetProperty(ref preview, value);
		}

		private bool isRendering;
		public bool IsRendering
		{
			get => isRendering;
			private set => SetProperty(ref isRendering, value);
		}

		private string hintText = string.Empty;
		public string HintText
		{
			get => hintText;
			private set
			{
				if (SetProperty(ref hintText, value))
					OnPropertyChanged(nameof(HintVisibility));
			}
		}

		public Visibility HintVisibility => HintText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private string errorText = string.Empty;
		public string ErrorText
		{
			get => errorText;
			private set
			{
				if (SetProperty(ref errorText, value))
					OnPropertyChanged(nameof(ErrorOpen));
			}
		}

		public bool ErrorOpen
		{
			get => ErrorText.Length > 0;
			set
			{
				if (!value)
					ErrorText = string.Empty;
			}
		}

		private bool isSaving;
		public bool IsSaving
		{
			get => isSaving;
			private set
			{
				if (SetProperty(ref isSaving, value))
					OnPropertyChanged(nameof(CanSave));
			}
		}

		public bool CanSave => !IsSaving && Chosen().Count >= 2;

		private string savedPath = string.Empty;
		public string SavedPath
		{
			get => savedPath;
			private set => SetProperty(ref savedPath, value);
		}

		private string savedText = string.Empty;
		public string SavedText
		{
			get => savedText;
			private set => SetProperty(ref savedText, value);
		}

		private bool savedOpen;
		public bool SavedOpen
		{
			get => savedOpen;
			set => SetProperty(ref savedOpen, value);
		}

		// --- Loading, preview and saving ---------------------------------------------------

		private static async Task<MediaMindApiClient?> ApiAsync()
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			return await engine.EnsureStartedAsync(CancellationToken.None) ? engine.Api : null;
		}

		public async Task LoadAsync()
		{
			HintText = Strings.MediaMind_StudioLoading.GetLocalizedResource();
			try
			{
				if (FromSuggestions)
				{
					LoadFiles();
					return;
				}
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
				var library = (await api.Libraries.ListAsync()).FirstOrDefault(l => l.Id == LibraryId);
				var group = library is null ? null : (await api.Duplicates.ListAsync(LibraryId)).Groups.FirstOrDefault(g => g.Id == GroupId);
				if (library is null || group is null)
				{
					HintText = Strings.MediaMind_StudioGone.GetLocalizedResource();
					return;
				}
				var set = new DuplicateGroupViewModel(LibraryId, library.Path, group);
				// Videos (and GIFs, which move) when the set has two, else pictures. A copy on a drive
				// that is away can't be read, so it is left out.
				var there = set.Members.Where(m => !m.IsOffline).ToList();
				var videos = there.Where(m => m.File.Kind != "image").ToList();
				IsVideoSet = videos.Count >= 2;
				foreach (var member in IsVideoSet ? videos : there.Where(m => m.File.Kind == "image"))
					Pictures.Add(new StudioPictureViewModel(member) { Changed = SchedulePreview });
				HintText = NeedTwoText;
			}
			catch (Exception ex)
			{
				HintText = string.Empty;
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_StudioPreviewFailed.GetLocalizedResource(), ex.Message);
			}
		}

		// The pictures still on disk, all in the collage at once: they came here to be compared.
		private void LoadFiles()
		{
			var number = 0;
			foreach (var path in SentPaths)
			{
				var info = new SystemIO.FileInfo(path);
				if (!info.Exists)
					continue;
				var file = new DuplicateFile(0, path, info.Length, new DateTimeOffset(info.LastWriteTimeUtc).ToUnixTimeMilliseconds() / 1000.0, "image", 0, 0, false, null);
				Pictures.Add(new StudioPictureViewModel(new DuplicateMemberViewModel(string.Empty, string.Empty, file, ++number)) { InCollage = true, Changed = SchedulePreview });
			}
			HintText = Pictures.Count == 0 ? Strings.MediaMind_StudioFilesGone.GetLocalizedResource() : Strings.MediaMind_StudioNeedTwo.GetLocalizedResource();
		}

		private List<string> Chosen()
			=> Pictures.Where(p => p.InCollage).Select(p => p.AbsPath).ToList();

		private CollageBody Body(List<string> paths, int maxSide)
			=> new(paths, Layouts[LayoutIndex], ColumnsIndex == 0 ? 0 : ColumnsIndex + 1, Border, Colours[ColourIndex], CellIndex == 0, maxSide);

		private int previewVersion;

		// Waits a moment so a dragged slider or a quick run of clicks makes one preview, not many.
		public async void SchedulePreview()
		{
			var number = 0;
			foreach (var p in Pictures)
				p.OrderText = p.InCollage ? (++number).ToString() : string.Empty;
			OnPropertyChanged(nameof(CanSave));
			SavedOpen = false;
			var version = ++previewVersion;
			var paths = Chosen();
			if (paths.Count == 0)
			{
				Preview = null;
				IsRendering = false;
				HintText = Pictures.Count == 0 ? HintText : NeedTwoText;
				return;
			}
			await Task.Delay(250);
			if (version != previewVersion)
				return;
			IsRendering = true;
			try
			{
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
				var bytes = await api.Studio.CollagePreviewAsync(Body(paths, PreviewMaxSide));
				var image = await bytes.ToBitmapAsync();
				if (version != previewVersion)
					return;
				Preview = image;
				HintText = paths.Count < 2 ? NeedTwoText : string.Empty;
				ErrorText = string.Empty;
			}
			catch (Exception ex)
			{
				if (version == previewVersion)
					ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_StudioPreviewFailed.GetLocalizedResource(), ex.Message);
			}
			finally
			{
				if (version == previewVersion)
					IsRendering = false;
			}
		}

		public async Task SaveAsync()
		{
			var paths = Chosen();
			if (paths.Count < 2 || IsSaving)
				return;
			IsSaving = true;
			ErrorText = string.Empty;
			try
			{
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
				var (path, problem) = IsVideoSet
					? await SaveVideoAsync(api, paths)
					: ((await api.Studio.CollageSaveAsync(Body(paths, 0))).Path, string.Empty);
				if (path.Length == 0)
					return; // stopped from the task bar
				SavedPath = path;
				var folder = SystemIO.Path.GetFileName(SystemIO.Path.GetDirectoryName(path) ?? string.Empty);
				SavedText = Utils.MediaMind.Counts.Format(Strings.MediaMind_StudioSaved.GetLocalizedResource(), SystemIO.Path.GetFileName(path), folder)
					+ (problem.Length > 0 ? ". " + problem : string.Empty);
				SavedOpen = true;
			}
			catch (Exception ex)
			{
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_StudioSaveFailed.GetLocalizedResource(), ex.Message);
			}
			finally
			{
				IsSaving = false;
				SaveText = Strings.MediaMind_StudioSave.GetLocalizedResource();
			}
		}

		// A job: the task bar shows it and can stop it, and the button counts it here. It goes on if
		// the page is left.
		private async Task<(string Path, string Problem)> SaveVideoAsync(MediaMindApiClient api, List<string> paths)
		{
			var job = await api.Studio.CollageVideoAsync(Body(paths, 0));
			while (job.State is not ("succeeded" or "failed" or "cancelled"))
			{
				SaveText = Utils.MediaMind.Counts.Format(Strings.MediaMind_StudioMakingVideo.GetLocalizedResource(), job.Total > 0 ? job.Done * 100 / job.Total : 0);
				await Task.Delay(700);
				job = await api.Jobs.GetAsync(job.Id);
			}
			if (job.State == "cancelled")
				return (string.Empty, string.Empty);
			if (job.State != "succeeded")
				throw new InvalidOperationException(job.Error);
			string Text(string key) => job.Result is not null && job.Result.TryGetValue(key, out var value)
				&& value is JsonElement { ValueKind: JsonValueKind.String } text ? text.GetString()! : string.Empty;
			return (Text("path"), Text("problem"));
		}

		// A picture dropped on the collage joins it, after the ones already in.
		public void AddToEnd(IReadOnlyList<StudioPictureViewModel> dropped)
		{
			foreach (var p in dropped)
			{
				p.InCollage = true;
				var from = Pictures.IndexOf(p);
				var last = -1;
				for (var i = 0; i < Pictures.Count; i++)
					if (Pictures[i] != p && Pictures[i].InCollage)
						last = i;
				// Move takes the picture out first, so a later target shifts down by one.
				var to = from < last ? last : last + 1;
				if (from >= 0 && to != from)
					Pictures.Move(from, to);
			}
		}
	}
}
