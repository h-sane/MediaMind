// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;
using System.Net;
using System.Net.Http;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.People
{
	// MediaMind: the item view models of the People page (docs/PEOPLE_VIEW_V2_DESIGN.md).

	// What a drag carries. WinUI drag data is only readable asynchronously, so the
	// dragged keys ride in this static instead — a People drag never leaves the page.
	internal static class PeopleDragPayload
	{
		public static IReadOnlyList<string>? Keys { get; set; }

		public static string? Label { get; set; }
	}

	// One person (identity) tile. The thumbnail is fetched the first time the tile
	// is actually bound (i.e. realized by the virtualizing GridView), and through a
	// small gate, so thousands of tiles never fire thousands of requests at once.
	public sealed partial class PeopleTileViewModel : ObservableObject
	{
		private static readonly SemaphoreSlim thumbnailGate = new(6);

		public PeopleEntry Entry { get; private set; }

		// The same person after a refresh: the tile stays, with its face and what is typed in it.
		public void Take(PeopleEntry fresh)
		{
			if (ReferenceEquals(fresh, Entry))
				return;
			Entry = fresh;
			IsPinned = fresh.Pinned;
			foreach (var name in new[] { nameof(Entry), nameof(Text), nameof(CaptionText), nameof(IsUnnamed), nameof(NameVisibility), nameof(NameBoxVisibility) })
				OnPropertyChanged(name);
		}

		public IReadOnlyList<string> Keys => Entry.Keys;

		public string Text => Entry.Name ?? Entry.AutoLabel;

		public override string ToString() => Text;

		public int MediaCount => Entry.Files ?? Entry.MediaCount;

		// "212 files": every file they are in, their own folder and everywhere else.
		public string FilesText => Utils.MediaMind.Counts.Format("MediaMind_PeopleTileFiles".GetLocalizedResource(), MediaCount);

		// "family · friends": the person's own tags, quiet under the name.
		public string TagsLine => string.Join(" · ", Entry.Tags ?? []);

		// What the page is about right now ("9 questions"), in place of the files.
		private string? note;
		public string? Note
		{
			get => note;
			set
			{
				if (SetProperty(ref note, value))
					OnPropertyChanged(nameof(CaptionText));
			}
		}

		// The line under the name: "212 files · family · friends".
		public string CaptionText => Note ?? (TagsLine.Length > 0 ? FilesText + " · " + TagsLine : FilesText);

		public string Address => Entry.Ref is string person
			? Utils.MediaMind.MediaMindPages.PersonAddress(person, Entry.Name)
			: $"person:{Entry.Members[0].LibraryId}:{Entry.Members[0].LocalPersonId}";

		public bool IsUnnamed => Entry.Name is null;

		public Visibility NameVisibility => IsUnnamed ? Visibility.Collapsed : Visibility.Visible;

		public Visibility NameBoxVisibility => IsUnnamed ? Visibility.Visible : Visibility.Collapsed;

		private bool isPinned;
		public bool IsPinned
		{
			get => isPinned;
			set
			{
				if (SetProperty(ref isPinned, value))
				{
					OnPropertyChanged(nameof(PinGlyph));
					OnPropertyChanged(nameof(PinButtonVisibility));
				}
			}
		}

		public string PinGlyph => IsPinned ? "" : "";

		private bool isHovered;
		public bool IsHovered
		{
			get => isHovered;
			set
			{
				if (SetProperty(ref isHovered, value))
				{
					OnPropertyChanged(nameof(PinButtonVisibility));
					OnPropertyChanged(nameof(MoreVisibility));
				}
			}
		}

		public Visibility PinButtonVisibility => IsPinned || IsHovered ? Visibility.Visible : Visibility.Collapsed;

		public Visibility MoreVisibility => IsHovered ? Visibility.Visible : Visibility.Collapsed;

		// Typed but not saved yet. Kept here: the box on screen is reused for the next person.
		private string nameDraft = string.Empty;
		public string NameDraft
		{
			get => nameDraft;
			set => SetProperty(ref nameDraft, value);
		}

		private string? nameError;
		public string? NameError
		{
			get => nameError;
			private set
			{
				if (SetProperty(ref nameError, value))
					OnPropertyChanged(nameof(NameErrorVisibility));
			}
		}

		public Visibility NameErrorVisibility => NameError is null ? Visibility.Collapsed : Visibility.Visible;

		private bool thumbnailRequested;
		private BitmapImage? thumbnail;
		public BitmapImage? Thumbnail
		{
			get
			{
				if (!thumbnailRequested)
				{
					thumbnailRequested = true;
					_ = LoadThumbnailAsync();
				}

				return thumbnail;
			}
			private set => SetProperty(ref thumbnail, value);
		}

		public PeopleTileViewModel(PeopleEntry entry)
		{
			Entry = entry;
			isPinned = entry.Pinned;
		}

		// Nothing the tile shows has changed: a refresh keeps the one on screen.
		public bool SameAs(PeopleTileViewModel other)
			=> Entry.Name == other.Entry.Name && Entry.AutoLabel == other.Entry.AutoLabel
				&& MediaCount == other.MediaCount && Entry.FaceCount == other.Entry.FaceCount
				&& TagsLine == other.TagsLine
				&& Entry.Members.SequenceEqual(other.Entry.Members)
				&& IsPinned == other.IsPinned;

		// Raised (on the UI thread) when the engine finds this is not a person at all.
		public event Action<PeopleTileViewModel>? Unusable;

		// The engine picks the best face that can actually be cropped, skipping ones it
		// cannot decode. A member the engine rules out (410) is dropped; a tile whose
		// every member is ruled out is not a person and leaves the page. Anything else
		// (engine busy, slow drive) is retried once, then the initials stay.
		private async Task LoadThumbnailAsync()
		{
			// The overview names the face to show, which is a crop kept on disk; asking the engine to
			// find one takes far longer and is only for a person whose face cannot be shown.
			if (await Utils.MediaMind.FaceCrops.FirstAsync(Entry.Faces, 192) is BitmapImage face)
			{
				Thumbnail = face;
				return;
			}

			await thumbnailGate.WaitAsync();
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;

				var ruledOut = 0;
				foreach (var member in Entry.Members)
				{
					for (var attempt = 0; attempt < 2; attempt++)
					{
						try
						{
							var bytes = await engine.Api.PeopleView.PersonThumbnailAsync(member.LibraryId, member.LocalPersonId, 160);
							if (await bytes.ToBitmapAsync() is { } bitmap)
							{
								await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => Thumbnail = bitmap);
								return;
							}

							break;
						}
						catch (HttpRequestException ex) when (ex.StatusCode == HttpStatusCode.Gone)
						{
							ruledOut++;
							break;
						}
						catch (Exception)
						{
							if (attempt == 0)
								await Task.Delay(1500);
						}
					}
				}

				if (ruledOut == Entry.Members.Count)
					await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => Unusable?.Invoke(this));
			}
			finally
			{
				thumbnailGate.Release();
			}
		}

		// Committed from the tile's inline name box (Enter, clicking away, or the check button).
		public async Task<bool> NameAsync(string name)
		{
			name = name.Trim();
			if (string.IsNullOrEmpty(name) || !IsUnnamed)
				return false;

			NameError = null;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
				{
					NameError = Strings.MediaMind_NameSaveFailed.GetLocalizedResource();
					return false;
				}

				var member = Entry.Members[0];
				await engine.Api.Persons.RenameAsync(member.LibraryId, member.LocalPersonId, name);
				return true;
			}
			// The box stays visible with what was typed so nothing is lost, but silence
			// would read as "saved" when it wasn't.
			catch (Exception)
			{
				NameError = Strings.MediaMind_NameSaveFailed.GetLocalizedResource();
				return false;
			}
		}
	}

	// A folder card or collection card: face-stack preview of the first people found
	// in its subtree, "+N" for the rest. Also stands in for a pin whose target is
	// offline or gone (Node is null), shown dimmed.
	public sealed partial class FolderCardViewModel : ObservableObject
	{
		private const int PreviewCount = 3;

		public PeopleNode? Node { get; }

		public string Key { get; }

		public bool IsCollection { get; }

		public bool Available => Node is not null;

		public double CardOpacity => Available ? 1 : 0.5;

		public string Text { get; }

		public string CountText { get; }

		public PeopleTileViewModel? Person1 { get; }

		public PeopleTileViewModel? Person2 { get; }

		public PeopleTileViewModel? Person3 { get; }

		public int RemainingCount { get; }

		public string RemainingLabel => $"+{RemainingCount}";

		public Visibility CollectionGlyphVisibility => IsCollection ? Visibility.Visible : Visibility.Collapsed;

		private bool isPinned;
		public bool IsPinned
		{
			get => isPinned;
			set
			{
				if (SetProperty(ref isPinned, value))
				{
					OnPropertyChanged(nameof(PinGlyph));
					OnPropertyChanged(nameof(PinButtonVisibility));
				}
			}
		}

		public string PinGlyph => IsPinned ? "" : "";

		private bool isHovered;
		public bool IsHovered
		{
			get => isHovered;
			set
			{
				if (SetProperty(ref isHovered, value))
					OnPropertyChanged(nameof(PinButtonVisibility));
			}
		}

		public Visibility PinButtonVisibility => IsPinned || IsHovered ? Visibility.Visible : Visibility.Collapsed;

		public FolderCardViewModel(PeopleNode node, IReadOnlyDictionary<string, PeopleEntry> entries)
		{
			Node = node;
			IsCollection = node.Kind == "collection";
			Key = IsCollection ? $"c:{node.Id}" : $"f:{node.Path}";
			Text = node.Name;
			// A folder says how many files it holds too, so a group's or an event's folder reads
			// as "12 people · 840 files" (an older engine sends no file count: just the people).
			CountText = node.Files is int files && !IsCollection
				? Utils.MediaMind.Counts.Format("MediaMind_PeopleFolderCount".GetLocalizedResource(), node.TotalPersons, files)
				: node.TotalPersons.ToString();
			isPinned = node.Pinned;

			var preview = new List<PeopleEntry>(PreviewCount);
			CollectPreview(node, entries, preview);
			Person1 = preview.Count > 0 ? new PeopleTileViewModel(preview[0]) : null;
			Person2 = preview.Count > 1 ? new PeopleTileViewModel(preview[1]) : null;
			Person3 = preview.Count > 2 ? new PeopleTileViewModel(preview[2]) : null;
			RemainingCount = Math.Max(0, node.TotalPersons - preview.Count);
		}

		public FolderCardViewModel(PeoplePin pin)
		{
			Key = pin.Key;
			IsCollection = pin.Kind == "collection";
			Text = pin.Label ?? "MediaMind_PeopleUnavailable".GetLocalizedResource();
			CountText = "MediaMind_PeopleUnavailable".GetLocalizedResource();
			isPinned = true;
		}

		public bool SameAs(FolderCardViewModel other)
			=> Text == other.Text && CountText == other.CountText && IsPinned == other.IsPinned
				&& Node?.Id == other.Node?.Id && RemainingCount == other.RemainingCount
				&& Same(Person1, other.Person1) && Same(Person2, other.Person2) && Same(Person3, other.Person3);

		private static bool Same(PeopleTileViewModel? a, PeopleTileViewModel? b)
			=> a is null ? b is null : b is not null && a.Entry.Id == b.Entry.Id;

		// Depth-first: this level's own people first, then descend, so a folder with
		// direct members previews those.
		private static void CollectPreview(PeopleNode node, IReadOnlyDictionary<string, PeopleEntry> entries, List<PeopleEntry> into)
		{
			foreach (var id in node.PersonIds)
			{
				if (into.Count >= PreviewCount)
					return;

				if (entries.TryGetValue(id, out var entry))
					into.Add(entry);
			}

			foreach (var subgroup in node.Subgroups)
			{
				if (into.Count >= PreviewCount)
					return;

				CollectPreview(subgroup, entries, into);
			}
		}
	}

	// A chip in the Collections bar (also a drop target).
	public sealed class CollectionChipViewModel(PeopleCollection collection, int count)
	{
		public string Id { get; } = collection.Id;

		public string Name { get; } = collection.Name;

		public string Text { get; } = $"{collection.Name}  {count}";
	}

	public sealed class BreadcrumbItemViewModel(string? nodeId, string text)
	{
		public string? NodeId { get; } = nodeId;

		public string Text { get; } = text;

		public Visibility ChevronVisibility => NodeId is null ? Visibility.Collapsed : Visibility.Visible;
	}
}
