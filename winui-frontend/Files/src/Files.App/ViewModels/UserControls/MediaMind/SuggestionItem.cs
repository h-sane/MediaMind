// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	public enum SuggestionKind
	{
		Duplicate,
		PendingMatch,
		Consistency,
		Filed,
		UnknownGroup,
		Copy,
		GroupPictures,
		NeedsHome,
	}

	// A single card in the Suggestions inbox. The action buttons in SuggestionsPane call back
	// into SuggestionsViewModel with the ids carried here (mirrors PeopleViewModel's
	// plain-method-not-RelayCommand idiom). Fields that never change are set once at
	// construction; the rest (thumbnails, the action's progress, the typed name) notify.
	public sealed partial class SuggestionItem(SuggestionKind kind, string libraryId, string header, string subText, long duplicateFlagId = 0, long personId = 0, long bindingId = 0, long fileId = 0) : ObservableObject
	{
		public SuggestionKind Kind { get; } = kind;

		public string LibraryId { get; } = libraryId;

		public string Header { get; } = header;

		public string SubText { get; } = subText;

		public Visibility SubTextVisibility => string.IsNullOrEmpty(SubText) ? Visibility.Collapsed : Visibility.Visible;

		public long DuplicateFlagId { get; } = duplicateFlagId;

		public long PersonId { get; } = personId;

		public long BindingId { get; } = bindingId;

		public long FileId { get; } = fileId;

		// Inbox cards: the id the inbox API knows the batch, group or copy by.
		public long InboxId { get; private init; }

		// Copy cards: the picture that just arrived and the one already there (absolute paths).
		public string Path { get; private init; } = string.Empty;

		public string OtherPath { get; private init; } = string.Empty;

		// Home-folder cards: the person's name, as the user typed it.
		public string PersonName { get; private init; } = string.Empty;

		// Filed cards: the folder the pictures went to.
		public string DestFolder { get; private init; } = string.Empty;

		public bool CanUndo { get; private init; }

		// Copy cards: "Exact copy" or "Looks the same"; the tooltip carries the full path.
		public string ExtraText { get; private init; } = string.Empty;

		public Visibility ExtraTextVisibility => string.IsNullOrEmpty(ExtraText) ? Visibility.Collapsed : Visibility.Visible;

		public string ExtraTooltip { get; private init; } = string.Empty;

		// The full text behind a trimmed line: the other copy's whole path, else the line itself.
		public string SubTooltip => ExtraTooltip.Length > 0 ? ExtraTooltip : SubText;

		// A row of small pictures: the filed pictures, or the faces of an unknown group.
		public IReadOnlyList<SuggestionThumb> Thumbs { get; private init; } = [];

		public SuggestionThumb? NewThumb { get; private init; }

		public SuggestionThumb? ExistingThumb { get; private init; }

		// Consistency cards only (ADR-0010 ranking): true when this outlier's folder
		// contains a different named person's file, so it's likely misfiled rather
		// than just an unrecognized/ambiguous face.
		public bool HasLikelyPerson { get; private init; }

		// PendingMatch (grouped-by-person) only: every pending_matches row folded
		// into this one card, for the bulk confirm/reject on PendingReviewPage.
		public IReadOnlyList<long> PendingMatchIds { get; private init; } = [];

		// The "is this the same person?" comparison pair: the person's own face (from
		// another folder when this one has none yet), and one representative face from
		// the uncertain candidates. Home-folder cards show the person's face too.
		private BitmapImage? personThumbnail;
		public BitmapImage? PersonThumbnail
		{
			get => personThumbnail;
			private set => SetProperty(ref personThumbnail, value);
		}

		private BitmapImage? candidateThumbnail;
		public BitmapImage? CandidateThumbnail
		{
			get => candidateThumbnail;
			private set => SetProperty(ref candidateThumbnail, value);
		}

		private long pendingCandidateFaceId;
		private long? pendingSampleFaceId;

		// Same card as last refresh: kept (thumbnails and scroll position stay) instead of rebuilt.
		public string Key => Kind switch
		{
			SuggestionKind.Duplicate => $"dup:{LibraryId}:{DuplicateFlagId}",
			SuggestionKind.PendingMatch => $"pending:{LibraryId}:{PersonId}",
			SuggestionKind.Consistency => $"check:{LibraryId}:{FileId}",
			SuggestionKind.GroupPictures => $"groups:{LibraryId}",
			SuggestionKind.NeedsHome => $"home:{PersonName.ToLowerInvariant()}",
			_ => $"{Kind}:{InboxId}",
		};

		public string Signature => $"{Header}|{SubText}|{CanUndo}";

		// ---- Sections: the panel lists cards in this order, each section under a quiet header ----

		public int SectionRank => Kind switch
		{
			SuggestionKind.Filed => 0,
			SuggestionKind.PendingMatch => 1,
			SuggestionKind.UnknownGroup => 2,
			SuggestionKind.Copy => 3,
			SuggestionKind.Duplicate => 3,
			SuggestionKind.GroupPictures => 4,
			SuggestionKind.NeedsHome => 5,
			_ => 6,
		};

		public string SectionTitle => SectionRank switch
		{
			0 => "MediaMindInbox_SectionFiled".GetLocalizedResource(),
			1 => "MediaMindInbox_SectionQuestions".GetLocalizedResource(),
			2 => "MediaMindInbox_SectionUnknown".GetLocalizedResource(),
			3 => "MediaMindInbox_SectionCopies".GetLocalizedResource(),
			4 => "MediaMindInbox_SectionGroups".GetLocalizedResource(),
			5 => "MediaMindInbox_SectionHome".GetLocalizedResource(),
			_ => "MediaMindInbox_SectionFolderCheck".GetLocalizedResource(),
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

		// ---- What the card's last action is doing: pending, done or failed, on the card itself ----

		// The background job an action started (an undo), until it ends.
		public string? JobId { get; set; }

		// What the card says when that job succeeds.
		public string DoneAfterJob { get; set; } = string.Empty;

		private string busyText = string.Empty;
		public string BusyText
		{
			get => busyText;
			private set
			{
				if (SetProperty(ref busyText, value))
				{
					OnPropertyChanged(nameof(BusyVisibility));
					OnPropertyChanged(nameof(ActionsVisibility));
				}
			}
		}

		private string doneText = string.Empty;
		public string DoneText
		{
			get => doneText;
			private set
			{
				if (SetProperty(ref doneText, value))
				{
					OnPropertyChanged(nameof(DoneVisibility));
					OnPropertyChanged(nameof(ActionsVisibility));
				}
			}
		}

		private string errorText = string.Empty;
		public string ErrorText
		{
			get => errorText;
			private set
			{
				if (SetProperty(ref errorText, value))
					OnPropertyChanged(nameof(ErrorVisibility));
			}
		}

		public Visibility BusyVisibility => BusyText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility DoneVisibility => DoneText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ErrorVisibility => ErrorText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		// Buttons are hidden while an action runs and after it worked; after a failure they stay, to try again.
		public Visibility ActionsVisibility => BusyText.Length == 0 && DoneText.Length == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility UndoVisibility => CanUndo ? Visibility.Visible : Visibility.Collapsed;

		public bool HasState => BusyText.Length > 0 || DoneText.Length > 0 || ErrorText.Length > 0;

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

		// Unknown-face cards: the name being typed.
		private string nameText = string.Empty;
		public string NameText
		{
			get => nameText;
			set
			{
				if (SetProperty(ref nameText, value ?? string.Empty))
					OnPropertyChanged(nameof(CanName));
			}
		}

		public bool CanName => NameText.Trim().Length > 0;

		// ---- Factories ----

		public static SuggestionItem ForDuplicate(string libraryId, DuplicateFlag flag) =>
			new(
				SuggestionKind.Duplicate,
				libraryId,
				header: SystemIO.Path.GetFileName(flag.Path),
				subText: Utils.MediaMind.Counts.Format(Strings.MediaMind_DuplicateOf.GetLocalizedResource(), SystemIO.Path.GetFileName(flag.MatchPath)),
				duplicateFlagId: flag.Id);

		// One card per person with unresolved candidates — not one per pending_matches
		// row — so the reviewer sees "38 more photos or videos for Poppy", not 38
		// separate rows. personSampleFaceId is that person's own reference face
		// (null if they don't have one yet); matches is every pending row for them.
		// The folder is named: the same person can be asked about in several folders.
		public static SuggestionItem ForPendingMatchGroup(string libraryId, string libraryName, string personName, long personId, long? personSampleFaceId, IReadOnlyList<PendingMatch> matches) =>
			new(
				SuggestionKind.PendingMatch,
				libraryId,
				header: personName,
				subText: Utils.MediaMind.Counts.Format(Strings.MediaMind_PendingMatchCountIn.GetLocalizedResource(), matches.Count, libraryName),
				personId: personId)
			{
				PendingMatchIds = matches.Select(m => m.Id).ToList(),
				pendingCandidateFaceId = matches.OrderByDescending(m => m.Confidence).First().FaceId,
				pendingSampleFaceId = personSampleFaceId,
			};

		public static SuggestionItem ForConsistencyOutlier(string libraryId, long personId, FolderBinding binding, OutlierFile file) =>
			new(
				SuggestionKind.Consistency,
				libraryId,
				header: SystemIO.Path.GetFileName(file.Path),
				subText: string.IsNullOrEmpty(file.LikelyPersonName)
					? Utils.MediaMind.Counts.Format(Strings.MediaMind_OutlierInFolder.GetLocalizedResource(), binding.FolderRel)
					: Utils.MediaMind.Counts.Format(Strings.MediaMind_OutlierLooksLike.GetLocalizedResource(), file.LikelyPersonName),
				personId: personId,
				bindingId: binding.Id,
				fileId: file.FileId)
			{
				HasLikelyPerson = !string.IsNullOrEmpty(file.LikelyPersonName),
			};

		// "4 pictures moved to Kestrel's folder": the pictures a watched folder's arrivals were filed.
		public static SuggestionItem ForFiled(InboxFiled filed)
		{
			var folderName = Utils.MediaMind.WatchedFolders.FolderName(filed.DestFolder);
			var text = filed.PersonNames.Count == 1
				? Text("MediaMindInbox_FiledOne", filed.Count, filed.PersonNames[0])
				: Text("MediaMindInbox_FiledMany", filed.Count, folderName);
			return new(SuggestionKind.Filed, filed.LibraryId, text, When(filed.At))
			{
				InboxId = filed.Id,
				DestFolder = filed.DestFolder,
				CanUndo = filed.CanUndo,
				Thumbs = filed.SamplePaths.Take(6).Select(p => SuggestionThumb.ForFile(p, 160)).ToList(),
			};
		}

		public static SuggestionItem ForUnknownGroup(InboxUnknownGroup group) =>
			new(SuggestionKind.UnknownGroup, string.Empty, Text("MediaMindInbox_UnknownText", group.FileCount), When(group.At))
			{
				InboxId = group.Id,
				Thumbs = group.Faces.Take(12).Select(f => SuggestionThumb.ForFace(f.LibraryId, f.FaceId, 128)).ToList(),
			};

		public static SuggestionItem ForCopy(InboxCopy copy) =>
			new(SuggestionKind.Copy, copy.LibraryId, SystemIO.Path.GetFileName(copy.Path), Text("MediaMindInbox_CopyIn", copy.OtherFolder))
			{
				InboxId = copy.Id,
				Path = copy.Path,
				OtherPath = copy.OtherPath,
				ExtraText = Text(copy.Kind == "exact" ? "MediaMindInbox_CopyExact" : "MediaMindInbox_CopyLookalike"),
				ExtraTooltip = copy.OtherPath,
				NewThumb = SuggestionThumb.ForFile(copy.Path, 320),
				ExistingThumb = SuggestionThumb.ForFile(copy.OtherPath, 320),
			};

		public static SuggestionItem ForGroupPictures(InboxGroupPictures group) =>
			new(SuggestionKind.GroupPictures, group.LibraryId, Text("MediaMindInbox_GroupText", group.Count, group.LibraryName), string.Empty);

		public static SuggestionItem ForNeedsHome(InboxNeedsHome home) =>
			new(SuggestionKind.NeedsHome, home.LibraryId, Text("MediaMindInbox_HomeTitle", home.Name), Text("MediaMindInbox_HomeText", home.Count, home.Name), personId: home.PersonId)
			{
				PersonName = home.Name,
			};

		private static string Text(string key, params object?[] args)
			=> Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);

		private static string When(double unixSeconds)
		{
			var time = DateTimeOffset.FromUnixTimeSeconds((long)unixSeconds).ToLocalTime();
			return time.Date == DateTime.Today ? time.ToString("t") : time.ToString("g");
		}

		// Called once the card is on screen (UI thread): the pictures load then, not while the list is built.
		public void StartLoading()
		{
			foreach (var thumb in Thumbs)
				_ = thumb.LoadAsync();
			if (NewThumb is not null)
				_ = NewThumb.LoadAsync();
			if (ExistingThumb is not null)
				_ = ExistingThumb.LoadAsync();
			if (Kind == SuggestionKind.PendingMatch)
				_ = LoadPendingThumbnailsAsync();
			if (Kind == SuggestionKind.NeedsHome)
				_ = LoadPersonThumbnailAsync();
		}

		private async Task LoadPersonThumbnailAsync()
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;

				var bitmap = await SuggestionThumbnails.DecodeAsync(await engine.Api.PeopleView.PersonThumbnailAsync(LibraryId, PersonId, 128));
				if (bitmap is not null)
					PersonThumbnail = bitmap;
			}
			// Best-effort: the card keeps the initials.
			catch (Exception)
			{
			}
		}

		private async Task LoadPendingThumbnailsAsync()
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;

				var candidateBytes = await engine.Api.Persons.FaceThumbnailAsync(LibraryId, pendingCandidateFaceId, 128);
				var candidateBitmap = await SuggestionThumbnails.DecodeAsync(candidateBytes);
				if (candidateBitmap is not null)
					CandidateThumbnail = candidateBitmap;

				// No face of them in this folder yet: the engine takes one from another folder.
				var personBytes = pendingSampleFaceId is long sampleFaceId
					? await engine.Api.Persons.FaceThumbnailAsync(LibraryId, sampleFaceId, 128)
					: await engine.Api.PeopleView.PersonThumbnailAsync(LibraryId, PersonId, 128);
				var personBitmap = await SuggestionThumbnails.DecodeAsync(personBytes);
				if (personBitmap is not null)
					PersonThumbnail = personBitmap;
			}
			// Thumbnail loading is best-effort; the card just shows its fallback glyph.
			catch (Exception)
			{
			}
		}
	}
}
