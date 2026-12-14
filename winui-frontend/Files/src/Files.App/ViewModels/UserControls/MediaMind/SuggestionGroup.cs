// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	public enum SuggestionKind
	{
		Copy,
		Duplicate,
		Question,
		Unknown,
		Filed,
		GroupPictures,
		NeedsHome,
		Consistency,
		WrongFolder,
		ReadyToMove,
		SamePerson,
		FolderToDo,
	}

	// One row of the Suggestions list: everything of one kind about one folder or one person,
	// answered together or one picture at a time (docs/WATCHDOG_PLAN.md §5). Copies of pictures
	// already kept in one folder, every "is this Kestrel?" about Kestrel in any folder, one new face,
	// the pictures filed into one folder, and so on.
	public sealed partial class SuggestionGroup : ObservableObject
	{
		public required SuggestionKind Kind { get; init; }

		public required string Key { get; init; }

		public required string Title { get; init; }

		public ObservableCollection<SuggestionEntry> Entries { get; } = [];

		// Kinds with ids of their own: the new face's group, the person, the folder.
		public long InboxId { get; init; }

		// Same person?: the second new face's group (InboxId is the first).
		public long OtherInboxId { get; init; }

		public long PersonId { get; init; }

		public string PersonName { get; init; } = string.Empty;

		public string LibraryId { get; init; } = string.Empty;

		public string Folder { get; set; } = string.Empty;

		// Filed: every batch folded into this row, and whether they can all still be undone.
		public IReadOnlyList<long> BatchIds { get; set; } = [];

		public bool CanUndo { get; set; }

		// Group pictures and home folders: how many, as the engine counts them (no pictures listed).
		public int Count { get; set; }

		// A folder with work left: the folder inside its registered one ("" for itself), and what is
		// left there. The row goes away by itself once the engine finds nothing left.
		public string Under { get; init; } = string.Empty;

		public int ToMove { get; set; }

		public int ToCheck { get; set; }

		public int Duplicates { get; set; }

		// "12 files to move, 3 files to check, 1 set of duplicates to check"
		public string ToDoSummary => string.Join(", ", new[]
		{
			ToMove > 0 ? F(Strings.MediaMindSugg_ToDoMove, ToMove) : null,
			ToCheck > 0 ? F(Strings.MediaMindSugg_ToDoCheck, ToCheck) : null,
			Duplicates > 0 ? F(Strings.MediaMindSugg_ToDoDuplicates, Duplicates) : null,
		}.OfType<string>());

		// Ready to move: the folders the person's ready pictures are in, and how many in each.
		public IReadOnlyList<ReadyFolder> ReadyFolders { get; set; } = [];

		public DateTimeOffset At { get; set; }

		public SuggestionGroup()
		{
			Entries.CollectionChanged += (_, _) =>
			{
				OnPropertyChanged(nameof(Detail));
				OnPropertyChanged(nameof(Cover));
				OnPropertyChanged(nameof(CoverVisibility));
				OnPropertyChanged(nameof(Total));
			};
		}

		public int Total => Entries.Count > 0 ? Entries.Count : Count;

		// The row's second line: how many, and where.
		public string Detail => Kind switch
		{
			SuggestionKind.Copy => F(Strings.MediaMindSugg_CopyDetail, Total, Folder),
			SuggestionKind.Duplicate => F(Strings.MediaMindSugg_DuplicateDetail, Total, Folder),
			SuggestionKind.Question => F(Strings.MediaMindSugg_QuestionDetail, Total, Folder),
			SuggestionKind.Unknown => F(Strings.MediaMindSugg_UnknownDetail, Count),
			SuggestionKind.SamePerson => F(Strings.MediaMindSugg_SameDetail, Count),
			SuggestionKind.Filed => F(Strings.MediaMindSugg_FiledDetail, Total, When(At)),
			SuggestionKind.GroupPictures => F(Strings.MediaMindSugg_GroupDetail, Total, Folder),
			SuggestionKind.NeedsHome => F(Strings.MediaMindSugg_HomeDetail, Total),
			SuggestionKind.WrongFolder => F(Strings.MediaMindSugg_WrongDetail, Total),
			SuggestionKind.ReadyToMove => ReadyFolders.Count == 1
				? F(Strings.MediaMindSugg_ReadyDetailOne, Total, ReadyFolders[0].LibraryName)
				: F(Strings.MediaMindSugg_ReadyDetail, Total, ReadyFolders.Count),
			SuggestionKind.FolderToDo => ToDoSummary,
			_ => F(Strings.MediaMindSugg_CheckDetail, Total),
		};

		public SuggestionEntry? Cover => Entries.Count > 0 ? Entries[0] : null;

		// The row's name for screen readers and the automation channel.
		public override string ToString() => Title;

		public Visibility CoverVisibility => Entries.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string Glyph => Kind switch
		{
			SuggestionKind.Copy or SuggestionKind.Duplicate => "",
			SuggestionKind.Question => "",
			SuggestionKind.Unknown => "",
			SuggestionKind.SamePerson => "\uE716",
			SuggestionKind.Filed => "",
			SuggestionKind.GroupPictures => "",
			SuggestionKind.NeedsHome => "",
			SuggestionKind.WrongFolder => "\uE8DE",
			SuggestionKind.ReadyToMove => "\uE8B5",
			SuggestionKind.FolderToDo => "\uE9D5",
			_ => "",
		};

		// ---- Sections: the list shows them in this order, each under a quiet header ----

		public int SectionRank => Kind switch
		{
			SuggestionKind.FolderToDo => -1,
			SuggestionKind.Copy or SuggestionKind.Duplicate => 0,
			SuggestionKind.Question => 1,
			SuggestionKind.ReadyToMove => 2,
			SuggestionKind.WrongFolder => 3,
			SuggestionKind.Unknown or SuggestionKind.SamePerson => 4,
			SuggestionKind.Filed => 5,
			SuggestionKind.GroupPictures => 6,
			SuggestionKind.NeedsHome => 7,
			_ => 8,
		};

		public string SectionTitle => SectionRank switch
		{
			0 => Strings.MediaMindInbox_SectionCopies.GetLocalizedResource(),
			1 => Strings.MediaMindInbox_SectionQuestions.GetLocalizedResource(),
			2 => Strings.MediaMindInbox_SectionReady.GetLocalizedResource(),
			3 => Strings.MediaMindInbox_SectionWrongFolder.GetLocalizedResource(),
			4 => Strings.MediaMindInbox_SectionUnknown.GetLocalizedResource(),
			5 => Strings.MediaMindInbox_SectionFiled.GetLocalizedResource(),
			6 => Strings.MediaMindInbox_SectionGroups.GetLocalizedResource(),
			7 => Strings.MediaMindInbox_SectionHome.GetLocalizedResource(),
			-1 => Strings.MediaMindInbox_SectionToDo.GetLocalizedResource(),
			_ => Strings.MediaMindInbox_SectionFolderCheck.GetLocalizedResource(),
		};

		private bool showSectionHeader;
		public bool ShowSectionHeader
		{
			get => showSectionHeader;
			set
			{
				if (SetProperty(ref showSectionHeader, value))
					OnPropertyChanged(nameof(SectionHeaderVisibility));
			}
		}

		public Visibility SectionHeaderVisibility => ShowSectionHeader ? Visibility.Visible : Visibility.Collapsed;

		// ---- What an answer for the whole row is doing: on the row and in the answers column ----

		private string busyText = string.Empty;
		public string BusyText
		{
			get => busyText;
			private set
			{
				if (SetProperty(ref busyText, value))
					RaiseState();
			}
		}

		private string doneText = string.Empty;
		public string DoneText
		{
			get => doneText;
			private set
			{
				if (SetProperty(ref doneText, value))
					RaiseState();
			}
		}

		private string errorText = string.Empty;
		public string ErrorText
		{
			get => errorText;
			private set
			{
				if (SetProperty(ref errorText, value))
					RaiseState();
			}
		}

		public bool IsBusy => BusyText.Length > 0;

		public bool CanAct => !IsBusy;

		public Visibility BusyVisibility => IsBusy ? Visibility.Visible : Visibility.Collapsed;

		public Visibility DoneVisibility => DoneText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ErrorVisibility => ErrorText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		// The job an answer started, until it ends.
		public string? JobId { get; set; }

		public string DoneAfterJob { get; set; } = string.Empty;

		public void ShowBusy(string text)
		{
			ErrorText = string.Empty;
			DoneText = string.Empty;
			BusyText = text;
		}

		public void ShowDone(string text)
		{
			ErrorText = string.Empty;
			BusyText = string.Empty;
			DoneText = text;
		}

		public void ShowError(string text)
		{
			BusyText = string.Empty;
			DoneText = string.Empty;
			ErrorText = text;
		}

		public void ClearState()
		{
			BusyText = string.Empty;
			DoneText = string.Empty;
			ErrorText = string.Empty;
		}

		private void RaiseState()
		{
			OnPropertyChanged(nameof(IsBusy));
			OnPropertyChanged(nameof(CanAct));
			OnPropertyChanged(nameof(BusyVisibility));
			OnPropertyChanged(nameof(DoneVisibility));
			OnPropertyChanged(nameof(ErrorVisibility));
		}

		public void RaiseDetail()
			=> OnPropertyChanged(nameof(Detail));

		private static string F(string key, params object?[] args)
			=> Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);

		public static string When(DateTimeOffset at)
		{
			var local = at.ToLocalTime();
			return local.Date == DateTime.Today ? local.ToString("t") : local.ToString("g");
		}
	}
}
