// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// MediaMind: what the person page shows (docs/PEOPLE_TAB_V4_DESIGN.md).

	// Somebody by their face: in "Belongs with", "Often seen with" and on a set of people.
	public sealed partial class PersonAvatarViewModel : ObservableObject
	{
		private readonly IReadOnlyList<string> faces;
		private bool asked;

		public string Ref { get; }

		public string Name { get; }

		public string Detail { get; }

		private BitmapImage? image;
		public BitmapImage? Image
		{
			get
			{
				if (!asked)
				{
					asked = true;
					_ = LoadAsync();
				}
				return image;
			}
			private set => SetProperty(ref image, value);
		}

		public PersonAvatarViewModel(string personRef, string name, IReadOnlyList<string>? faces, string detail = "")
		{
			Ref = personRef;
			Name = name;
			Detail = detail;
			this.faces = faces ?? [];
		}

		private async Task LoadAsync()
			=> Image = await FaceCrops.FirstAsync(faces, 128);
	}

	// One choice of a row of filters: "Ready to move  40".
	public sealed partial class FilterChipViewModel : ObservableObject
	{
		public string Key { get; }

		public string Text { get; }

		private bool isOn;
		public bool IsOn
		{
			get => isOn;
			set => SetProperty(ref isOn, value);
		}

		public FilterChipViewModel(string key, string label, int count, bool isOn)
		{
			Key = key;
			Text = $"{label}  {count:N0}";
			this.isOn = isOn;
		}
	}

	// One of their files. Its picture is asked for when the grid first shows the tile.
	public sealed partial class PersonFileViewModel : ObservableObject
	{
		// Pictures still to be made, the newest asked for first: what is on screen goes ahead of what
		// was scrolled past. All of this is on the UI thread.
		private static readonly Stack<TaskCompletionSource> line = new();
		private static int making;

		private static Task TurnAsync()
		{
			if (making < 8)
			{
				making++;
				return Task.CompletedTask;
			}
			var turn = new TaskCompletionSource();
			line.Push(turn);
			return turn.Task;
		}

		private static void Done()
		{
			if (line.TryPop(out var next))
				next.SetResult();
			else
				making--;
		}

		private bool asked;

		public long Id { get; }

		public string Path { get; }

		public string FileName { get; }

		public override string ToString() => FileName;

		public bool IsVideo { get; }

		public long Size { get; }

		public double Modified { get; }

		// Everyone else named in it.
		public IReadOnlyList<string> Others { get; }

		// Why it lies where it does, in the engine's words (person_page.py); empty until that is read.
		private string why = string.Empty;
		public string Why
		{
			get => why;
			set
			{
				if (!SetProperty(ref why, value))
					return;
				OnPropertyChanged(nameof(Caption));
				OnPropertyChanged(nameof(Tip));
			}
		}

		private string OthersText => Others.Count == 0 ? string.Empty
			: Counts.Format("MediaMind_PP_With".GetLocalizedResource(), string.Join(", ", Others));

		// What needs saying about it comes before who else is in it.
		public string Caption => Why is "check" or "others" or "copy" or "kept" ? PersonPageViewModel.WhyText(Why) : OthersText;

		public string Tip => string.Join("\n", new[] { FileName, OthersText, PersonPageViewModel.WhyText(Why) }.Where(t => t.Length > 0));

		public Visibility VideoVisibility => IsVideo ? Visibility.Visible : Visibility.Collapsed;

		public string EmptyGlyph => IsVideo ? "\uE714" : "\uE91B";

		private Visibility emptyVisibility = Visibility.Collapsed;
		public Visibility EmptyVisibility
		{
			get => emptyVisibility;
			private set => SetProperty(ref emptyVisibility, value);
		}

		// An action on it is on its way.
		private bool isBusy;
		public bool IsBusy
		{
			get => isBusy;
			set
			{
				if (SetProperty(ref isBusy, value))
					OnPropertyChanged(nameof(TileOpacity));
			}
		}

		public double TileOpacity => IsBusy ? 0.4 : 1;

		private BitmapImage? image;
		public BitmapImage? Image
		{
			get
			{
				if (!asked)
				{
					asked = true;
					_ = LoadAsync();
				}
				return image;
			}
			private set => SetProperty(ref image, value);
		}

		public PersonFileViewModel(long id, string path, string kind, long size, double modified, IReadOnlyList<string> others)
		{
			Id = id;
			Path = path;
			FileName = System.IO.Path.GetFileName(path);
			IsVideo = kind == "video";
			Size = size;
			Modified = modified;
			Others = others;
		}

		public bool SameAs(PersonFileViewModel other)
			=> Path == other.Path && Modified == other.Modified && Others.SequenceEqual(other.Others);

		// A kept picture comes at once and waits for nothing; only the others take a turn.
		private async Task LoadAsync()
		{
			var turn = false;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;
				var bytes = await engine.Api.Fs.KeptThumbnailAsync(Path, 256);
				if (bytes.Length == 0)
				{
					await TurnAsync();
					turn = true;
					bytes = await engine.Api.Fs.ThumbnailAsync(Path, 256);
				}
				Image = await bytes.ToBitmapAsync();
			}
			// The drive is away or the file cannot be read: the icon says so, and it is asked for
			// again the next time the tile is shown.
			catch (Exception)
			{
				asked = false;
			}
			finally
			{
				if (turn)
					Done();
				EmptyVisibility = image is null ? Visibility.Visible : Visibility.Collapsed;
			}
		}
	}

	// The files of one folder.
	public sealed partial class PersonFolderGroup : ObservableCollection<PersonFileViewModel>
	{
		public PersonPageDir Dir { get; }

		public string Path => Dir.Path;

		public string Name => Dir.Name;

		// "Their folder", "Fern's folder", "Inbox": whose it is, when it is someone's.
		public string Whose { get; }

		public Visibility WhoseVisibility => Whose.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private string countText = string.Empty;
		public string CountText
		{
			get => countText;
			private set => Set(ref countText, value);
		}

		private string about = string.Empty;
		public string About
		{
			get => about;
			private set => Set(ref about, value);
		}

		private int ready;
		public int Ready
		{
			get => ready;
			private set
			{
				Set(ref ready, value);
				Changed(nameof(MoveText));
				Changed(nameof(MoveVisibility));
			}
		}

		public string MoveText => Counts.Format("MediaMind_PP_MoveN".GetLocalizedResource(), Ready);

		public Visibility MoveVisibility => Ready > 0 ? Visibility.Visible : Visibility.Collapsed;

		public PersonFolderGroup(PersonPageDir dir, string whose, IEnumerable<PersonFileViewModel> files)
			: base(files)
		{
			Dir = dir;
			Whose = whose;
		}

		// Where the folder lies, then what is still to be done with the files in it.
		public void Describe()
		{
			CountText = Counts.Format("MediaMind_PeopleTileFiles".GetLocalizedResource(), Count);
			Ready = this.Count(f => f.Why == "ready");
			var notes = new List<string>();
			if (Dir.Above.Count > 0)
				notes.Add(string.Join(" \\ ", Dir.Above));
			foreach (var part in this.Where(f => f.Why.Length > 0 && f.Why != "home").GroupBy(f => f.Why).OrderByDescending(g => g.Count()))
				notes.Add($"{PersonPageViewModel.WhyText(part.Key)}: {part.Count():N0}");
			About = string.Join("   ", notes);
		}

		private void Set<T>(ref T field, T value, [System.Runtime.CompilerServices.CallerMemberName] string name = "")
		{
			if (EqualityComparer<T>.Default.Equals(field, value))
				return;
			field = value;
			Changed(name);
		}

		private void Changed(string name)
			=> OnPropertyChanged(new System.ComponentModel.PropertyChangedEventArgs(name));
	}

	// A folder in the column on the right: a click goes to its files.
	public sealed class PersonPlaceViewModel(string path, string name, string above, int count)
	{
		public string Path { get; } = path;

		public string Name { get; } = name;

		public string Above { get; } = above;

		public Visibility AboveVisibility => Above.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string CountText { get; } = $"{count:N0}";
	}

	// A folder this person's folder lies in, with who else lives there.
	public sealed class PersonRelationViewModel(string path, string name, string countText, IReadOnlyList<PersonAvatarViewModel> people, IReadOnlyList<PersonRelatedGroupViewModel> groups)
	{
		public string Path { get; } = path;

		public string Name { get; } = name;

		public string CountText { get; } = countText;

		public IReadOnlyList<PersonAvatarViewModel> People { get; } = people;

		public IReadOnlyList<PersonRelatedGroupViewModel> Groups { get; } = groups;

		public Visibility PeopleVisibility => People.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
	}

	// Another group inside the same bigger folder.
	public sealed class PersonRelatedGroupViewModel(string path, string text, string tip)
	{
		public string Path { get; } = path;

		public string Text { get; } = text;

		public string Tip { get; } = tip;
	}

	// One face on the Faces tab.
	public sealed partial class PersonFaceViewModel : ObservableObject
	{
		public const string Learns = "learns", LeftOut = "left_out", Question = "question", Filed = "filed";

		private bool asked;

		public PersonFaceItem Face { get; }

		// Which list it is in; an answer moves it.
		public string Section { get; }

		public string LibraryId { get; }

		public string FaceKey => FaceCrops.Key(LibraryId, Face.FaceId);

		// Every frame of a video the face was found in: an answer is about all of them.
		public IReadOnlyList<long> Ids => Face.Ids is { Count: > 0 } ids ? ids : [Face.FaceId];

		public string Caption { get; }

		public string Tip { get; }

		// Something is off about it: unlike the other examples, or like a face that was refused.
		public Visibility OddVisibility { get; }

		public Visibility VideoVisibility => Face.Kind == "video" ? Visibility.Visible : Visibility.Collapsed;

		public string FirstText => (Section switch
		{
			Learns => "MediaMind_PP_LeaveOut",
			LeftOut => "MediaMind_PP_LearnAgain",
			_ => "MediaMind_PP_Yes",
		}).GetLocalizedResource();

		public string FirstTip => (Section switch
		{
			Learns => "MediaMind_PP_LeaveOutTip",
			LeftOut => "MediaMind_PP_LearnAgainTip",
			_ => "MediaMind_PP_YesTip",
		}).GetLocalizedResource();

		// What the first button says to the engine.
		public string FirstAnswer => Section switch { Learns => "leave_out", LeftOut => "learn", _ => "yes" };

		public string NoText => (Section is Learns or LeftOut ? "MediaMind_PP_NotThem" : "MediaMind_PP_No").GetLocalizedResource();

		private bool isBusy;
		public bool IsBusy
		{
			get => isBusy;
			set
			{
				if (SetProperty(ref isBusy, value))
				{
					OnPropertyChanged(nameof(IsIdle));
					OnPropertyChanged(nameof(TileOpacity));
				}
			}
		}

		public bool IsIdle => !IsBusy;

		public double TileOpacity => IsBusy ? 0.4 : Section == LeftOut ? 0.65 : 1;

		private BitmapImage? image;
		public BitmapImage? Image
		{
			get
			{
				if (!asked)
				{
					asked = true;
					_ = LoadAsync();
				}
				return image;
			}
			private set => SetProperty(ref image, value);
		}

		public PersonFaceViewModel(PersonFaceItem face, string section, string libraryId)
		{
			Face = face;
			Section = section;
			LibraryId = libraryId;
			OddVisibility = face.Odd || face.LikeRefused ? Visibility.Visible : Visibility.Collapsed;
			Caption = section is Learns or LeftOut
				? face.Odd ? "MediaMind_PP_Odd".GetLocalizedResource()
					: face.Decides > 0 ? Counts.Format("MediaMind_PP_Decides".GetLocalizedResource(), face.Decides)
					: "MediaMind_PP_DecidesNone".GetLocalizedResource()
				: (face.Score is null ? "MediaMind_PP_Unchecked"
					: face.LikeRefused ? "MediaMind_PP_LikeRefused"
					: face.SameFile ? "MediaMind_PP_SameFile"
					: face.Sure || section == Question ? "MediaMind_PP_Alike" : "MediaMind_PP_Unsure").GetLocalizedResource();
			if (section is not (Learns or LeftOut))
				Caption = string.Format(Caption, Math.Round(Math.Max(face.Score ?? 0, 0) * 100));
			Tip = face.Score is double score
				? Counts.Format("MediaMind_PP_FaceTip".GetLocalizedResource(), face.Name, Math.Round(Math.Max(score, 0) * 100))
				: face.Name;
		}

		public override string ToString() => Face.Name;

		public bool SameAs(PersonFaceViewModel other)
			=> Section == other.Section && Face.Near == other.Face.Near && Caption == other.Caption && Tip == other.Tip && !IsBusy && Ids.SequenceEqual(other.Ids);

		private async Task LoadAsync()
			=> Image = await FaceCrops.LoadAsync(FaceKey, 192);
	}

	// A section of the Faces tab, with what it is.
	public sealed partial class PersonFaceGroup : ObservableCollection<PersonFaceViewModel>
	{
		public string Key { get; }

		public string Title { get; private set; } = string.Empty;

		public string About { get; private set; } = string.Empty;

		public PersonFaceGroup(string key, IEnumerable<PersonFaceViewModel> faces, string title, string about)
			: base(faces)
		{
			Key = key;
			Describe(title, about);
		}

		public void Describe(string title, string about)
		{
			if (title != Title)
			{
				Title = title;
				OnPropertyChanged(new System.ComponentModel.PropertyChangedEventArgs(nameof(Title)));
			}
			if (about != About)
			{
				About = about;
				OnPropertyChanged(new System.ComponentModel.PropertyChangedEventArgs(nameof(About)));
			}
		}
	}

	// Pictures of exactly these people, and where such pictures go.
	public sealed class PersonGroupViewModel
	{
		public PersonPlaceGroup Group { get; }

		public string Names { get; }

		public IReadOnlyList<PersonFileViewModel> Files { get; }

		public PersonFileViewModel? File1 => Files.Count > 0 ? Files[0] : null;

		public PersonFileViewModel? File2 => Files.Count > 1 ? Files[1] : null;

		public PersonFileViewModel? File3 => Files.Count > 2 ? Files[2] : null;

		public string CountText { get; }

		// Where these pictures go: a folder, "stay", or null (none picked). The only folder their groups
		// keep such pictures in is picked already; nothing moves without a click.
		public string? Where { get; }

		public string? WhereFolder => Where is null or "stay" ? null : Where;

		public string WhereText { get; }

		public string WhereTip => WhereFolder ?? WhereText;

		// Whether it is a rule (every time) or only what was picked (asked each time).
		public bool EveryTime => Group.Rule is not null;

		public bool AskEachTime => Group.Rule is null;

		public bool CanAlways => Where is not null;

		// Those waiting that are not in that folder yet.
		public IReadOnlyList<PersonFileViewModel> ToMove { get; }

		public string MoveText => ToMove.Count > 0
			? Counts.Format("MediaMind_PP_MoveN".GetLocalizedResource(), ToMove.Count)
			: "MediaMind_PP_Move".GetLocalizedResource();

		public bool CanMove => ToMove.Count > 0;

		// Greyed only while a folder is still to be chosen; with nothing to move there is no button.
		public Visibility MoveVisibility => CanMove || (Where is null && Group.Waiting > 0) ? Visibility.Visible : Visibility.Collapsed;

		public PersonGroupViewModel(PersonPlaceGroup group, IReadOnlyList<string> names, IReadOnlyList<PersonFileViewModel> files)
		{
			Group = group;
			Files = files;
			Names = string.Join(", ", names);
			// Nearest group first: its only folder wins over the wider group's.
			var shared = group.Shared ?? [];
			var nearest = shared.Where(s => s.Group == shared[0].Group).ToList();
			Where = group.Rule ?? group.Picked ?? (nearest.Count == 1 ? nearest[0].Path : null);
			WhereText = Where switch
			{
				null => "MediaMind_PP_WhereNone".GetLocalizedResource(),
				"stay" => "MediaMind_PP_RuleStay".GetLocalizedResource(),
				_ => Counts.Format("MediaMind_PP_RuleFolder".GetLocalizedResource(), FolderName(Where)),
			};
			ToMove = [];
			var allThere = false;
			if (WhereFolder is string folder)
			{
				var inside = MediaMindPaths.OnMappedDrive(folder).TrimEnd('\\') + "\\";
				var outside = files.Where(f => !MediaMindPaths.OnMappedDrive(f.Path).StartsWith(inside, StringComparison.OrdinalIgnoreCase)).ToList();
				ToMove = outside.Where(f => f.Why is "group" or "ready_group").ToList();
				allThere = outside.Count == 0;
			}
			CountText = Counts.Format("MediaMind_PeopleTileFiles".GetLocalizedResource(), files.Count);
			if (allThere)
				CountText = Counts.Format("MediaMind_PP_CountThere".GetLocalizedResource(), CountText, FolderName(Where!));
			else if (group.Waiting > 0)
				CountText = Counts.Format("MediaMind_PP_CountWaiting".GetLocalizedResource(), CountText, group.Waiting);
			else if (ToMove.Count == 0)
				CountText = Counts.Format("MediaMind_PP_CountNoneWaiting".GetLocalizedResource(), CountText);
		}

		public static string FolderName(string path)
			=> System.IO.Path.GetFileName(path.TrimEnd('\\', '/'));

		public bool SameAs(PersonGroupViewModel other)
			=> Where == other.Where && EveryTime == other.EveryTime && Files.SequenceEqual(other.Files) && ToMove.Count == other.ToMove.Count
				&& CountText == other.CountText && MoveVisibility == other.MoveVisibility
				&& (Group.Shared ?? []).SequenceEqual(other.Group.Shared ?? []);
	}
}
