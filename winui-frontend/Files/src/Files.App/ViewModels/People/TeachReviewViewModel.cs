// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.UI;

namespace Files.App.ViewModels.People
{
	// MediaMind: the "Needs your check" tab of Who's who — faces the sort was not sure
	// about (pending_matches). Each is decided against the whole original picture, not a
	// small crop: Yes (it becomes one more example), No, or It's someone else.
	public sealed partial class TeachReviewViewModel : ObservableObject
	{
		private readonly string libraryId;
		private readonly Func<long?, IEnumerable<TeachFaceTileViewModel>> examplesOf;
		private readonly Action<long, long?, string?> onDecided;
		private readonly Action<string> onFileDeleted;
		private readonly Action<long> onFaceIgnored;
		private readonly Action onWriting;
		private readonly Action onWritten;
		private long previewFaceId;
		private bool removing;

		public ObservableCollection<TeachReviewItemViewModel> Items { get; } = [];

		// Two or more cards chosen: their faces side by side in place of the one picture, so a
		// wrong one stands out and can be left out before the rest are answered together.
		public ObservableCollection<TeachReviewItemViewModel> Chosen { get; } = [];

		public bool IsChoosingMany => Chosen.Count > 1;

		public bool IsChoosing => IsChoosingMany || Picked is not null;

		public Visibility ManyVisibility => IsChoosingMany ? Visibility.Visible : Visibility.Collapsed;

		public Visibility SingleVisibility => IsChoosingMany ? Visibility.Collapsed : Visibility.Visible;

		// Every card asking about the person on the current one.
		public IReadOnlyList<TeachReviewItemViewModel> SamePerson => Current is null
			? []
			: Items.Where(i => i.Match.PersonId == Current.Match.PersonId).ToList();

		public string SelectAllText => IsChoosingMany
			? Strings.MediaMind_ReviewClearSelection.GetLocalizedResource()
			: Current is null
				? string.Empty
				: Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewSelectAll.GetLocalizedResource(), SamePerson.Count, Current.Match.PersonName);

		public Visibility SelectAllVisibility => IsChoosingMany || SamePerson.Count > 1 ? Visibility.Visible : Visibility.Collapsed;

		private void RaiseSelectAll()
		{
			OnPropertyChanged(nameof(SelectAllText));
			OnPropertyChanged(nameof(SelectAllVisibility));
		}

		private void ShowChosen(IReadOnlyList<TeachReviewItemViewModel> items)
		{
			var wasMany = IsChoosingMany;
			IReadOnlyList<TeachReviewItemViewModel> many = items.Count > 1 ? items : [];
			foreach (var gone in Chosen.Except(many).ToList())
				Chosen.Remove(gone);
			foreach (var item in many.Except(Chosen).ToList())
				Chosen.Add(item);
			if (IsChoosingMany)
				Picked = null;
			if (wasMany != IsChoosingMany)
			{
				OnPropertyChanged(nameof(IsChoosingMany));
				OnPropertyChanged(nameof(ManyVisibility));
				OnPropertyChanged(nameof(SingleVisibility));
			}
			OnPropertyChanged(nameof(QuestionText));
			OnPropertyChanged(nameof(DetailText));
			RaiseSelectAll();
		}

		// Answered cards leave the queue one at a time, and the list reports a new selection after
		// each; without this every one of them would be loaded as the card on screen.
		private void Remove(IReadOnlyList<TeachReviewItemViewModel> cards)
		{
			removing = true;
			try
			{
				foreach (var card in cards)
					Items.Remove(card);
			}
			finally
			{
				removing = false;
			}
			OnPropertyChanged(nameof(CountText));
		}

		public ObservableCollection<TeachFaceTileViewModel> CandidateExamples { get; } = [];

		public FileFacesViewModel FileFaces { get; } = new();

		// A face of the file other than the one asked about, clicked to be named here.
		private FileFaceViewModel? picked;
		private FileFaceViewModel? Picked
		{
			get => picked;
			set
			{
				if (!SetProperty(ref picked, value))
					return;
				OnPropertyChanged(nameof(QuestionText));
				OnPropertyChanged(nameof(CanAnswer));
			}
		}

		// Yes and No answer the question, so they wait while another face is picked.
		public bool CanAnswer => CanDecide && Picked is null;

