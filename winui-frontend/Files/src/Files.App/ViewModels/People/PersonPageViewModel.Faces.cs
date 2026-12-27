// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.ViewModels.People
{
	// What MediaMind knows them by, what it filed from that, and what it asks about. Only faces the
	// user confirmed teach it anything; each can be left out of that, or refused, with one click.
	public sealed partial class PersonPageViewModel
	{
		private static readonly string[] FaceSections = [PersonFaceViewModel.Learns, PersonFaceViewModel.Question, PersonFaceViewModel.Filed, PersonFaceViewModel.LeftOut];

		private List<PersonFaceViewModel> faces = [];

		private ObservableCollection<PersonFaceGroup> faceGroups = [];
		public ObservableCollection<PersonFaceGroup> FaceGroups
		{
			get => faceGroups;
			private set => SetProperty(ref faceGroups, value);
		}

		public ObservableCollection<FilterChipViewModel> FaceChips { get; } = [];

		private string faceFilter = All;
		public string FaceFilter
		{
			get => faceFilter;
			set
			{
				if (!SetProperty(ref faceFilter, value))
					return;
				foreach (var chip in FaceChips)
					chip.IsOn = chip.Key == value;
				BuildFaces(false);
			}
		}

		private bool facesRead;
		public Visibility FacesLoadingVisibility => facesRead ? Visibility.Collapsed : Visibility.Visible;

		private int CountOf(string section) => faces.Count(f => f.Section == section);

		public string FacesLabel => facesRead
			? Counts.Format("MediaMind_PP_TabFacesN".GetLocalizedResource(), CountOf(PersonFaceViewModel.Learns))
			: "MediaMind_PP_TabFaces".GetLocalizedResource();

		// How well they are known, in one sentence, and what would help.
		private string knownText = string.Empty;
		public string KnownText
		{
			get => knownText;
			private set => SetProperty(ref knownText, value);
		}

		private string adviceText = string.Empty;
		public string AdviceText
		{
			get => adviceText;
			private set
			{
				if (SetProperty(ref adviceText, value))
					OnPropertyChanged(nameof(AdviceVisibility));
			}
		}

		public Visibility AdviceVisibility => AdviceText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility NoFacesVisibility => facesRead && faces.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		private async Task LoadFacesAsync(MediaMindApiClient api, int mine)
		{
			PersonFacesResult fresh;
			try
			{
				fresh = await api.PeopleView.PersonFacesAsync(Person);
			}
			catch (Exception ex)
			{
				if (mine == load && !facesRead)
					SayFailed(ex);
				return;
			}
			if (mine != load || !fresh.Ready)
				return;
			TakeFaces(fresh);
		}

		private void TakeFaces(PersonFacesResult fresh)
		{
			lastFaces = fresh;
			var known = faces.ToDictionary(f => (f.FaceKey, f.Section));
			var all = new List<PersonFaceViewModel>();
			void Take(IReadOnlyList<PersonFaceItem>? some, Func<PersonFaceItem, string> section)
			{
				foreach (var item in some ?? [])
				{
					if (item.LibraryId is not string libraryId)
						continue;
					var face = new PersonFaceViewModel(item, section(item), libraryId);
					if (leavingIds.Contains(item.FileId) || PathOf(face) is string path && leaving.Contains(path))
						continue;
					all.Add(known.TryGetValue((face.FaceKey, face.Section), out var old) && old.SameAs(face) ? old : face);
				}
			}
			Take(fresh.Examples, f => f.Learn ? PersonFaceViewModel.Learns : PersonFaceViewModel.LeftOut);
			Take(fresh.Questions, _ => PersonFaceViewModel.Question);
			Take(fresh.Filed, _ => PersonFaceViewModel.Filed);
			var first = !facesRead;
			faces = all;
			facesRead = true;
			looks = fresh.Looks;
			unsure = fresh.Unsure;
			BuildFaces(!first);
			// Settled meanwhile by something else: nothing is left to ask in the viewer either.
			var open = faces.Where(f => f.Section == PersonFaceViewModel.Question).SelectMany(f => f.Ids).ToHashSet();
			Viewer.TakeOut(i => i.Face is { Section: PersonFaceViewModel.Question } asked && !asked.Ids.Any(open.Contains));
		}

		private int looks, unsure;

		private void BuildFaces(bool inPlace)
		{
			// The last of them was answered: on to the rest, not to an empty page.
			if (inPlace && FaceFilter != All && CountOf(FaceFilter) == 0)
			{
				faceFilter = All;
				OnPropertyChanged(nameof(FaceFilter));
			}

			var fresh = FaceSections
				.Where(s => FaceFilter == All || FaceFilter == s)
				.Select(s => (Key: s, Faces: faces.Where(f => f.Section == s).ToList()))
				.Where(s => s.Faces.Count > 0)
				.Select(s => new PersonFaceGroup(s.Key, s.Faces, SectionTitle(s.Key, s.Faces.Count), SectionAbout(s.Key)))
				.ToList();
			if (inPlace)
			{
				var shown = FaceGroups.ToDictionary(g => g.Key);
				for (var i = 0; i < fresh.Count; i++)
				{
					if (!shown.TryGetValue(fresh[i].Key, out var old))
						continue;
					old.SyncTo(fresh[i], f => f.FaceKey);
					old.Describe(fresh[i].Title, fresh[i].About);
					fresh[i] = old;
				}
				FaceGroups.SyncTo(fresh, g => g.Key);
			}
			else
				FaceGroups = new ObservableCollection<PersonFaceGroup>(fresh);

			var chips = new List<FilterChipViewModel> { new(All, "MediaMind_PP_FilterAll".GetLocalizedResource(), faces.Count, FaceFilter == All) };
			foreach (var section in FaceSections)
				if (CountOf(section) > 0 || FaceFilter == section)
					chips.Add(new(section, SectionTitle(section, null), CountOf(section), FaceFilter == section));
			FaceChips.SyncTo(chips, c => c.Key, (a, b) => a.Text == b.Text && a.IsOn == b.IsOn);

			var examples = CountOf(PersonFaceViewModel.Learns);
			KnownText = Counts.Format((examples == 0 ? "MediaMind_PP_KnownByNone" : "MediaMind_PP_KnownBy").GetLocalizedResource(), ShownName, examples, CountOf(PersonFaceViewModel.Filed));
			AdviceText = !facesRead ? string.Empty
				: examples == 0 ? "MediaMind_PP_AdviceNone".GetLocalizedResource()
				: looks == 1 && CountOf(PersonFaceViewModel.Filed) + CountOf(PersonFaceViewModel.Question) > 0 ? "MediaMind_PP_AdviceOneLook".GetLocalizedResource()
				: unsure > 0 ? Counts.Format("MediaMind_PP_AdviceUnsure".GetLocalizedResource(), unsure)
				: string.Empty;
			OnPropertyChanged(nameof(FacesLabel));
			OnPropertyChanged(nameof(FacesLoadingVisibility));
			OnPropertyChanged(nameof(NoFacesVisibility));
		}

		private string SectionTitle(string section, int? count)
		{
			var title = Counts.Format((section switch
			{
				PersonFaceViewModel.Learns => "MediaMind_PP_SectionLearns",
				PersonFaceViewModel.LeftOut => "MediaMind_PP_SectionLeftOut",
				PersonFaceViewModel.Question => "MediaMind_PP_SectionQuestion",
				_ => "MediaMind_PP_SectionFiled",
			}).GetLocalizedResource(), ShownName);
			return count is int n ? $"{title}  {n:N0}" : title;
		}

		private static string SectionAbout(string section)
			=> (section switch
			{
				PersonFaceViewModel.Learns => "MediaMind_PP_AboutLearns",
				PersonFaceViewModel.LeftOut => "MediaMind_PP_AboutLeftOut",
				PersonFaceViewModel.Question => "MediaMind_PP_AboutQuestion",
				_ => "MediaMind_PP_AboutFiled",
			}).GetLocalizedResource();

		// say: yes | no | learn | leave_out | someone (with their name). The faces go where the answer
		// puts them at once; what else follows from it is sorted by the engine meanwhile.
		public async Task<bool> AnswerAsync(IReadOnlyList<PersonFaceViewModel> some, string say, string? name = null)
		{
			some = some.Where(f => !f.IsBusy).ToList();
			if (some.Count == 0)
				return false;
			foreach (var face in some)
				face.IsBusy = true;
			var ids = some.SelectMany(f => f.Ids).Distinct().ToList();
			if (!await RunAsync(async api => Answered(await api.PeopleView.AnswerAsync(new(Person, say, ids, [], name)), some.Count, say switch { "no" => null, "yes" => ShownName, _ => name ?? string.Empty }, say == "yes", say == "leave_out")))
			{
				foreach (var face in some)
					face.IsBusy = false;
				return false;
			}
			var now = say switch { "yes" or "learn" => PersonFaceViewModel.Learns, "leave_out" => PersonFaceViewModel.LeftOut, _ => null };
			var gone = some.ToHashSet();
			faces.RemoveAll(gone.Contains);
			if (now is not null)
				faces.InsertRange(0, some.Select(f => new PersonFaceViewModel(f.Face with { Learn = say != "leave_out" }, now, f.LibraryId)));
			BuildFaces(true);
			return true;
		}

		private int answers;

		// name: null for "not them", empty when they stay theirs, else who they are.
		private void Answered(PersonAnswerResult result, int count, string? name, bool confirmed = false, bool leftOut = false)
		{
			var mine = ++answers;
			if (name != string.Empty)
			{
				var text = name is null ? "MediaMind_PP_NotThemDone" : confirmed ? "MediaMind_PP_YesDone" : "MediaMind_PP_SomeoneDone";
				Say(Counts.Format(text.GetLocalizedResource(), count, name ?? ShownName), answer: result.Undo);
			}
			else if (leftOut)
				Say(Counts.Format("MediaMind_PP_LeftOutDone".GetLocalizedResource(), count), answer: result.Undo);
			if (result.Job is not JobSnapshot job)
			{
				_ = LoadAsync();
				return;
			}
			Await(job, over =>
			{
				if (mine != answers)
					return; // a later answer brings the page up to date
				var taken = ResultNumber(over, "taken_back");
				if (over.State == "failed")
					Say(over.Error, InfoBarSeverity.Error);
				else if (taken > 0)
					Say(Counts.Format("MediaMind_PP_TakenBack".GetLocalizedResource(), taken), answer: result.Undo);
				_ = LoadAsync();
			});
		}

		private async Task UndoAnswerAsync(string answer)
		{
			Say("MediaMind_PP_UndoingAnswer".GetLocalizedResource(), InfoBarSeverity.Informational);
			var mine = ++answers;
			await RunAsync(async api =>
			{
				var result = await api.PeopleView.UndoAnswerAsync(Person, answer);
				if (result.Job is JobSnapshot job)
					Await(job, Undone);
				else
					Undone(null);
			});

			void Undone(JobSnapshot? over)
			{
				if (mine != answers)
					return;
				if (over?.State == "failed")
					Say(over.Error, InfoBarSeverity.Error);
				else
					Say("MediaMind_PP_AnswerUndone".GetLocalizedResource());
				_ = LoadAsync();
			}
		}

		private bool isChecking;
		public bool IsChecking
		{
			get => isChecking;
			private set
			{
				if (SetProperty(ref isChecking, value))
					OnPropertyChanged(nameof(CanCheck));
			}
		}

		public bool CanCheck => !IsChecking && IsNamed;

		// Every face filed for them is looked at again, and every face nobody named is compared.
		public async Task RecheckAsync()
		{
			if (!CanCheck)
				return;
			IsChecking = true;
			if (!await RunAsync(async api => Await(await api.PeopleView.RecheckAsync(Person, true), Rechecked)))
				IsChecking = false;
		}

		private void Rechecked(JobSnapshot job)
		{
			IsChecking = false;
			if (job.State == "failed")
				Say(job.Error, InfoBarSeverity.Error);
			else if (job.State == "succeeded")
				Say(Counts.Format("MediaMind_PP_Rechecked".GetLocalizedResource(), ResultNumber(job, "added"), ResultNumber(job, "taken_back"), ResultNumber(job, "questions")));
			_ = LoadAsync();
		}
	}
}
