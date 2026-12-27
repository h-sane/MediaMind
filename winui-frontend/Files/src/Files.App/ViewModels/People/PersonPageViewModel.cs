// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Imaging;
using System.Collections.Specialized;
using System.Net;
using System.Text.Json;
using Windows.Storage;

namespace Files.App.ViewModels.People
{
	// MediaMind: one person's page (docs/PEOPLE_TAB_V4_DESIGN.md): every file they are in and where it
	// lies (.Files.cs), what MediaMind knows them by (.Faces.cs), and who they are pictured with and
	// where such pictures go (.Groups.cs). Runs on the UI thread; the engine does the work.
	public sealed partial class PersonPageViewModel : ObservableObject, IDisposable
	{
		public const int FilesTab = 0, FacesTab = 1, GroupsTab = 2;

		private const int MostShown = 12;

		private readonly IMediaMindEngineService engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
		private int load;
		private PersonPagePerson? person;
		private IReadOnlyDictionary<string, PersonPageBrief> briefs = new Dictionary<string, PersonPageBrief>();

		// What the engine finds them by: "n:{name}", or their number while they have no name.
		public string Person { get; private set; }

		// They have another name now, so this page has another address.
		public event Action<string, string>? Renamed;

		// Removed from People, or made one with somebody else.
		public event Action? Left;

		// Folders are still indexed one by one, which this page cannot read.
		public event Action? NotOneIndex;

		public PersonPageViewModel(string person)
		{
			Person = person;
			engine.JobUpdated += Engine_JobUpdated;
			App.PeopleManager.DataChanged += PeopleManager_DataChanged;
			Viewer.FileFaces.Settle = SettleQuestions;
			Viewer.FileFaces.Corrected += FaceCorrected;
			_ = LoadAsync(true);
		}

		public void Dispose()
		{
			isLeft = true;
			load++;
			engine.JobUpdated -= Engine_JobUpdated;
			App.PeopleManager.DataChanged -= PeopleManager_DataChanged;
			Viewer.Close();
		}

		private async Task<MediaMindApiClient> ApiAsync()
		{
			if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is not MediaMindApiClient api)
				throw new InvalidOperationException("The engine is not running.");
			return api;
		}

		// ---- loading --------------------------------------------------------------

		private Task? loading;
		private bool isLeft;

		// How often it was asked to read again.
		public int Loads => load;

		// After anything that changes what is shown. Why each file lies where it does comes back at
		// once; the rest is a longer read, one at a time: asked again meanwhile, it starts over when it
		// is back. kept: whatever is at hand first, even if it is from before the last change; then again.
		public Task LoadAsync(bool kept = false)
		{
			load++;
			_ = LoadPlacesNowAsync();
			return loading is { IsCompleted: false } ? loading : loading = ReadAsync(kept);
		}

		private async Task ReadAsync(bool kept)
		{
			int mine;
			do
			{
				mine = load;
				await ReadOnceAsync(kept, mine);
				kept = false;
			}
			while (mine != load && !isLeft);
		}

		private async Task ReadOnceAsync(bool kept, int mine)
		{
			var gone = deleted.ToList();
			try
			{
				var api = await ApiAsync();
				var keptBefore = api.KeptReplies;
				var fresh = await api.PeopleView.PersonAsync(Person, kept);
				if (mine != load)
					return;
				if (!fresh.Ready || fresh.Person is null)
				{
					Fail(fresh.Reason);
					NotOneIndex?.Invoke();
					return;
				}
				// Read after these were deleted, so it says itself whether they are there.
				if (api.KeptReplies == keptBefore)
				{
					leaving.ExceptWith(gone);
					deleted.ExceptWith(gone);
				}
				Show(fresh);
				if (api.KeptReplies != keptBefore)
				{
					load++;
					return;
				}
				await Task.WhenAll(LoadPlacesAsync(api, mine), LoadFacesAsync(api, mine));
			}
			catch (Exception ex)
			{
				if (mine != load)
					return;
				App.Logger?.LogWarning(ex, "MediaMind: could not read a person's page");
				// What is on screen stays; only a page with nothing on it says why.
				if (person is null || ex is MediaMindApiException { StatusCode: HttpStatusCode.NotFound })
					Fail(ex is MediaMindApiException known ? known.Message : null);
			}
		}

