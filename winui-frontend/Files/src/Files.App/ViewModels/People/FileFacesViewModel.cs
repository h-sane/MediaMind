// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// A face renamed (Name) or told it is not who it was called (Name null).
	// Removed: the faces are gone altogether (ignored), not merely unnamed.
	public sealed record FaceCorrection(string LibraryId, IReadOnlyList<long> FaceIds, string? Name, bool Removed = false);

	// "People in this video": every distinct face of the file on screen, one per person. The one
	// picked can be named, renamed or told it is not that person, wherever the strip is shown.
	public sealed partial class FileFacesViewModel : ObservableObject
	{
		private int load;
		private string shownFor = string.Empty;
		private string shown = string.Empty;
		private Func<Task>? reload;

		public event Action<FaceCorrection>? Corrected;

		private readonly Dictionary<string, ClosestPeople> finders = [];

		// The screen has no name picker of its own: the picked face gets its top matches, and the
		// first face without a name is picked by itself.
		public bool Suggests { get; init; }

		public bool NumberKeys { get; init; }

		private ClosestPeople? closest;
		public ClosestPeople? Closest
		{
			get => closest;
			private set
			{
				if (SetProperty(ref closest, value))
					OnPropertyChanged(nameof(ClosestVisibility));
			}
		}

		public Visibility ClosestVisibility => Closest is null ? Visibility.Collapsed : Visibility.Visible;

		public Task PickClosestAsync(int index)
			=> Selected is not null && Closest is { } matches && index < matches.Items.Count
				? CorrectAsync(matches.Items[index].Name)
				: Task.CompletedTask;

		private void ShowClosest(FileFaceViewModel? face)
		{
			if (!Suggests || face is null)
			{
				Closest = null;
				return;
			}
			if (!finders.TryGetValue(face.LibraryId, out var finder))
				finders[face.LibraryId] = finder = new ClosestPeople(face.LibraryId, _ => [], everywhere: true, numberKeys: NumberKeys);
			Closest = finder;
			_ = finder.LoadAsync(face.Face.FaceId, face.Face.Name);
		}

		private FileFaceViewModel? selected;
		public FileFaceViewModel? Selected
		{
			get => selected;
			private set
			{
				if (!SetProperty(ref selected, value))
					return;
				OnPropertyChanged(nameof(CorrectVisibility));
				OnPropertyChanged(nameof(NotThemVisibility));
				OnPropertyChanged(nameof(NotThemText));
				OnPropertyChanged(nameof(NamePrompt));
				ShowClosest(value);
			}
		}

		public Visibility CorrectVisibility => Selected is null ? Visibility.Collapsed : Visibility.Visible;

		public Visibility NotThemVisibility => Selected?.Face.Name is null ? Visibility.Collapsed : Visibility.Visible;

		public string NotThemText => Selected?.Face.Name is { } name
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_FaceNotThem.GetLocalizedResource(), name)
			: string.Empty;

		public string NamePrompt => (Selected?.Face.Name is null ? Strings.MediaMindSugg_NameThisFace : Strings.MediaMind_FaceWhoReally).GetLocalizedResource();

		// Names to offer while typing: everyone named in any folder.
		public IReadOnlyList<string> Names { get; private set; } = [];

		private string status = string.Empty;
		public string Status
		{
			get => status;
			private set
			{
				if (SetProperty(ref status, value))
					OnPropertyChanged(nameof(StatusVisibility));
			}
		}

		public Visibility StatusVisibility => Status.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private bool isIdle = true;
		public bool IsIdle
		{
			get => isIdle;
			private set => SetProperty(ref isIdle, value);
		}

		// name null: "not them". The faces are the picked entry's.
		public async Task CorrectAsync(string? name)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (Selected is not { } face || !IsIdle || engine.Api is null)
				return;
			name = name is null ? null : string.Join(' ', name.Split(' ', StringSplitOptions.RemoveEmptyEntries));
			if (name?.Length == 0)
				return;
			var was = face.Face.Name;
			var mine = shownFor;
			IsIdle = false;
			Status = string.Empty;
			try
			{
				IReadOnlyList<long> ids = face.Face.FaceIds;
				if (name is null)
					ids = (await engine.Api.Teach.NotThemAsync(face.LibraryId, ids)).FaceIds ?? ids;
				else
					await engine.Api.Teach.AddExamplesAsync(face.LibraryId, ids, null, name);
				if (mine == shownFor && reload is not null)
				{
					shown = string.Empty;
					await reload();
					Status = Utils.MediaMind.Counts.Format((name is null ? Strings.MediaMind_FaceCleared : Strings.MediaMind_FaceNowNamed).GetLocalizedResource(), name ?? was);
				}
				Corrected?.Invoke(new(face.LibraryId, ids, name));
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not correct a face");
				Status = Utils.MediaMind.Counts.Format(Strings.MediaMind_FaceCorrectFailed.GetLocalizedResource(), ex.Message);
			}
			finally
			{
				IsIdle = true;
			}
		}

		// Forgets a face nobody needs (a bad angle, a stranger): it stays out after rescans.
		// The file is untouched.
		private int UnnamedCount => Faces.Count(f => f.Face.Name is null);

		// There for one face too: the same button every time, whatever the file holds.
		public Visibility RemoveAllVisibility => UnnamedCount > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string RemoveAllText => UnnamedCount == 1
			? Strings.MediaMind_FaceRemoveOne.GetLocalizedResource()
			: Utils.MediaMind.Counts.Format(Strings.MediaMind_FaceRemoveAll.GetLocalizedResource(), UnnamedCount);

		private void UnnamedChanged()
		{
			OnPropertyChanged(nameof(RemoveAllVisibility));
			OnPropertyChanged(nameof(RemoveAllText));
		}

		public Task RemoveAsync(FileFaceViewModel face)
			=> RemoveAsync([face]);

		// Every face without a name: what is left when the people who matter are named.
		public Task RemoveAllUnnamedAsync()
			=> RemoveAsync(Faces.Where(f => f.Face.Name is null).ToList());

		private async Task RemoveAsync(IReadOnlyList<FileFaceViewModel> picked)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (!IsIdle || engine.Api is null)
				return;
			var mine = shownFor;
			IsIdle = false;
			Status = string.Empty;
			try
			{
				var removed = new HashSet<long>();
				foreach (var pick in picked)
				{
					foreach (var id in pick.Face.FaceIds)
					{
						if (removed.Contains(id))
							continue;
						foreach (var gone in (await engine.Api.Persons.RejectFaceAsync(pick.LibraryId, id)).FaceIds)
							removed.Add(gone);
					}
				}
				if (mine == shownFor)
				{
					if (Selected is not null && picked.Contains(Selected))
						Selected = null;
					foreach (var face in picked)
						Faces.Remove(face);
					UnnamedChanged();
					shown = string.Empty;
					Header = Faces.Count == 0 ? string.Empty : Utils.MediaMind.Counts.Format(titleKey.GetLocalizedResource(), Faces.Count);
					Status = Strings.MediaMind_FaceRemoved.GetLocalizedResource();
				}
				Corrected?.Invoke(new(picked[0].LibraryId, [.. removed], null, Removed: true));
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not remove a face");
				Status = Utils.MediaMind.Counts.Format(Strings.MediaMind_FaceCorrectFailed.GetLocalizedResource(), ex.Message);
			}
			finally
			{
				IsIdle = true;
			}
		}

		private async Task LoadNamesAsync(string libraryId)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is not null)
					Names = (await engine.Api.Teach.NamesAsync(libraryId)).Select(n => n.Name).ToList();
			}
			// Best-effort: a name can still be typed in full.
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not list names");
			}
		}

		public ObservableCollection<FileFaceViewModel> Faces { get; } = [];

		private string titleKey = Strings.MediaMind_FileFacesPicture;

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
			reload = fetch is null ? null : () => LoadAsync(key, libraryId, markAsked, fetch);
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
			Selected = null;
			Faces.Clear();
			var built = ++tiles;
			foreach (var f in file.Faces)
				Faces.Add(new FileFaceViewModel(file.LibraryId ?? libraryId, f, markAsked, () => built == tiles));
			UnnamedChanged();
			titleKey = file.Kind == "video" ? Strings.MediaMind_FileFacesVideo : Strings.MediaMind_FileFacesPicture;
			Header = Faces.Count == 0 ? string.Empty : Utils.MediaMind.Counts.Format(titleKey.GetLocalizedResource(), Faces.Count);
			// Background faces too: they are listed last, so a bigger unnamed face still comes first.
			if (Suggests && Faces.FirstOrDefault(f => f.Face.Name is null) is { } unnamed)
				Select(unnamed);
		}

		// Which set of tiles is on screen: a picture for an older set is no longer asked for.
		private int tiles;

		public void Clear()
		{
			load++;
			tiles++;
			shownFor = string.Empty;
			shown = string.Empty;
			Selected = null;
			Status = string.Empty;
			Faces.Clear();
			Header = string.Empty;
			UnnamedChanged();
		}

		public void Select(FileFaceViewModel? face)
		{
			foreach (var f in Faces)
				f.IsSelected = f == face;
			Selected = face;
			// Unpicking keeps the message: screens do it right after a save.
			if (face is not null)
			{
				Status = string.Empty;
				_ = LoadNamesAsync(face.LibraryId);
			}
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

		public Visibility RemoveVisibility => Face.Name is null ? Visibility.Visible : Visibility.Collapsed;

		public string RemoveName => Strings.MediaMind_FaceRemove.GetLocalizedResource();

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

		// A line of their own, apart from the grids': these are on screen now.
		private static readonly SemaphoreSlim turns = new(3);

		public FileFaceViewModel(string libraryId, FileFace face, bool markAsked, Func<bool> wanted)
		{
			Face = face;
			LibraryId = libraryId;
			IsAsked = markAsked && face.Asked;
			_ = LoadAsync(libraryId, wanted);
		}

		private async Task LoadAsync(string libraryId, Func<bool> wanted)
		{
			await turns.WaitAsync();
			try
			{
				if (!wanted())
					return;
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
			finally
			{
				turns.Release();
			}
		}
	}
}