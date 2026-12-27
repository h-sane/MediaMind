// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// Who's who: one face at a time, full size — the whole photo with the face outlined, or the
	// video playing — so a face can be judged before it is named. Walks the faces the grid shows
	// (No one named yet, a person, All), in the grid's order.
	public sealed partial class TeachViewerViewModel : ObservableObject
	{
		private readonly string libraryId;
		private readonly Func<TeachFaceTileViewModel, string, Task<bool>> name;
		private readonly Func<IReadOnlyList<long>, string, Task<bool>> nameFaces;
		private readonly Func<long, string?> askedAbout;
		private IReadOnlyList<TeachFaceTileViewModel> faces = [];
		private long previewFaceId;
		private bool videoFailed;

		public TeachViewerViewModel(string libraryId, Func<TeachFaceTileViewModel, string, Task<bool>> name, Func<IReadOnlyList<long>, string, Task<bool>> nameFaces,
			Func<long?, IEnumerable<TeachFaceTileViewModel>> examplesOf, Func<long, string?> askedAbout)
		{
			this.askedAbout = askedAbout;
			Finder = new ClosestPeople(libraryId, examplesOf);
			this.libraryId = libraryId;
			this.name = name;
			this.nameFaces = nameFaces;
		}

		// Who else the face on the answers looks like, best first.
		public ClosestPeople Finder { get; }

		private string? shownName;

		// The circled face's name: the file's tile, or the one picked below.
		public string? FaceName => picked is null ? Current?.Face.PersonName : picked.Face.Name;

		public string WhoText => string.IsNullOrEmpty(FaceName)
			? Strings.MediaMind_ViewerWho.GetLocalizedResource()
			: Utils.MediaMind.Counts.Format(Strings.MediaMind_ViewerThisIs.GetLocalizedResource(), FaceName);

		public string NotThemText => string.IsNullOrEmpty(FaceName) ? string.Empty
			: Utils.MediaMind.Counts.Format(Strings.MediaMind_FaceNotThem.GetLocalizedResource(), FaceName);

		public Visibility NotThemVisibility => string.IsNullOrEmpty(FaceName) ? Visibility.Collapsed : Visibility.Visible;

		// The person the sort asks about for this unnamed face ("Maybe X"). The closest names leave
		// them out, so they get their own button: one press says yes, it is them.
		public string? Suggested => string.IsNullOrEmpty(FaceName) && (picked?.Face.FaceId ?? Current?.Face.FaceId) is long id
			? askedAbout(id) ?? picked?.Face.Maybe?.Name : null;

		public string YesSuggestedText => Suggested is { } who
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_ViewerYesSuggested.GetLocalizedResource(), who)
			: string.Empty;

		public Visibility YesSuggestedVisibility => Suggested is null ? Visibility.Collapsed : Visibility.Visible;

		public async Task YesSuggestedAsync()
		{
			if (Suggested is { } who)
				await NameAsync(who);
		}

		// The faces the answers are about.
		public IReadOnlyList<long> FaceIds => picked?.Face.FaceIds ?? (Current is { } tile ? [tile.Face.FaceId] : []);

		private void WhoChanged()
		{
			shownName = FaceName;
			OnPropertyChanged(nameof(NowText));
			OnPropertyChanged(nameof(WhoText));
			OnPropertyChanged(nameof(NotThemText));
			OnPropertyChanged(nameof(NotThemVisibility));
			OnPropertyChanged(nameof(Suggested));
			OnPropertyChanged(nameof(YesSuggestedText));
			OnPropertyChanged(nameof(YesSuggestedVisibility));
			_ = Finder.LoadAsync(picked?.Face.FaceId ?? Current?.Face.FaceId, FaceName, asked: !string.IsNullOrEmpty(FaceName) || Suggested is not null);
		}

		public FileFacesViewModel FileFaces { get; } = new() { Asks = false };

		// Another face of this file, clicked in the strip: the names then go to it.
		private FileFaceViewModel? picked;

		public void PickFace(FileFaceViewModel face)
		{
			if (Current is not { } tile)
				return;
			FileFaces.Select(face);
			picked = face.IsAsked ? null : face;
			WhoChanged();
			if (!IsVideo || videoFailed)
				_ = LoadFrameAsync(picked?.Face.FaceId ?? tile.Face.FaceId);
		}

		private void LoadFileFaces()
		{
			picked = null;
			FileFaces.Select(null);
			_ = FileFaces.LoadAsync(libraryId, Current?.Face.FaceId);
		}

		private TeachFaceTileViewModel? current;
		public TeachFaceTileViewModel? Current
		{
			get => current;
			private set
			{
				if (!SetProperty(ref current, value))
					return;
				videoFailed = false;
				OnPropertyChanged(nameof(Visibility));
				OnPropertyChanged(nameof(IsOpen));
				OnPropertyChanged(nameof(FileName));
				OnPropertyChanged(nameof(PositionText));
				OnPropertyChanged(nameof(IsVideo));
				OnPropertyChanged(nameof(ImageVisibility));
				OnPropertyChanged(nameof(PlayerVisibility));
				OnPropertyChanged(nameof(VideoNoteVisibility));
				OnPropertyChanged(nameof(CanGoBack));
				OnPropertyChanged(nameof(CanGoForward));
				LoadFileFaces();
				WhoChanged();
				_ = LoadPreviewAsync(value, false);
			}
		}

		public bool IsOpen => Current is not null;

		public Visibility Visibility => IsOpen ? Visibility.Visible : Visibility.Collapsed;

		public bool IsVideo => Current?.Face.Kind == "video";

		public string FileName => Current?.FileName ?? string.Empty;

		// Who this face is now, so a named face can be checked or renamed.
		public string NowText => Current is null ? string.Empty
			: string.IsNullOrEmpty(FaceName)
				? Strings.MediaMind_ViewerNoName.GetLocalizedResource()
				: Utils.MediaMind.Counts.Format(Strings.MediaMind_ViewerNamed.GetLocalizedResource(), FaceName);

		private int Index => Current is null ? -1 : IndexOf(Current);

		private int IndexOf(TeachFaceTileViewModel tile)
		{
			for (var i = 0; i < faces.Count; i++)
				if (faces[i] == tile)
					return i;
			return -1;
		}

		public string PositionText => Current is null ? string.Empty
			: Utils.MediaMind.Counts.Format(Strings.MediaMind_ViewerPosition.GetLocalizedResource(), Index + 1, faces.Count);

		public bool CanGoBack => Index > 0;

		public bool CanGoForward => Index >= 0 && Index < faces.Count - 1;

		// The player shows videos; the picture shows photos, and a video's frame when it can't play.
		public Visibility PlayerVisibility => IsVideo && !videoFailed ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ImageVisibility => IsVideo && !videoFailed ? Visibility.Collapsed : Visibility.Visible;

		public Visibility VideoNoteVisibility => IsVideo && videoFailed ? Visibility.Visible : Visibility.Collapsed;

		private BitmapImage? preview;
		public BitmapImage? Preview
		{
			get => preview;
			private set => SetProperty(ref preview, value);
		}

		private bool isLoading;
		public bool IsLoading
		{
			get => isLoading;
			private set => SetProperty(ref isLoading, value);
		}

		private string error = string.Empty;
		public string Error
		{
			get => error;
			private set
			{
				if (SetProperty(ref error, value))
					OnPropertyChanged(nameof(ErrorVisibility));
			}
		}

		public Visibility ErrorVisibility => Error.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public void Open(TeachFaceTileViewModel tile, IReadOnlyList<TeachFaceTileViewModel> list)
		{
			faces = list;
			Current = tile;
		}

		public void Close() => Current = null;

		public void Next()
		{
			if (CanGoForward)
				Current = faces[Index + 1];
		}

		public void Previous()
		{
			if (CanGoBack)
				Current = faces[Index - 1];
		}

		// The grid's list changed (a face was named, the folder changed, the page reloaded). A face
		// that left the list (named from No one named yet) gives way to the one now in its place.
		public void SetList(IReadOnlyList<TeachFaceTileViewModel> list)
		{
			if (Current is null)
				return;
			var at = Math.Max(0, Index);
			faces = list;
			if (IndexOf(Current) < 0)
				Current = list.Count == 0 ? null : list[Math.Min(at, list.Count - 1)];
			else
				LoadFileFaces();
			// The name may have just changed under the same face.
			if (FaceName != shownName)
				WhoChanged();
			OnPropertyChanged(nameof(PositionText));
			OnPropertyChanged(nameof(CanGoBack));
			OnPropertyChanged(nameof(CanGoForward));
		}

		// Names the face and moves on: the face after it, or the one that took its place.
		public async Task NameAsync(string person)
		{
			if (Current is not { } tile || string.IsNullOrWhiteSpace(person))
				return;
			if (picked is { } face)
			{
				await nameFaces(face.Face.FaceIds, person);
				return;
			}
			// Named in the background; the next face shows at once. One that left the list has
			// already given way to the next.
			var naming = name(tile, person);
			if (Current == tile)
				Next();
			await naming;
		}

		// The page's player could not decode the video: show the frame the face was found in.
		public void ReportVideoFailed()
		{
			if (Current is not { } tile || !IsVideo || videoFailed)
				return;
			videoFailed = true;
			OnPropertyChanged(nameof(ImageVisibility));
			OnPropertyChanged(nameof(PlayerVisibility));
			OnPropertyChanged(nameof(VideoNoteVisibility));
			_ = LoadPreviewAsync(tile, true);
		}

		public void ReportVideo(bool loading)
			=> IsLoading = loading;

		private async Task LoadPreviewAsync(TeachFaceTileViewModel? tile, bool videoFrame)
		{
			Preview = null;
			Error = string.Empty;
			if (tile is null || tile.Face.Kind == "video" && !videoFrame)
				return;
			await LoadFrameAsync(picked?.Face.FaceId ?? tile.Face.FaceId);
		}

		private async Task LoadFrameAsync(long faceId)
		{
			previewFaceId = faceId;
			Error = string.Empty;
			IsLoading = true;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				var bitmap = await (await engine.Api.Teach.FrameAsync(libraryId, faceId)).ToBitmapAsync();
				if (previewFaceId == faceId)
					Preview = bitmap;
			}
			catch (MediaMindApiException ex)
			{
				if (previewFaceId == faceId)
					Error = ex.Message;
			}
			// Late is not broken: only a picture that cannot be read says so.
			catch (TimeoutException ex)
			{
				if (previewFaceId == faceId)
					Error = ex.Message;
			}
			catch (Exception)
			{
				if (previewFaceId == faceId)
					Error = Strings.MediaMind_ReviewPreviewFailed.GetLocalizedResource();
			}
			finally
			{
				if (previewFaceId == faceId)
					IsLoading = false;
			}
		}
	}
}
