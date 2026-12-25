// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;

namespace Files.App.ViewModels.People
{
	// "Are these the same person?": one question at a time at the top of People, answered in place.
	public sealed partial class PeopleHomePageViewModel
	{
		private List<KeyValuePair<PeopleEntry, PeopleEntry>> questions = new();

		public PeopleTileViewModel? QuestionA { get; private set; }

		public PeopleTileViewModel? QuestionB { get; private set; }

		private bool isChoosingName;
		public bool IsChoosingName
		{
			get => isChoosingName;
			set
			{
				if (SetProperty(ref isChoosingName, value))
					RaiseQuestion();
			}
		}

		private bool isAnswering;
		private string? questionError;

		public string QuestionError => questionError ?? string.Empty;

		public string QuestionCount => questions.Count > 1
			? Utils.MediaMind.Counts.Format("MediaMind_SameNameCount".GetLocalizedResource(), questions.Count)
			: string.Empty;

		public string KeepAText => KeepText(QuestionA);

		public string KeepBText => KeepText(QuestionB);

		public bool CanAnswer => !isAnswering;

		public Visibility QuestionVisibility => QuestionA is null || groupPath is not null ? Visibility.Collapsed : Visibility.Visible;

		public Visibility UpToDateVisibility
			=> QuestionA is null && !IsLoading && (overview?.Entries.Count ?? 0) > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility AskVisibility => IsChoosingName || isAnswering ? Visibility.Collapsed : Visibility.Visible;

		public Visibility ChooseVisibility => IsChoosingName && !isAnswering ? Visibility.Visible : Visibility.Collapsed;

		public Visibility AnsweringVisibility => isAnswering ? Visibility.Visible : Visibility.Collapsed;

		public Visibility QuestionErrorVisibility => questionError is null ? Visibility.Collapsed : Visibility.Visible;

		private static string KeepText(PeopleTileViewModel? person)
			=> person is null ? string.Empty
				: Utils.MediaMind.Counts.Format("MediaMind_SameNameKeep".GetLocalizedResource(), person.Text);

		private void BuildQuestion()
		{
			var seen = new HashSet<string>();
			var found = new List<KeyValuePair<PeopleEntry, PeopleEntry>>();
			var likeness = new Dictionary<PeopleEntry, double>();
			foreach (var a in overview?.Entries ?? new List<PeopleEntry>())
			{
				foreach (var d in a.Duplicates)
				{
					PeopleEntry? b;
					if (!entriesById.TryGetValue(d.EntryId, out b))
						continue;
					if (!seen.Add(string.CompareOrdinal(a.Id, b.Id) < 0 ? a.Id + "|" + b.Id : b.Id + "|" + a.Id))
						continue;
					found.Add(new KeyValuePair<PeopleEntry, PeopleEntry>(a, b));
					likeness[a] = Math.Max(likeness.GetValueOrDefault(a), d.Similarity + (SharesAWord(a, b) ? 1 : 0));
				}
			}

			questions = found.OrderByDescending(q => likeness[q.Key]).ToList();
			PeopleEntry? nextA = questions.Count > 0 ? questions[0].Key : null;
			PeopleEntry? nextB = questions.Count > 0 ? questions[0].Value : null;
			// The same question stays as it is, faces and half-given answer included.
			if (nextA?.Id != QuestionA?.Entry.Id || nextB?.Id != QuestionB?.Entry.Id)
			{
				QuestionA = nextA is null ? null : new PeopleTileViewModel(nextA);
				QuestionB = nextB is null ? null : new PeopleTileViewModel(nextB);
				isChoosingName = false;
				questionError = null;
			}
		}

		private static bool SharesAWord(PeopleEntry a, PeopleEntry b)
			=> (a.Name ?? string.Empty).Split(' ', StringSplitOptions.RemoveEmptyEntries)
				.Intersect((b.Name ?? string.Empty).Split(' ', StringSplitOptions.RemoveEmptyEntries), StringComparer.CurrentCultureIgnoreCase)
				.Any();

		public Task KeepNameAsync(bool keepA)
		{
			var keep = keepA ? QuestionA : QuestionB;
			var drop = keepA ? QuestionB : QuestionA;
			if (keep is null || drop is null)
				return Task.CompletedTask;
			return AnswerAsync(api => api.PeopleView.MergeNamesAsync(keep.Text, drop.Text));
		}

		public Task KeepApartAsync()
		{
			var a = QuestionA;
			var b = QuestionB;
			if (a is null || b is null)
				return Task.CompletedTask;
			return AnswerAsync(api => api.PeopleView.KeepNamesApartAsync(a.Text, b.Text));
		}

		// Pending, then the next question or the engine's own words for why it did not happen.
		private async Task AnswerAsync(Func<MediaMindApiClient, Task> answer)
		{
			if (isAnswering)
				return;
			isAnswering = true;
			questionError = null;
			RaiseQuestion();
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					questionError = "MediaMind_PeopleActionFailed".GetLocalizedResource();
				else
				{
					await answer(engine.Api);
					await RefreshAsync();
				}
			}
			catch (MediaMindApiException ex)
			{
				questionError = ex.Message;
			}
			catch (Exception ex)
			{
				App.Logger?.LogWarning(ex, "MediaMind: answering a same-person question failed");
				questionError = "MediaMind_PeopleActionFailed".GetLocalizedResource();
			}

			await OnUiAsync(() =>
			{
				isAnswering = false;
				RaiseQuestion();
			});
		}

		private void RaiseQuestion()
		{
			var names = new string[]
			{
				nameof(QuestionA), nameof(QuestionB), nameof(QuestionCount), nameof(KeepAText), nameof(KeepBText), nameof(CanAnswer),
				nameof(QuestionError), nameof(QuestionVisibility), nameof(UpToDateVisibility), nameof(AskVisibility),
				nameof(ChooseVisibility), nameof(AnsweringVisibility), nameof(QuestionErrorVisibility),
			};
			foreach (var name in names)
				OnPropertyChanged(name);
		}
	}
}