		// Who else the face looks most like: one click (or 1-5) says it's them.
		public ClosestPeople Finder { get; }

		public ObservableCollection<TeachPickPerson> Closest => Finder.Items;

		private TeachReviewItemViewModel? current;
		public TeachReviewItemViewModel? Current
		{
			get => current;
			private set
			{
				if (SetProperty(ref current, value))
				{
					Picked = null;
					videoFailed = false;
					OnPropertyChanged(nameof(VideoNote));
					OnPropertyChanged(nameof(VideoNoteVisibility));
					OnPropertyChanged(nameof(CanDecide));
					OnPropertyChanged(nameof(CanAnswer));
					OnPropertyChanged(nameof(QuestionText));
					OnPropertyChanged(nameof(YesText));
					OnPropertyChanged(nameof(DeleteText));
					OnPropertyChanged(nameof(DetailText));
					OnPropertyChanged(nameof(ExamplesHeader));
					OnPropertyChanged(nameof(PreviewVisibility));
					OnPropertyChanged(nameof(ImageVisibility));
					OnPropertyChanged(nameof(PlayerVisibility));
					OnPropertyChanged(nameof(DoneVisibility));
				}
			}
		}

		private IReadOnlyList<TeachReviewItemViewModel> selection = [];

		private BitmapImage? preview;
		public BitmapImage? Preview
		{
			get => preview;
			private set => SetProperty(ref preview, value);
		}

		private bool isPreviewLoading;
		public bool IsPreviewLoading
		{
			get => isPreviewLoading;
			private set => SetProperty(ref isPreviewLoading, value);
		}

		private string previewError = string.Empty;
		public string PreviewError
		{
			get => previewError;
			private set
			{
				if (SetProperty(ref previewError, value))
					OnPropertyChanged(nameof(PreviewErrorVisibility));
			}
		}

		public Visibility PreviewErrorVisibility => PreviewError.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		// Videos play in the preview (the page owns the player); photos show the outlined picture,
		// and so does a video Windows can't decode (e.g. 10-bit H.264): the frame the face came from.
		private bool videoFailed;

		public Visibility ImageVisibility => Current?.IsVideo == true && !videoFailed ? Visibility.Collapsed : Visibility.Visible;

		public Visibility PlayerVisibility => Current?.IsVideo == true && !videoFailed ? Visibility.Visible : Visibility.Collapsed;

		public string VideoNote => videoFailed ? Strings.MediaMind_ReviewVideoFallback.GetLocalizedResource() : string.Empty;

		public Visibility VideoNoteVisibility => videoFailed ? Visibility.Visible : Visibility.Collapsed;

		public Visibility PreviewVisibility => Current is null ? Visibility.Collapsed : Visibility.Visible;

		public Visibility DoneVisibility => Current is null ? Visibility.Visible : Visibility.Collapsed;

		public bool CanDecide => Current is not null;