		private void Fail(string? reason)
		{
			IsLoading = false;
			ErrorText = reason ?? "MediaMind_PeopleActionFailed".GetLocalizedResource();
		}

		private void Show(PersonPageResult fresh)
		{
			// A box somebody is typing in is only written over when what it is about has changed.
			var (wasNamed, wasTagged) = (Name, TagsText);
			person = fresh.Person!;
			briefs = fresh.Briefs ?? new Dictionary<string, PersonPageBrief>();
			Person = person.Ref;
			ErrorText = null;
			IsLoading = false;
			TakeFiles(fresh);
			ShowPeople(fresh);
			if (Name != wasNamed)
				OnPropertyChanged(nameof(Name));
			OnPropertyChanged(nameof(IsNamed));
			OnPropertyChanged(nameof(CanCheck));
			OnPropertyChanged(nameof(NamedVisibility));
			OnPropertyChanged(nameof(UnnamedVisibility));
			OnPropertyChanged(nameof(ShownName));
			if (TagsText != wasTagged)
				OnPropertyChanged(nameof(TagsText));
			OnPropertyChanged(nameof(FolderTagsText));
			OnPropertyChanged(nameof(FolderTagsVisibility));
			OnPropertyChanged(nameof(IsPinned));
			OnPropertyChanged(nameof(PinText));
			OnPropertyChanged(nameof(ReadyVisibility));
			HomeChanged();
			_ = LoadFaceAsync();
		}

		private async void PeopleManager_DataChanged(object? sender, NotifyCollectionChangedEventArgs e)
			=> await MainWindow.Instance.DispatcherQueue.EnqueueOrInvokeAsync(() => LoadAsync());

		// ---- who they are -----------------------------------------------------------

		public string Id => person?.Id ?? string.Empty;

		public string Name => person?.Name ?? string.Empty;

		public bool IsNamed => person?.Name is not null;

		public Visibility NamedVisibility => IsNamed ? Visibility.Visible : Visibility.Collapsed;

		// Loaded, and nobody has said who this is yet.
		public Visibility UnnamedVisibility => person is not null && !IsNamed ? Visibility.Visible : Visibility.Collapsed;

		public string ShownName => person is null ? string.Empty : person.Name ?? person.AutoLabel;

		public Visibility ReadyVisibility => person is null || ErrorText is not null ? Visibility.Collapsed : Visibility.Visible;

		private string? shownFace;
		private BitmapImage? face;
		public BitmapImage? Face
		{
			get => face;
			private set => SetProperty(ref face, value);
		}

		private async Task LoadFaceAsync()
		{
			var best = person?.Faces.FirstOrDefault();
			if (best is null || best == shownFace)
				return;
			shownFace = best;
			if (await FaceCrops.FirstAsync(person!.Faces, 256) is BitmapImage image)
				Face = image;
		}

		public string TagsText => string.Join(", ", person?.Tags ?? []);

		public string FolderTagsText => person?.FolderTags is { Count: > 0 } tags
			? Counts.Format("MediaMind_PersonFolderTags".GetLocalizedResource(), string.Join(", ", tags))
			: string.Empty;

		public Visibility FolderTagsVisibility => FolderTagsText.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public bool IsPinned => person?.Pinned == true;

		public string PinText => (IsPinned ? "MediaMind_PeopleUnpin" : "MediaMind_PeoplePin").GetLocalizedResource();

		// Naming someone the name of somebody else makes them one person: the engine asks for that
		// only through "same person", so a plain rename to a taken name is offered as that.
		public Task<bool> RenameAsync(string name)
		{
			name = string.Join(' ', name.Split(' ', StringSplitOptions.RemoveEmptyEntries));
			if (person is not PersonPagePerson now || name.Length == 0 || name == (now.Name ?? string.Empty))
				return Task.FromResult(false);
			return RunAsync(async api =>
			{
				foreach (var key in now.Keys)
				{
					var parts = key.Split(':');
					if (parts.Length == 3 && long.TryParse(parts[2], out var number))
						await api.Persons.RenameAsync(parts[1], number, name);
				}
				Renamed?.Invoke("n:" + name.ToLowerInvariant(), name);
			});
		}

