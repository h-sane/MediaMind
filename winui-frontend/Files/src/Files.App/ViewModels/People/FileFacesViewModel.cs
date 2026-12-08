// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// "People in this video": every distinct face of the file on screen, one per person.
	public sealed partial class FileFacesViewModel : ObservableObject
	{
		private int load;
		private string shownFor = string.Empty;
		private string shown = string.Empty;

		public ObservableCollection<FileFaceViewModel> Faces { get; } = [];

		private string header = string.Empty;
		public string Header
		{
			get => header;
			private set
			{
				if (SetProperty(ref header, value))
					OnPropertyChanged(nameof(Visibility));
			}
		}

		public Visibility Visibility => Header.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		// markAsked: ring the face the screen is about. A reload that changes nothing keeps
		// the tiles (and the one picked) as they are.
		public Task LoadAsync(string libraryId, long? faceId, bool markAsked = true)
			=> faceId is long id
				? LoadAsync($"{libraryId}:{id}", libraryId, markAsked, api => api.Teach.InFileAsync(libraryId, id))
				: LoadAsync(string.Empty, libraryId, markAsked, null);

		// For a screen that knows only the file.
		public Task LoadByPathAsync(string path)
			=> LoadAsync(path, string.Empty, false, api => api.Teach.InFileByPathAsync(path));

		private async Task LoadAsync(string key, string libraryId, bool markAsked, Func<MediaMindApiClient, Task<FileFaceList>>? fetch)
		{
			if (key != shownFor)
				Clear();
			var mine = ++load;
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (fetch is null || engine.Api is null)
				return;
			FileFaceList file;
			try
			{
				file = await fetch(engine.Api);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not list the faces of a file");
				if (mine == load)
				{
					Clear();
					Header = Strings.MediaMind_FileFacesFailed.GetLocalizedResource();
				}
				return;
			}
			if (mine != load)
				return;
			var now = string.Join(';', file.Faces.Select(f => $"{f.FaceId}:{f.Name}:{f.FaceIds.Count}"));
			if (key == shownFor && now == shown)
				return;
			shownFor = key;
			shown = now;
			Faces.Clear();
			foreach (var f in file.Faces)
				Faces.Add(new FileFaceViewModel(file.LibraryId ?? libraryId, f, markAsked));
			var title = file.Kind == "video" ? Strings.MediaMind_FileFacesVideo : Strings.MediaMind_FileFacesPicture;
			Header = Faces.Count == 0 ? string.Empty : Utils.MediaMind.Counts.Format(title.GetLocalizedResource(), Faces.Count);
		}

		public void Clear()
		{
			load++;
			shownFor = string.Empty;
			shown = string.Empty;
			Faces.Clear();
			Header = string.Empty;
		}

		public void Select(FileFaceViewModel? face)
		{
			foreach (var f in Faces)
				f.IsSelected = f == face;
		}
	}

	public sealed partial class FileFaceViewModel : ObservableObject
	{
		public FileFace Face { get; }

		// The folder this face is on record in.
		public string LibraryId { get; }

		public bool IsAsked { get; }

		public string Label => Face.Name ?? Strings.MediaMind_TeachNoName.GetLocalizedResource();

		public Visibility AskedVisibility => IsAsked ? Visibility.Visible : Visibility.Collapsed;

		// Bystanders stay quieter than the people the file is of.
		public double FaceOpacity => Face.Background && !IsAsked ? 0.6 : 1.0;

		private bool isSelected;
		public bool IsSelected
		{
			get => isSelected;
			set
			{
				if (SetProperty(ref isSelected, value))
					OnPropertyChanged(nameof(SelectedVisibility));
			}
		}

		public Visibility SelectedVisibility => IsSelected ? Visibility.Visible : Visibility.Collapsed;

		private BitmapImage? thumbnail;
		public BitmapImage? Thumbnail
		{
			get => thumbnail;
			private set => SetProperty(ref thumbnail, value);
		}

		public FileFaceViewModel(string libraryId, FileFace face, bool markAsked)
		{
			Face = face;
			LibraryId = libraryId;
			IsAsked = markAsked && face.Asked;
			_ = LoadAsync(libraryId);
		}

		private async Task LoadAsync(string libraryId)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				var bitmap = await (await engine.Api.Persons.FaceThumbnailAsync(libraryId, Face.FaceId, 128)).ToBitmapAsync();
				if (bitmap is not null)
					await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => Thumbnail = bitmap);
			}
			// Best-effort: the tile keeps its initials.
			catch (Exception)
			{
			}
		}
	}
}