		public string QuestionText => Current is null
			? string.Empty
			: IsChoosingMany
				? Chosen.All(i => i.Match.PersonId == Chosen[0].Match.PersonId)
					? Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewManyQuestion.GetLocalizedResource(), Chosen[0].Match.PersonName)
					: Strings.MediaMind_ReviewManyMixed.GetLocalizedResource()
			: Picked is null
				? Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewQuestion.GetLocalizedResource(), Current.Match.PersonName)
				: Picked.Face.Name is { } named
					? Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewNotThem.GetLocalizedResource(), named)
					: Strings.MediaMind_ReviewWhoIsThis.GetLocalizedResource();

		public string YesText => selection.Count > 1
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewYesMany.GetLocalizedResource(), selection.Count)
			: Strings.MediaMind_ReviewYes.GetLocalizedResource();

		public string DeleteText
		{
			get
			{
				var files = SelectedFiles().Count;
				return files > 1
					? Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewDeleteMany.GetLocalizedResource(), files)
					: Strings.MediaMind_ReviewDelete.GetLocalizedResource();
			}
		}

		// Distinct files behind the selected faces (one photo can hold several faces).
		public IReadOnlyList<string> SelectedFiles()
		{
			var targets = selection.Count > 0 ? selection : Current is null ? [] : [Current];
			return targets.Select(t => t.Match.AbsPath).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
		}

		public string DetailText => Current is null
			? string.Empty
			: IsChoosingMany
				? Strings.MediaMind_ReviewManyHint.GetLocalizedResource()
			: !Current.IsVideo
				? Current.FileName
				: Current.ExtraFrames > 0
					? Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewFromVideoFrames.GetLocalizedResource(), Current.FileName, Current.ExtraFrames + 1)
					: Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewFromVideo.GetLocalizedResource(), Current.FileName);

		public string ExamplesHeader => Current is null
			? string.Empty
			: Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewExamplesOf.GetLocalizedResource(), Current.Match.PersonName);

		public string CountText => Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewRemaining.GetLocalizedResource(), Items.Count);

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

		public Visibility ErrorVisibility => ErrorText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public TeachReviewViewModel(string libraryId, Func<long?, IEnumerable<TeachFaceTileViewModel>> examplesOf, Action<long, long?, string?> onDecided, Action<string> onFileDeleted, Action<long> onFaceIgnored,
			Action onWriting, Action onWritten)
		{
			this.onWriting = onWriting;
			this.onWritten = onWritten;
			this.onFaceIgnored = onFaceIgnored;
			this.libraryId = libraryId;
			this.examplesOf = examplesOf;
			Finder = new ClosestPeople(libraryId, examplesOf);
			this.onDecided = onDecided;
			this.onFileDeleted = onFileDeleted;
			PropertyChanged += (_, e) =>
			{
				if (e.PropertyName is nameof(CountText) or nameof(Current))
					RaiseSelectAll();
			};
		}

		// One soft colour per person, so a run of the same name reads at a glance and the switch
		// to the next person is noticed without reading. Muted mid-tones that sit on both themes.
		private static readonly Color[] PersonTints =
		[
			Color.FromArgb(255, 0xF0, 0x62, 0x92), // rose
			Color.FromArgb(255, 0x4D, 0xB6, 0xAC), // teal
			Color.FromArgb(255, 0xFF, 0xB7, 0x4D), // amber
			Color.FromArgb(255, 0x95, 0x75, 0xCD), // violet
			Color.FromArgb(255, 0x4F, 0xC3, 0xF7), // sky
			Color.FromArgb(255, 0xAE, 0xD5, 0x81), // lime
			Color.FromArgb(255, 0xFF, 0x8A, 0x65), // coral
			Color.FromArgb(255, 0x79, 0x86, 0xCB), // indigo
		];

		// A person's colour, by their place among the library's people (ordered by id), so the
		// queue and the viewer's name buttons agree.
		public static Color TintOf(long personId, IReadOnlyList<long> people)
		{
			var i = 0;
			while (i < people.Count && people[i] != personId)
				i++;
			return PersonTints[i % PersonTints.Length];
		}

		// A fresh queue is grouped by person, the person with the most questions first, so answers
		// come in long runs of one name; within a person the likeliest match comes first (the
		// server's order). A finished sort regroups it (it changes who many questions suggest; 2026-10-11:
		// kept order mixed the runs). Other reloads (an answer, a delete) keep that order and the card
		// on screen: settled questions leave, a question about
		// the same face is updated where it stands (a new name can change who it suggests), and
		// new questions join at the end (2026-10-04: re-grouping on every reload moved the list).
		public void Load(IEnumerable<PendingMatch> matches, IReadOnlyList<long> people, bool keepOrder = true)
		{
			var list = matches.ToList();
			var counts = list.GroupBy(m => m.PersonId).ToDictionary(g => g.Key, g => g.Count());
			var fresh = list.OrderByDescending(m => counts[m.PersonId]).ThenBy(m => m.PersonId).ToList();
			if (!keepOrder || Items.Count == 0)
			{
				// Regrouped after a sort: the card on screen stays on screen.
				var shownFace = Current?.Match.FaceId;
				Items.Clear();
				foreach (var m in fresh)
					Items.Add(new TeachReviewItemViewModel(libraryId, m, TintOf(m.PersonId, people)));
				OnPropertyChanged(nameof(CountText));
				var shown = shownFace is long face ? Items.FirstOrDefault(i => i.FaceIds.Contains(face)) : null;
				Select(shown is not null ? [shown] : Items.Count > 0 ? [Items[0]] : []);
				return;
			}

			// Each face of a question (its folded frames too) finds the question that now asks about it.
			var byFace = new Dictionary<long, PendingMatch>();
			foreach (var m in fresh)
				foreach (var face in (IEnumerable<long>)[m.FaceId, .. m.FoldedFaceIds ?? []])
					byFace.TryAdd(face, m);

			var placed = new HashSet<long>();
			var current = Current;
			var currentIndex = current is null ? -1 : Items.IndexOf(current);
			var askedFace = current?.Match.FaceId;
			var askedPerson = current?.Match.PersonId;
			foreach (var item in Items.ToList())
			{
				var match = item.FaceIds.Select(f => byFace.GetValueOrDefault(f))
					// A rescan reuses face ids, so an id alone can now mean another file.
					.FirstOrDefault(m => m is not null && m.Path == item.Match.Path);
				if (match is null || !placed.Add(match.Id))
					Items.Remove(item);
				else
					item.Update(match, TintOf(match.PersonId, people));
			}
			foreach (var m in fresh.Where(m => !placed.Contains(m.Id)))
				Items.Add(new TeachReviewItemViewModel(libraryId, m, TintOf(m.PersonId, people)));
			OnPropertyChanged(nameof(CountText));

			if (current is not null && Items.Contains(current))
			{
				if (current.Match.FaceId == askedFace && current.Match.PersonId == askedPerson)
				{
					// A sort may have named more faces of this file meanwhile.
					_ = FileFaces.LoadAsync(libraryId, askedFace);
					return;
				}
				// Same card, a new question about it: show its picture, name and colour afresh.
				Current = null;
				Select([current]);
				return;
			}
			var next = Items.Count == 0 ? null : Items[Math.Clamp(currentIndex, 0, Items.Count - 1)];
			Select(next is null ? [] : [next]);
		}


		// The page mirrors the queue list's selection here; the first selected item is previewed.
		public void Select(IReadOnlyList<TeachReviewItemViewModel> items)
		{
			if (removing)
				return;
			selection = items;
			ShowChosen(items);
			OnPropertyChanged(nameof(YesText));
			OnPropertyChanged(nameof(DeleteText));
			var next = items.Count > 0 ? items[0] : null;
			if (next == Current)
				return;
			Current = next;
			CandidateExamples.Clear();
			if (next is not null)
			{
				foreach (var e in examplesOf(next.Match.PersonId).Take(ExampleCount))
				{
					e.EnsureThumbnail();
					CandidateExamples.Add(e);
				}
				if (CandidateExamples.Count < ExampleCount && next.Match.PersonName is { } name)
					_ = AddExamplesElsewhereAsync(next, name);
			}
			_ = Finder.LoadAsync(next?.Match.FaceId);
			_ = FileFaces.LoadAsync(libraryId, next?.Match.FaceId);
			_ = LoadPreviewAsync(next, false);
		}

		private const int ExampleCount = 6;

		private async Task AddExamplesElsewhereAsync(TeachReviewItemViewModel item, string name)
		{
			if (await Finder.ElsewhereAsync(name) is not { } tiles || Current != item)
				return;
			foreach (var t in tiles.Take(ExampleCount - CandidateExamples.Count))
			{
				t.EnsureThumbnail();
				CandidateExamples.Add(t);
			}
		}

		// "It's someone else" with a name from the closest row or the list. Someone not yet a person
		// of this folder is made one by name, with this face as their first example here.
		public Task PickAsync(TeachPickPerson person)
			=> Picked is { } face ? NameFaceAsync(face, person.PersonId, person.Name)
				: person.PersonId is long id ? SomeoneElseAsync(id, person.Name) : SomeoneNewAsync(person.Name);

		// A face in "People in this video" was clicked: the answers are about it until the asked
		// one is clicked again. The page moves a video to it; a picture outlines it here.
		public void PickFace(FileFaceViewModel face)
		{
			if (Current is not { } item)
				return;
			FileFaces.Select(face);
			Picked = face.IsAsked ? null : face;
			var faceId = Picked?.Face.FaceId ?? item.Match.FaceId;
			_ = Finder.LoadAsync(faceId);
			if (!item.IsVideo || videoFailed)
				_ = ShowFrameAsync(faceId);
		}

		private async Task NameFaceAsync(FileFaceViewModel face, long? personId, string name)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (Current is not { } item || engine.Api is null)
				return;
			ErrorText = string.Empty;
			onWriting();
			try
			{
				var ids = face.Face.FaceIds;
				var person = (await engine.Api.Teach.AddExamplesAsync(libraryId, ids, personId, personId is null ? name : null)).PersonId;
				foreach (var id in ids)
					onDecided(id, person, name);
				// Naming a face also answers any question waiting about it.
				foreach (var other in Items.Where(i => i != item && i.FaceIds.Any(ids.Contains)).ToList())
					Items.Remove(other);
				OnPropertyChanged(nameof(CountText));
				BackToQuestion(item);
			}
			catch (Exception ex)
			{
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewDecideFailed.GetLocalizedResource(), ex.Message);
			}
			finally
			{
				onWritten();
			}
		}

		// After a face is removed in the strip: a question about it is settled, so its card goes and the
		// next one shows; a removed face the card was not asking about leaves the question as it is.
		public void AfterRemoved(IReadOnlyList<long> faceIds)
		{
			var gone = faceIds.ToHashSet();
			var settled = Items.Where(i => i.FaceIds.Any(gone.Contains)).ToList();
			if (settled.Count == 0)
			{
				AfterCorrection();
				return;
			}
			var index = Current is { } shown ? Items.IndexOf(shown) : 0;
			var askedGone = Current is { } asked && settled.Contains(asked);
			foreach (var item in settled)
				Items.Remove(item);
			OnPropertyChanged(nameof(CountText));
			if (!askedGone)
			{
				AfterCorrection();
				return;
			}
			Select(Items.Count == 0 ? [] : [Items[Math.Clamp(index, 0, Items.Count - 1)]]);
		}

		// After "Not them" in the strip: back to the question.
		public void AfterCorrection()
		{
			if (Current is { } item)
				BackToQuestion(item);
		}

		private void BackToQuestion(TeachReviewItemViewModel item)
		{
			if (Current != item)
				return;
			Picked = null;
			FileFaces.Select(null);
			_ = Finder.LoadAsync(item.Match.FaceId);
			_ = FileFaces.LoadAsync(libraryId, item.Match.FaceId);
			if (!item.IsVideo || videoFailed)
				_ = ShowFrameAsync(item.Match.FaceId);
		}

		private async Task IgnorePickedAsync(FileFaceViewModel face)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (Current is not { } item || engine.Api is null)
				return;
			ErrorText = string.Empty;
			onWriting();
			try
			{
				var ignored = new HashSet<long>();
				foreach (var faceId in face.Face.FaceIds.Where(id => !ignored.Contains(id)))
					foreach (var id in (await engine.Api.Persons.RejectFaceAsync(libraryId, faceId)).FaceIds)
						if (ignored.Add(id))
							onFaceIgnored(id);
				BackToQuestion(item);
			}
			catch (Exception ex)
			{
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewIgnoreFailed.GetLocalizedResource(), ex.Message);
			}
			finally
			{
				onWritten();
			}
		}

		private async Task LoadPreviewAsync(TeachReviewItemViewModel? item, bool videoFrame)
		{
			// The face the list already has, enlarged, until the whole picture is here: the pane is never empty.
			item?.EnsureThumbnail();
			Preview = Picked is null ? item?.Thumbnail : null;
			PreviewError = string.Empty;
			if (item is null || item.IsVideo && !videoFrame)
				return;
			await ShowFrameAsync(Picked?.Face.FaceId ?? item.Match.FaceId);
		}

		// The picture (or video frame) a face came from, with that face outlined.
		private async Task ShowFrameAsync(long faceId)
		{
			previewFaceId = faceId;
			PreviewError = string.Empty;
			IsPreviewLoading = true;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				var bytes = await engine.Api.Teach.FrameAsync(libraryId, faceId);
				var bitmap = await bytes.ToBitmapAsync();
				if (previewFaceId == faceId)
					Preview = bitmap;
			}
			catch (MediaMindApiException ex)
			{
				if (previewFaceId == faceId)
					PreviewError = ex.Message;
			}
			// Late is not broken: only a picture that cannot be read says so.
			catch (TimeoutException ex)
			{
				if (previewFaceId == faceId)
					PreviewError = ex.Message;
			}
			catch (Exception)
			{
				if (previewFaceId == faceId)
					PreviewError = Strings.MediaMind_ReviewPreviewFailed.GetLocalizedResource();
			}
			finally
			{
				if (previewFaceId == faceId)
					IsPreviewLoading = false;
			}
		}

		// The page's video player reports buffering here, so it shows on screen.
		public void ReportVideo(bool loading)
			=> IsPreviewLoading = loading;

		// The player could not decode the current video: show its detected frame instead.
		public void ReportVideoFailed()
		{
			if (Current is not { IsVideo: true } item || videoFailed)
				return;
			videoFailed = true;
			OnPropertyChanged(nameof(ImageVisibility));
			OnPropertyChanged(nameof(PlayerVisibility));
			OnPropertyChanged(nameof(VideoNote));
			OnPropertyChanged(nameof(VideoNoteVisibility));
			_ = LoadPreviewAsync(item, true);
		}

		public Task YesAsync() => DecideAsync("confirmed", null, null);

		public Task NoAsync() => DecideAsync("rejected", null, null);

		public Task SomeoneElseAsync(long personId, string name) => DecideAsync("confirmed", personId, name);

		// Someone not among this folder's people (another group, say): naming them makes them a
		// person here, and the name is recognised in every other folder that gets scanned.
		public Task SomeoneNewAsync(string name)
			=> string.IsNullOrWhiteSpace(name) ? Task.CompletedTask
				: Picked is { } face ? NameFaceAsync(face, null, name.Trim())
				: DecideAsync("confirmed", null, name.Trim(), async (api, targets) =>
				(await api.Teach.AddExamplesAsync(libraryId, targets.SelectMany(t => t.FaceIds).Distinct().ToList(), null, name.Trim())).PersonId);

		// Once `confirm` says yes, the cards go and the next face shows at once; `delete` (the app's
		// own delete, Recycle Bin where there is one) finishes in the background and returns true
		// only when the files are really gone. If it fails, the cards come back with the reason.
		public async Task DeleteSelectedFilesAsync(Func<IReadOnlyList<string>, Task<bool>> confirm, Func<IReadOnlyList<string>, Task<bool>> delete)
		{
			var files = SelectedFiles();
			if (files.Count == 0 || !await confirm(files))
				return;
			ErrorText = string.Empty;

			var gone = Items.Where(i => files.Contains(i.Match.AbsPath, StringComparer.OrdinalIgnoreCase)).ToList();
			if (gone.Count == 0)
				return;
			var positions = gone.Select(Items.IndexOf).ToList();
			var next = Items.Skip(positions[^1] + 1).FirstOrDefault(i => !gone.Contains(i))
				?? Items.FirstOrDefault(i => !gone.Contains(i));
			onWriting();
			try
			{
				Remove(gone);
				Select(next is null ? [] : [next]);

				try
				{
					if (!await delete(files))
						throw new SystemIO.IOException(Strings.MediaMind_ReviewDeleteStillThere.GetLocalizedResource());
					foreach (var f in files)
						onFileDeleted(f);
					// The files are gone: close their questions so they never come back.
					var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
					if (engine.Api is not null)
						await engine.Api.Pending.DecideAsync(libraryId, gone.Select(g => new PendingDecisionItem(g.Match.Id, "rejected", null, g.Match.FaceId, g.Match.PersonId)).ToList());
				}
				catch (Exception ex)
				{
					if (gone.Any(g => SystemIO.File.Exists(g.Match.AbsPath)))
					{
						for (var i = 0; i < gone.Count; i++)
							if (!Items.Contains(gone[i]))
								Items.Insert(Math.Min(positions[i], Items.Count), gone[i]);
						OnPropertyChanged(nameof(CountText));
						ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewDeleteFailed.GetLocalizedResource(), SystemIO.Path.GetFileName(files[0]), ex.Message);
					}
					else
						ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewDecideFailed.GetLocalizedResource(), ex.Message);
				}
			}
			finally
			{
				onWritten();
			}
		}

		// "Ignore face": only this face in this file (and its folded frames) stops counting, also
		// after rescans; the person and their other files are unaffected, and the file is untouched. Like delete, the card goes at once
		// and the server call follows; on failure the card comes back with the reason.
		public async Task IgnoreAsync()
		{
			if (Picked is { } face)
			{
				await IgnorePickedAsync(face);
				return;
			}
			var targets = selection.Count > 0 ? selection.ToList() : Current is null ? [] : [Current];
			if (targets.Count == 0)
				return;
			ErrorText = string.Empty;
			onWriting();
			try
			{
				var positions = targets.Select(Items.IndexOf).ToList();
				var next = Items.Skip(positions.Max() + 1).FirstOrDefault(i => !targets.Contains(i))
					?? Items.FirstOrDefault(i => !targets.Contains(i));
				Remove(targets);
				Select(next is null ? [] : [next]);

				var failed = new List<int>();
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				for (var i = 0; i < targets.Count; i++)
				{
					try
					{
						if (engine.Api is null)
							throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
						var ignored = new HashSet<long>();
						foreach (var faceId in targets[i].FaceIds.Where(id => !ignored.Contains(id)))
						{
							foreach (var id in (await engine.Api.Persons.RejectFaceAsync(libraryId, faceId)).FaceIds)
								if (ignored.Add(id))
									onFaceIgnored(id);
						}
					}
					catch (Exception ex)
					{
						failed.Add(i);
						ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewIgnoreFailed.GetLocalizedResource(), ex.Message);
					}
				}
				foreach (var i in failed)
					Items.Insert(Math.Min(positions[i], Items.Count), targets[i]);
				if (failed.Count > 0)
					OnPropertyChanged(nameof(CountText));
			}
			finally
			{
				onWritten();
			}
		}

		// "Ignore this file": the whole file stops counting, every face in it and for everyone, also
		// after rescans; it waits under Ignored files until the user moves it or stops ignoring it.
		// Every card from those files goes at once and the server call follows; on failure they come back.
		public async Task IgnoreFilesAsync(Action<IReadOnlyList<string>> ignored)
		{
			var targets = selection.Count > 0 ? selection.ToList() : Current is null ? [] : [Current];
			var paths = targets.Select(t => t.Match.Path).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
			if (paths.Count == 0)
				return;
			ErrorText = string.Empty;
			var gone = Items.Where(i => paths.Contains(i.Match.Path, StringComparer.OrdinalIgnoreCase)).ToList();
			if (gone.Count == 0)
				return;
			var positions = gone.Select(Items.IndexOf).ToList();
			var next = Items.Skip(positions.Max() + 1).FirstOrDefault(i => !gone.Contains(i))
				?? Items.FirstOrDefault(i => !gone.Contains(i));
			onWriting();
			try
			{
				Remove(gone);
				Select(next is null ? [] : [next]);
				try
				{
					var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
					if (engine.Api is null)
						throw new InvalidOperationException(Strings.MediaMind_ReviewEngineDown.GetLocalizedResource());
					await engine.Api.Teach.IgnoreFilesAsync(libraryId, paths);
					ignored(gone.Select(g => g.Match.AbsPath).Distinct(StringComparer.OrdinalIgnoreCase).ToList());
				}
				catch (Exception ex)
				{
					for (var i = 0; i < gone.Count; i++)
						if (!Items.Contains(gone[i]))
							Items.Insert(Math.Min(positions[i], Items.Count), gone[i]);
					OnPropertyChanged(nameof(CountText));
					ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewIgnoreFileFailed.GetLocalizedResource(), ex.Message);
				}
			}
			finally
			{
				onWritten();
			}
		}

		public void Skip()
		{
			if (Current is null || Items.Count < 2)
				return;
			var i = Items.IndexOf(Current);
			Select([Items[(i + 1) % Items.Count]]);
		}

		// `send` replaces the pending decision call and returns the person the faces went to.
		// The answered cards go and the next face shows at once; the engine is told behind, and
		// the cards come back with the reason if that fails.
		private async Task DecideAsync(string decision, long? reassignTo, string? reassignName,
			Func<MediaMindApiClient, List<TeachReviewItemViewModel>, Task<long>>? send = null)
		{
			var targets = selection.Count > 0 ? selection.ToList() : Current is null ? [] : [Current];
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (targets.Count == 0 || engine.Api is null)
				return;
			ErrorText = string.Empty;

			// One answer settles every question about that file and person (store/pending_repeats.py),
			// including the person it went to. Cards for them left on screen since the last load
			// (other frames, a question a re-sort moved) go now, not on the next reload.
			var settled = new HashSet<(string, long)>();
			foreach (var t in targets)
			{
				settled.Add((t.Match.Path, t.Match.PersonId));
				if (decision == "confirmed" && reassignTo.HasValue)
					settled.Add((t.Match.Path, reassignTo.Value));
			}
			var gone = Items.Where(i => targets.Contains(i) || settled.Contains((i.Match.Path, i.Match.PersonId))).ToList();
			var positions = gone.Select(Items.IndexOf).ToList();
			var nextIndex = Items.IndexOf(targets[^1]) + 1;
			var next = Items.Skip(nextIndex).FirstOrDefault(i => !gone.Contains(i))
				?? Items.FirstOrDefault(i => !gone.Contains(i));
			onWriting();
			try
			{
				Remove(gone);
				Select(next is null ? [] : [next]);

				if (send is not null)
					reassignTo = await send(engine.Api, targets);
				else
				{
					var result = await engine.Api.Pending.DecideAsync(libraryId,
						targets.Select(t => new PendingDecisionItem(t.Match.Id, decision, reassignTo, t.Match.FaceId, t.Match.PersonId)).ToList());
					// Nothing settled: the card was gone from the engine. Say so instead of
					// letting the card vanish as if answered (2026-12-14: answers that never landed).
					if (result.Updated == 0)
						throw new InvalidOperationException(Strings.MediaMind_ReviewNothingAnswered.GetLocalizedResource());
				}

				// The server decided the folded frames too; mirror them in the face grid.
				foreach (var t in targets)
					foreach (var faceId in t.FaceIds)
					{
						if (decision == "confirmed")
							onDecided(faceId, reassignTo ?? t.Match.PersonId, reassignName ?? t.Match.PersonName);
						else
							onDecided(faceId, null, null);
					}
			}
			catch (Exception ex)
			{
				for (var i = 0; i < gone.Count; i++)
					if (!Items.Contains(gone[i]))
						Items.Insert(Math.Clamp(positions[i], 0, Items.Count), gone[i]);
				OnPropertyChanged(nameof(CountText));
				ErrorText = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewDecideFailed.GetLocalizedResource(), ex.Message);
			}
			finally
			{
				onWritten();
			}
		}
	}

	public sealed partial class TeachReviewItemViewModel : ObservableObject
	{
		public PendingMatch Match { get; private set; }

		public string FileName => SystemIO.Path.GetFileName(Match.Path);

		public bool IsVideo => Match.Kind == "video";

		public Visibility VideoBadgeVisibility => IsVideo ? Visibility.Visible : Visibility.Collapsed;

		public string Question => Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewRowQuestion.GetLocalizedResource(), Match.PersonName);

		private BitmapImage? thumbnail;
		public BitmapImage? Thumbnail
		{
			get => thumbnail;
			private set => SetProperty(ref thumbnail, value);
		}

		private readonly string libraryId;
		private bool requested;

		// What a screen reader calls the row.
		public override string ToString() => $"{Question} {FileName}";

		// This face plus the same person's face in other frames of the file, which the server folded in.
		public IReadOnlyList<long> FaceIds => [Match.FaceId, .. Match.FoldedFaceIds ?? []];

		public int ExtraFrames => Match.FoldedFaceIds?.Count ?? 0;

		public Color TintColor { get; private set; }

		public SolidColorBrush Tint { get; private set; }

		public TeachReviewItemViewModel(string libraryId, PendingMatch match, Color tint)
		{
			this.libraryId = libraryId;
			Match = match;
			TintColor = tint;
			Tint = new SolidColorBrush(tint);
		}

		// The same face, asked again after a sort: perhaps about someone else now, under a new id.
		public void Update(PendingMatch match, Color tint)
		{
			var newFace = match.FaceId != Match.FaceId;
			Match = match;
			if (tint != TintColor)
			{
				TintColor = tint;
				Tint = new SolidColorBrush(tint);
				OnPropertyChanged(nameof(Tint));
			}
			OnPropertyChanged(nameof(Question));
			if (newFace)
			{
				requested = false;
				EnsureThumbnail();
			}
		}

		public void EnsureThumbnail()
		{
			if (requested)
				return;
			requested = true;
			_ = LoadAsync();
		}

		private async Task LoadAsync()
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return;
				var bitmap = await (await engine.Api.Persons.FaceThumbnailAsync(libraryId, Match.FaceId, 128)).ToBitmapAsync();
				if (bitmap is not null)
					await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => Thumbnail = bitmap);
			}
			// Best-effort; the row keeps its placeholder.
			catch (Exception)
			{
				requested = false;
			}
		}
	}
}