		public Task SameAsAsync(string other)
			=> !IsNamed ? RenameAsync(other) : RunAsync(async api =>
			{
				await api.PeopleView.MergeNamesAsync(other, Name);
				Renamed?.Invoke("n:" + other.ToLowerInvariant(), other);
			});

		public async Task SaveTagsAsync(string text)
		{
			var tags = text.Split([',', ';'], StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
				.Distinct(StringComparer.CurrentCultureIgnoreCase).ToList();
			if (person is not PersonPagePerson now || tags.SequenceEqual(now.Tags, StringComparer.CurrentCulture))
				return;
			await RunAsync(async api =>
			{
				var saved = await api.PeopleView.SetTagsAsync(Id, tags);
				person = person! with { Tags = saved.Tags ?? tags };
				OnPropertyChanged(nameof(TagsText));
			});
		}

		public Task TogglePinAsync()
			=> person is not PersonPagePerson now ? Task.CompletedTask : RunAsync(async api =>
			{
				if (now.Pinned)
					await api.PeopleView.UnpinAsync(now.Keys);
				else
					await api.PeopleView.PinAsync(now.Keys[0]);
				person = person! with { Pinned = !now.Pinned };
				OnPropertyChanged(nameof(IsPinned));
				OnPropertyChanged(nameof(PinText));
			});

		// Off the People page, not off the drive; "Hidden" there brings them back.
		public Task RemoveAsync()
			=> person is not PersonPagePerson now ? Task.CompletedTask : RunAsync(async api =>
			{
				await api.PeopleView.HideAsync(now.Keys);
				Left?.Invoke();
			});

		// Every name there is, for "Someone else" and "Same person as".
		public async Task<IReadOnlyList<string>> NamesAsync()
		{
			try
			{
				var overview = await (await ApiAsync()).PeopleView.OverviewAsync(kept: true);
				return overview.Entries.Select(e => e.Name).OfType<string>().Where(n => n != Name)
					.Distinct(StringComparer.CurrentCultureIgnoreCase).Order(StringComparer.CurrentCultureIgnoreCase).ToList();
			}
			// A name can still be typed in full.
			catch (Exception ex)
			{
				App.Logger?.LogWarning(ex, "MediaMind: could not list names");
				return [];
			}
		}

		// ---- their folder -------------------------------------------------------------

		public string? Home => person?.Home;

		public string HomeText => Home is string home ? System.IO.Path.GetFileName(home.TrimEnd('\\', '/')) : "MediaMind_PP_NoHome".GetLocalizedResource();

		public string HomePath => Home is string home ? MediaMindPaths.OnMappedDrive(home) : string.Empty;

		public Visibility HomeVisibility => Home is null ? Visibility.Collapsed : Visibility.Visible;

		public Visibility NoHomeVisibility => IsNamed && Home is null ? Visibility.Visible : Visibility.Collapsed;

		public string HomeButtonText => (Home is null ? "MediaMind_PP_HomeChoose" : "MediaMind_PP_HomeChange").GetLocalizedResource();

		private void HomeChanged()
		{
			OnPropertyChanged(nameof(Home));
			OnPropertyChanged(nameof(HomeText));
			OnPropertyChanged(nameof(HomePath));
			OnPropertyChanged(nameof(HomeVisibility));
			OnPropertyChanged(nameof(NoHomeVisibility));
			OnPropertyChanged(nameof(HomeButtonText));
		}

		// Says where their files belong; moves nothing. create: the folder is made first.
		public async Task SetHomeAsync(string? path, bool create = false)
		{
			if (!await RunAsync(api => api.PeopleView.SetHomeAsync(Person, path, create)))
				return;
			await LoadAsync();
			Say(Home is null
				? "MediaMind_PP_HomeCleared".GetLocalizedResource()
				: Counts.Format("MediaMind_PP_HomeSet".GetLocalizedResource(), HomeText));
		}

		// ---- the column on the right ----------------------------------------------------

		public ObservableCollection<PersonAvatarViewModel> SeenWith { get; } = [];

		public Visibility SeenWithVisibility => SeenWith.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		private IReadOnlyList<PersonRelationViewModel> relations = [];
		public IReadOnlyList<PersonRelationViewModel> Relations
		{
			get => relations;
			private set
			{
				if (SetProperty(ref relations, value))
					OnPropertyChanged(nameof(RelationsVisibility));
			}
		}

		public Visibility RelationsVisibility => Relations.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		private string relationsShown = string.Empty;

		private void ShowPeople(PersonPageResult fresh)
		{
			var people = fresh.People ?? [];
			SeenWith.SyncTo((fresh.With ?? [])
				.Where(w => w.Count == 2 && w[0] < people.Count)
				.Take(MostShown)
				.Select(w => new PersonAvatarViewModel(people[w[0]].Ref, people[w[0]].Name, people[w[0]].Faces, $"{w[1]:N0}"))
				.ToList(), p => p.Ref, (old, now) => old.Detail == now.Detail && old.Name == now.Name);
			OnPropertyChanged(nameof(SeenWithVisibility));

			var relations = fresh.Relations ?? [];
			var key = string.Join('|', relations.Select(r => $"{r.Path}:{r.Total}:{string.Join(',', r.People)}:{string.Join(',', r.Groups.Select(g => g.Path + g.Total))}"));
			if (key == relationsShown)
				return;
			relationsShown = key;
			Relations = relations.Select(r => new PersonRelationViewModel(r.Path, r.Name,
				Counts.Format("MediaMind_PP_PeopleCount".GetLocalizedResource(), r.Total),
				r.People.Where(id => id != Id && briefs.ContainsKey(id)).Take(MostShown)
					.Select(id => new PersonAvatarViewModel(briefs[id].Ref, briefs[id].Name, briefs[id].Faces)).ToList(),
				r.Groups.Select(g => new PersonRelatedGroupViewModel(g.Path, $"{g.Name}  {g.Total:N0}",
					string.Join(", ", g.People.Where(briefs.ContainsKey).Take(MostShown).Select(id => briefs[id].Name)))).ToList())).ToList();
		}

		// ---- state ------------------------------------------------------------------------

		private int tab;
		public int Tab
		{
			get => tab;
			set
			{
				if (!SetProperty(ref tab, value))
					return;
				OnPropertyChanged(nameof(FilesTabVisibility));
				OnPropertyChanged(nameof(FacesTabVisibility));
				OnPropertyChanged(nameof(GroupsTabVisibility));
				OnPropertyChanged(nameof(ListTabVisibility));
			}
		}

		public Visibility FilesTabVisibility => Tab == FilesTab ? Visibility.Visible : Visibility.Collapsed;

		public Visibility FacesTabVisibility => Tab == FacesTab ? Visibility.Visible : Visibility.Collapsed;

		// Files and Group pictures: the tabs with files to find and sort.
		public Visibility ListTabVisibility => Tab == FacesTab ? Visibility.Collapsed : Visibility.Visible;

		public Visibility GroupsTabVisibility => Tab == GroupsTab ? Visibility.Visible : Visibility.Collapsed;

		private bool isLoading = true;
		public bool IsLoading
		{
			get => isLoading;
			private set => SetProperty(ref isLoading, value);
		}

		private string? errorText;
		public string? ErrorText
		{
			get => errorText;
			private set
			{
				if (!SetProperty(ref errorText, value))
					return;
				OnPropertyChanged(nameof(ErrorVisibility));
				OnPropertyChanged(nameof(ReadyVisibility));
			}
		}

		public Visibility ErrorVisibility => ErrorText is null ? Visibility.Collapsed : Visibility.Visible;

		// ---- the message over the page: what happened, and Undo when it can be undone --------

		private const int MessageSeconds = 8;
		private const int AnswerSeconds = 20;
		private int message;
		private string? undoManifest;
		private string? undoAnswer;

		private string messageText = string.Empty;
		public string MessageText
		{
			get => messageText;
			private set => SetProperty(ref messageText, value);
		}

		private InfoBarSeverity messageSeverity;
		public InfoBarSeverity MessageSeverity
		{
			get => messageSeverity;
			private set => SetProperty(ref messageSeverity, value);
		}

		private bool isMessageOpen;
		public bool IsMessageOpen
		{
			get => isMessageOpen;
			set => SetProperty(ref isMessageOpen, value);
		}

		public Visibility UndoVisibility => undoManifest is null && undoAnswer is null ? Visibility.Collapsed : Visibility.Visible;

		private string? zip;
		public string? Zip => zip;

		public Visibility ZipVisibility => zip is null ? Visibility.Collapsed : Visibility.Visible;

		private void Say(string text, InfoBarSeverity severity = InfoBarSeverity.Success, string? undo = null, string? savedZip = null, string? answer = null)
		{
			var mine = ++message;
			undoManifest = undo;
			undoAnswer = answer;
			zip = savedZip;
			OnPropertyChanged(nameof(UndoVisibility));
			OnPropertyChanged(nameof(ZipVisibility));
			MessageSeverity = severity;
			MessageText = text;
			IsMessageOpen = true;
			// With something left to press, or a failure to read, it stays until it is closed. Answers
			// come one after the other, so theirs only stays longer.
			if (undo is null && savedZip is null && severity != InfoBarSeverity.Error)
				_ = CloseLaterAsync(mine, answer is null ? MessageSeconds : AnswerSeconds);
		}

		private async Task CloseLaterAsync(int mine, int seconds)
		{
			await Task.Delay(TimeSpan.FromSeconds(seconds));
			if (mine == message)
				IsMessageOpen = false;
		}

		public void Tell(string text)
			=> Say(text, InfoBarSeverity.Informational);

		private void SayFailed(Exception ex)
		{
			App.Logger?.LogWarning(ex, "MediaMind: an action on a person's page failed");
			Say(ex is MediaMindApiException known ? known.Message : "MediaMind_PeopleActionFailed".GetLocalizedResource(), InfoBarSeverity.Error);
		}

		private async Task<bool> RunAsync(Func<MediaMindApiClient, Task> action)
		{
			try
			{
				await action(await ApiAsync());
				return true;
			}
			catch (Exception ex)
			{
				SayFailed(ex);
				return false;
			}
		}

		public async Task UndoAsync()
		{
			if (undoAnswer is string answer)
			{
				await UndoAnswerAsync(answer);
				return;
			}
			if (undoManifest is not string manifest)
				return;
			undoManifest = null;
			OnPropertyChanged(nameof(UndoVisibility));
			Say("MediaMind_PP_Undoing".GetLocalizedResource(), InfoBarSeverity.Informational);
			if (await RunAsync(async api =>
				{
					var report = await api.GlobalPeople.UndoMoveAsync(manifest);
					Say(Counts.Format("MediaMind_PP_Undone".GetLocalizedResource(), report.Handled));
				}))
				await LoadAsync();
		}

		// ---- jobs this page started ----------------------------------------------------------

		private readonly Dictionary<string, Action<JobSnapshot>> awaited = [];
		private readonly Dictionary<string, JobSnapshot> ended = [];

		private static bool IsOver(JobSnapshot job)
			=> job.State is "succeeded" or "failed" or "cancelled";

		// A short job can end before the answer that names it has arrived.
		private void Await(JobSnapshot job, Action<JobSnapshot> done)
		{
			if (IsOver(job))
				done(job);
			else if (ended.Remove(job.Id, out var over))
				done(over);
			else
				awaited[job.Id] = done;
		}

		private void Engine_JobUpdated(object? sender, JobSnapshot job)
		{
			if (!IsOver(job) || !job.Type.StartsWith("people-", StringComparison.Ordinal))
				return;
			MainWindow.Instance.DispatcherQueue.TryEnqueue(() =>
			{
				if (awaited.Remove(job.Id, out var done))
					done(job);
				else
					ended[job.Id] = job;
			});
		}

		private static string? ResultText(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var v) && v is JsonElement { ValueKind: JsonValueKind.String } e ? e.GetString() : null;

		private static int ResultNumber(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var v) && v is JsonElement { ValueKind: JsonValueKind.Number } e ? e.GetInt32() : 0;

		private static int ResultCount(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var v) && v is JsonElement { ValueKind: JsonValueKind.Array } e ? e.GetArrayLength() : ResultNumber(job, key);

		// ---- what the page remembers -----------------------------------------------------------

		private static string Remembered(string key, string otherwise)
		{
			try
			{
				return ApplicationData.Current.LocalSettings.Values["MediaMindPerson" + key] as string ?? otherwise;
			}
			catch (Exception)
			{
				return otherwise;
			}
		}

		private static void Remember(string key, string value)
		{
			try
			{
				ApplicationData.Current.LocalSettings.Values["MediaMindPerson" + key] = value;
			}
			// Settings unavailable: the choice holds for this visit.
			catch (Exception)
			{
			}
		}
	}
}
