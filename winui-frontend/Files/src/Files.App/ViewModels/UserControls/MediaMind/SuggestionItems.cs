// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// What the Suggestions page shows (docs/notes/suggestions.md): folders, in each folder one tile
	// per kind of work, in each tile its rows (a person, a list of the Duplicates page, a set of people).
	// Every read builds them anew from GET /v1/notices; the ones on screen take over the new numbers
	// (Take), so what is open, ticked and loaded stays.

	// The page a row opens: an address, and for Who's who what it shows first (WhosWhoFocus).
	public sealed record SuggestionTarget(string Address, string FilterKey = "", string Name = "", int Section = 0);

	public sealed partial class SuggestionRowViewModel : ObservableObject
	{
		// Everyone's faces, by name in small letters, from the People page's own list.
		public static Dictionary<string, IReadOnlyList<string>> Faces { get; set; } = [];

		public string Key { get; }

		public string Title { get; }

		public string? PersonName { get; init; }

		public bool IsPerson => PersonName is not null;

		// Their own folder is outside this one: never ticked for the user.
		public bool Leaving { get; private set; }

		public string? Folder { get; private set; }

		public int Count { get; private set; }

		public string Detail { get; private set; }

		public SuggestionTarget Target { get; private set; }

		private IReadOnlyList<string> samples;

		public SuggestionRowViewModel(string key, string title, string detail, int count, SuggestionTarget target,
			IReadOnlyList<string>? samples = null, string? folder = null, bool leaving = false)
		{
			Key = key;
			Title = title;
			Detail = detail;
			Count = count;
			Target = target;
			this.samples = samples ?? [];
			Folder = folder;
			Leaving = leaving;
			isSelected = !leaving;
		}

		public string OpenHelp => Title + ", " + Detail;

		public string OpenPageHelp => string.Format(Strings.MediaMindSuggest_OpenRow.GetLocalizedResource(), Title);

		public void Take(SuggestionRowViewModel fresh)
		{
			Count = fresh.Count;
			Detail = fresh.Detail;
			Target = fresh.Target;
			Folder = fresh.Folder;
			Leaving = fresh.Leaving;
			OnPropertyChanged(nameof(Detail));
			OnPropertyChanged(nameof(OpenHelp));
			if (!samples.SequenceEqual(fresh.samples, StringComparer.OrdinalIgnoreCase))
			{
				samples = fresh.samples;
				thumbAsked = false;
				OnPropertyChanged(nameof(Thumb));
			}
		}

		// ---- Ticked to move ----

		public Action? Picked { get; set; }

		private bool isSelected;
		public bool IsSelected
		{
			get => isSelected;
			set
			{
				if (SetProperty(ref isSelected, value))
					Picked?.Invoke();
			}
		}

		// ---- Its face or picture ----

		public Visibility FaceVisibility => IsPerson ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ThumbVisibility => IsPerson ? Visibility.Collapsed : Visibility.Visible;

		private PersonAvatarViewModel? avatar;
		public PersonAvatarViewModel Avatar
			=> avatar ??= new PersonAvatarViewModel(string.Empty, Title, IsPerson ? Faces.GetValueOrDefault(Title.ToLowerInvariant()) : null);

		// The faces came after the row did.
		public void ForgetFace()
		{
			if (!IsPerson)
				return;
			avatar = null;
			OnPropertyChanged(nameof(Avatar));
		}

		private bool thumbAsked;
		private BitmapImage? thumb;
		public BitmapImage? Thumb
		{
			get
			{
				if (!thumbAsked && !IsPerson)
				{
					thumbAsked = true;
					_ = LoadThumbAsync(samples);
				}
				return thumb;
			}
			private set => SetProperty(ref thumb, value);
		}

		// The first of its pictures that can be shown.
		private async Task LoadThumbAsync(IReadOnlyList<string> paths)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is not { } api)
				return;
			foreach (var path in paths)
			{
				try
				{
					var bytes = await api.Fs.ThumbnailAsync(path, 128);
					var image = await SuggestionsViewModel.UiDispatcher.EnqueueOrInvokeAsync<BitmapImage?>(() => bytes.ToBitmapAsync());
					if (image is null)
						continue;
					await SuggestionsViewModel.UiDispatcher.EnqueueOrInvokeAsync(() =>
					{
						if (ReferenceEquals(paths, samples))
							Thumb = image;
					});
					return;
				}
				catch (Exception ex)
				{
					Ioc.Default.GetRequiredService<ILogger<App>>().LogDebug(ex, "A suggestion's picture could not be loaded.");
				}
			}
		}
	}

	// One kind of work in one folder: closed it is a line with its number, open it lists its rows.
	public sealed partial class SuggestionTileViewModel : ObservableObject
	{
		public const string Ready = "ready";
		public const string Faces = "faces";
		public const string Groups = "groups";
		public const string Duplicates = "duplicates";
		public const string Misplaced = "misplaced";

		// The order in a folder: what can be finished at once, then what needs answers.
		public static readonly IReadOnlyList<string> Kinds = [Ready, Faces, Groups, Duplicates, Misplaced];

		public static string TitleOf(string kind) => (kind switch
		{
			Ready => Strings.MediaMindSuggest_Ready,
			Faces => Strings.MediaMindSuggest_Faces,
			Groups => Strings.MediaMindSuggest_Groups,
			Duplicates => Strings.MediaMindSuggest_Duplicates,
			_ => Strings.MediaMindSuggest_Misplaced,
		}).GetLocalizedResource();

		public string Kind { get; }

		public string LibraryId { get; }

		public string LibraryName { get; }

		public string Title => TitleOf(Kind);

		public int Count { get; private set; }

		public string Summary { get; private set; }

		public string Hint { get; private set; }

		public ObservableCollection<SuggestionRowViewModel> Rows { get; }

		// The faces or pictures on the closed line.
		public ObservableCollection<SuggestionRowViewModel> Heads { get; }

		public SuggestionTileViewModel(string kind, string libraryId, string libraryName, int count, string summary, string hint, IReadOnlyList<SuggestionRowViewModel> rows)
		{
			Kind = kind;
			LibraryId = libraryId;
			LibraryName = libraryName;
			Count = count;
			Summary = summary;
			Hint = hint;
			Rows = new(rows);
			Heads = new(rows.Take(3));
			foreach (var row in Rows)
				row.Picked = OnPicked;
		}

		public string AutomationText => $"{Title}, {LibraryName}, {Summary}";

		public void Take(SuggestionTileViewModel fresh)
		{
			Count = fresh.Count;
			Summary = fresh.Summary;
			Hint = fresh.Hint;
			// The user chose who moves: somebody new is not added to that choice behind their back.
			if (touched)
			{
				var known = Rows.Select(r => r.Key).ToHashSet();
				foreach (var row in fresh.Rows.Where(r => !known.Contains(r.Key)))
				{
					row.Picked = null;
					row.IsSelected = false;
				}
			}
			Rows.SyncTo(fresh.Rows.ToList(), r => r.Key, (old, now) =>
			{
				old.Take(now);
				return true;
			});
			foreach (var row in Rows)
				row.Picked = OnPicked;
			Heads.SyncTo(Rows.Take(3).ToList(), r => r.Key);
			OnPropertyChanged(nameof(Summary));
			OnPropertyChanged(nameof(Hint));
			OnPropertyChanged(nameof(AutomationText));
			OnPropertyChanged(nameof(ButtonVisibility));
			OnPickChanged();
		}

		// ---- Open and closed ----

		private bool isExpanded;
		private bool wasExpanded;
		public bool IsExpanded
		{
			get => isExpanded;
			set
			{
				if (!SetProperty(ref isExpanded, value))
					return;
				if (value && !wasExpanded)
				{
					wasExpanded = true;
					OnPropertyChanged(nameof(PickRows));
					OnPropertyChanged(nameof(OpenRows));
				}
			}
		}

		// The rows are made, and their faces read, when the tile is first opened.
		public ObservableCollection<SuggestionRowViewModel>? PickRows => wasExpanded && Kind == Ready ? Rows : null;

		public ObservableCollection<SuggestionRowViewModel>? OpenRows => wasExpanded && Kind != Ready ? Rows : null;

		private bool isShown = true;
		public bool IsShown
		{
			get => isShown;
			set
			{
				if (SetProperty(ref isShown, value))
					OnPropertyChanged(nameof(ShownVisibility));
			}
		}

		public Visibility ShownVisibility => IsShown ? Visibility.Visible : Visibility.Collapsed;

		// ---- Its button: the page where all of it is done ----

		public SuggestionTarget Target => Rows[0].Target;

		public string ButtonText => (Kind switch
		{
			Duplicates => Strings.MediaMindNotice_OpenDuplicates,
			Misplaced => Strings.MediaMindNotice_OpenFolder,
			_ => Strings.MediaMindNotice_OpenTeach,
		}).GetLocalizedResource();

		public string ButtonHelp => Kind == Misplaced
			? string.Format(Strings.MediaMindNotice_OpenFolderHelp.GetLocalizedResource(), Rows[0].Title)
			: Counts.Format((Kind == Duplicates ? Strings.MediaMindNotice_OpenDuplicatesHelp : Strings.MediaMindNotice_OpenTeachHelp).GetLocalizedResource(), LibraryName);

		// Several people's folders have no one page: each row opens its own.
		public Visibility ButtonVisibility => Kind == Misplaced && Rows.Count > 1 ? Visibility.Collapsed : Visibility.Visible;

		// ---- Ready to move: who is ticked ----

		private bool touched;

		public Visibility MoveVisibility => Kind == Ready ? Visibility.Visible : Visibility.Collapsed;

		public IReadOnlyList<SuggestionRowViewModel> PickedRows => Rows.Where(r => r.IsSelected).ToList();

		// "Select everyone" stays inside this folder: people whose folder is elsewhere are ticked one by one.
		private List<SuggestionRowViewModel> Everyone
			=> Rows.All(r => r.Leaving) ? Rows.ToList() : Rows.Where(r => !r.Leaving).ToList();

		public bool? AllPicked
		{
			get
			{
				var everyone = Everyone;
				var picked = everyone.Count(r => r.IsSelected);
				if (picked == 0)
					return false;
				return picked == everyone.Count ? true : null;
			}
		}

		public void PickAll()
		{
			var on = AllPicked != true;
			foreach (var row in Everyone)
				row.IsSelected = on;
			touched = !on;
			OnPickChanged();
		}

		private void OnPicked()
		{
			touched = true;
			OnPickChanged();
		}

		// Said on the button while the move waits or runs; null when none does.
		private string? movingText;
		public string? MovingText
		{
			get => movingText;
			set
			{
				movingText = value;
				OnPickChanged();
			}
		}

		public bool IsMoving => MovingText is not null;

		public bool CanPick => !IsMoving;

		public bool CanMove => !IsMoving && Rows.Any(r => r.IsSelected);

		public Visibility MovingVisibility => IsMoving ? Visibility.Visible : Visibility.Collapsed;

		public string MoveText
		{
			get
			{
				if (MovingText is not null)
					return MovingText;
				var picked = PickedRows;
				return picked.Count == 0
					? Strings.MediaMindSuggest_MoveNobody.GetLocalizedResource()
					: Counts.Format(Strings.MediaMind_InboxMoveConfirm.GetLocalizedResource(), picked.Sum(r => r.Count));
			}
		}

		private void OnPickChanged()
		{
			OnPropertyChanged(nameof(AllPicked));
			OnPropertyChanged(nameof(IsMoving));
			OnPropertyChanged(nameof(CanPick));
			OnPropertyChanged(nameof(CanMove));
			OnPropertyChanged(nameof(MovingVisibility));
			OnPropertyChanged(nameof(MoveText));
		}
	}

	// A watched folder with its tiles.
	public sealed partial class SuggestionFolderViewModel : ObservableObject
	{
		private const char ChevronDown = (char)0xE70D;
		private const char ChevronRight = (char)0xE76C;

		public string LibraryId { get; }

		public string Name { get; }

		public string Path { get; }

		public ObservableCollection<SuggestionTileViewModel> Tiles { get; }

		public SuggestionFolderViewModel(string libraryId, string name, string path, IReadOnlyList<SuggestionTileViewModel> tiles)
		{
			LibraryId = libraryId;
			Name = name;
			Path = path;
			Tiles = new(tiles);
		}

		public void Take(SuggestionFolderViewModel fresh)
			=> Tiles.SyncTo(fresh.Tiles.ToList(), t => t.Kind, (old, now) =>
			{
				old.Take(now);
				return true;
			});

		private bool isOpen = true;
		public bool IsOpen
		{
			get => isOpen;
			set
			{
				if (!SetProperty(ref isOpen, value))
					return;
				OnPropertyChanged(nameof(TilesVisibility));
				OnPropertyChanged(nameof(Chevron));
				OnPropertyChanged(nameof(Subtitle));
			}
		}

		public string Chevron => (IsOpen ? ChevronDown : ChevronRight).ToString();

		public Visibility TilesVisibility => IsOpen ? Visibility.Visible : Visibility.Collapsed;

		// Where it is; closed, what waits in it: "Ready to move 40, Duplicates 3".
		public string Subtitle => IsOpen ? Path : string.Join(", ", Tiles.Where(t => t.IsShown).Select(t => $"{t.Title} {t.Count:N0}"));

		public string OpenFolderHelp => string.Format(Strings.MediaMindSuggest_OpenRow.GetLocalizedResource(), Name);

		// Only the tiles of one kind of work ("" for all of them).
		public void Show(string kind)
		{
			foreach (var tile in Tiles)
				tile.IsShown = kind.Length == 0 || tile.Kind == kind;
			OnPropertyChanged(nameof(ShownVisibility));
			OnPropertyChanged(nameof(Subtitle));
		}

		public Visibility ShownVisibility => Tiles.Any(t => t.IsShown) ? Visibility.Visible : Visibility.Collapsed;
	}
}
