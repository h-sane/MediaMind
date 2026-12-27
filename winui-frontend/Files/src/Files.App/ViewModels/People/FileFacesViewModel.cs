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

		// False where the screen itself asks "Is this X?" about whichever face is picked.
		public bool Asks { get; init; } = true;

		// The screen asks about the face it was opened on, so that one is not asked about here too.
		public bool AskedAbove { get; set; }

		// The screen takes Y and N for the question here.
		public bool AnswerKeys { get; set; }

		// "Is this X?" about the picked face; one entry or none. The closest matches leave X out.
		public ObservableCollection<FaceQuestion> Question { get; } = [];

		public Task AnswerAsync(bool yes)
			=> Question.FirstOrDefault() is not { } question ? Task.CompletedTask
				: yes ? CorrectAsync(question.Person.Name) : SaveAsync(null, question.Person);

		private void ShowQuestion(FileFaceViewModel? face)
		{
			Question.Clear();
			if (!Asks || face?.Face is not { Name: null, Maybe: { } maybe } || AskedAbove && face.IsAsked)
				return;
			var person = new TeachPickPerson(maybe.PersonId, maybe.Name);
			Question.Add(new(person, AnswerKeys));
			_ = FinderFor(face.LibraryId).ShowFaceAsync(person);
		}

		private ClosestPeople FinderFor(string libraryId)
		{
			if (!finders.TryGetValue(libraryId, out var finder))
				finders[libraryId] = finder = new ClosestPeople(libraryId, _ => [], everywhere: true, numberKeys: NumberKeys);
			return finder;
		}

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
			Closest = FinderFor(face.LibraryId);
			var known = face.Face.Name ?? face.Face.Maybe?.Name;
			_ = Closest.LoadAsync(face.Face.FaceId, known, asked: known is not null);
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
				ShowQuestion(value);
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

		// The screen takes what it asks about these faces away at once, and gives back how to undo that:
		// naming or removing a face settles every question about it.
		public Func<IReadOnlyList<long>, Action>? Settle { get; set; }

		// name null: "not them". The faces are the picked entry's.
		public Task CorrectAsync(string? name)
			=> SaveAsync(name, null);

		// not: No to "Is this X?"; the face has no name to lose.
		private async Task SaveAsync(string? name, TeachPickPerson? not)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (Selected is not { } face || !IsIdle || engine.Api is null)
				return;
			name = name is null ? null : string.Join(' ', name.Split(' ', StringSplitOptions.RemoveEmptyEntries));
			if (name?.Length == 0)
				return;
			var was = not?.Name ?? face.Face.Name;
			var mine = shownFor;
			IsIdle = false;
			Status = string.Empty;
			var putBack = name is null ? null : Settle?.Invoke(face.Face.FaceIds);
			try
			{
				IReadOnlyList<long> ids = face.Face.FaceIds;
				if (not?.PersonId is long person)
					await engine.Api.Teach.NotThisPersonAsync(face.LibraryId, ids, person);
				else if (name is null)
					ids = (await engine.Api.Teach.NotThemAsync(face.LibraryId, ids)).FaceIds ?? ids;
				else
					await engine.Api.Teach.AddExamplesAsync(face.LibraryId, ids, null, name);
				if (mine == shownFor && reload is not null)
				{
					shown = string.Empty;
					await reload();
					// Who is it, then? The same face stays picked, now with its other matches.
					if (not is not null && Faces.FirstOrDefault(f => f.Face.FaceIds.Contains(face.Face.FaceId)) is { } same)
						Select(same);
					var said = not is not null ? Strings.MediaMind_FaceNotThisPerson : name is null ? Strings.MediaMind_FaceCleared : Strings.MediaMind_FaceNowNamed;
					Status = Utils.MediaMind.Counts.Format(said.GetLocalizedResource(), name ?? was);
				}
				Corrected?.Invoke(new(face.LibraryId, ids, name));
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not correct a face");
				putBack?.Invoke();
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
			var putBack = Settle?.Invoke(picked.SelectMany(p => p.Face.FaceIds).ToList());
			try
			{
				var removed = new HashSet<long>();
				foreach (var folder in picked.GroupBy(p => p.LibraryId))
					removed.UnionWith((await engine.Api.Persons.RejectFacesAsync(folder.Key, folder.SelectMany(p => p.Face.FaceIds).Distinct().ToList())).FaceIds);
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
				putBack?.Invoke();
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

	public sealed class FaceQuestion
	{
		public TeachPickPerson Person { get; }

		public string Text { get; }

		public string YesText { get; }

		public string NoText { get; }

		public FaceQuestion(TeachPickPerson person, bool keys)
		{
			Person = person;
			Text = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewQuestion.GetLocalizedResource(), person.Name);
			YesText = (keys ? Strings.MediaMind_ReviewYes : Strings.MediaMind_PP_Yes).GetLocalizedResource();
			NoText = (keys ? Strings.MediaMind_ReviewNo : Strings.MediaMind_PP_No).GetLocalizedResource();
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

		public FileFaceViewModel(string libraryId, FileFace face, bool markAsked, Func<bool> wanted)
		{
			Face = face;
			LibraryId = libraryId;
			IsAsked = markAsked && face.Asked;
			_ = LoadAsync(libraryId, wanted);
		}

		private async Task LoadAsync(string libraryId, Func<bool> wanted)
		{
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
		}
	}
}