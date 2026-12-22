// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;
using System.Text.Json;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// One line on the activity strip per watched folder, for what it last picked up: "Downloads: checking 4 new
	// files…" while it works, then "Downloads: 4 new — 2 filed to Kestrel, 1 needs an answer, 1 copy"
	// (docs/WATCHDOG_PLAN.md §8). It names Suggestions when something waits there, and closes itself
	// Shown seconds after the batch is done either way: what waits stays on the Suggestions page
	// until it is dealt with (the maintainer, 2026-12-14: "they should disappear after 5 seconds, and
	// they should persist in the suggestions"). A failure stays until closed.
	public sealed partial class ArrivalsLineViewModel : ObservableObject
	{
		public static readonly TimeSpan Shown = TimeSpan.FromSeconds(5);

		// The folder's latest batch; a new batch from the same folder takes over its line.
		public string JobId { get; set; }

		public string? LibraryId { get; }

		// When the line closes itself.
		public DateTimeOffset CloseAt { get; private set; } = DateTimeOffset.MaxValue;

		public ArrivalsLineViewModel(string jobId, string? libraryId)
		{
			JobId = jobId;
			LibraryId = libraryId;
		}

		private string text = string.Empty;
		public string Text
		{
			get => text;
			private set => SetProperty(ref text, value);
		}

		// The watched folder, as a path; the whole of it on hover.
		private string whereText = string.Empty;
		public string WhereText
		{
			get => whereText;
			private set => SetProperty(ref whereText, value);
		}

		public string WhereTip { get; private set; } = string.Empty;

		private bool isRunning = true;
		public bool IsRunning
		{
			get => isRunning;
			private set
			{
				if (SetProperty(ref isRunning, value))
					RaiseVisibility();
			}
		}

		private bool isError;
		public bool IsError
		{
			get => isError;
			private set
			{
				if (SetProperty(ref isError, value))
					RaiseVisibility();
			}
		}

		private bool waitsForYou;
		public bool WaitsForYou
		{
			get => waitsForYou;
			private set
			{
				if (SetProperty(ref waitsForYou, value))
					RaiseVisibility();
			}
		}

		public Visibility BusyVisibility => IsRunning ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ErrorVisibility => IsError ? Visibility.Visible : Visibility.Collapsed;

		public Visibility IconVisibility => IsRunning || IsError ? Visibility.Collapsed : Visibility.Visible;

		public Visibility OpenVisibility => WaitsForYou ? Visibility.Visible : Visibility.Collapsed;

		public Visibility CloseVisibility => IsRunning ? Visibility.Collapsed : Visibility.Visible;

		private void RaiseVisibility()
		{
			OnPropertyChanged(nameof(BusyVisibility));
			OnPropertyChanged(nameof(ErrorVisibility));
			OnPropertyChanged(nameof(IconVisibility));
			OnPropertyChanged(nameof(OpenVisibility));
			OnPropertyChanged(nameof(CloseVisibility));
		}

		private static string F(string key, params object?[] args)
			=> Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);

		// folderName: the watched folder's name as far as it is known now (may be empty).
		public void Update(JobSnapshot job, string folderName)
		{
			if (!string.IsNullOrEmpty(job.Folder) && WhereTip.Length == 0)
			{
				WhereTip = Utils.MediaMind.MediaMindPaths.OnMappedDrive(job.Folder);
				OnPropertyChanged(nameof(WhereTip));
				WhereText = Utils.MediaMind.MediaMindPaths.Short(job.Folder, 90);
			}

			var name = string.IsNullOrEmpty(folderName) ? "MediaMindInbox_ArrivalsFolderFallback".GetLocalizedResource() : folderName;

			if (job.State == "succeeded")
			{
				ShowSummary(job, name);
				return;
			}

			if (job.State == "failed")
			{
				IsRunning = false;
				WaitsForYou = false;
				IsError = true;
				Text = F("MediaMindInbox_ArrivalsFailed", name, job.Error);
				CloseAt = DateTimeOffset.MaxValue;
				return;
			}

			IsError = false;
			IsRunning = true;
			Text = job.Total > 1 ? F("MediaMindInbox_ArrivalsChecking", name, job.Total)
				: job.Total == 1 ? F("MediaMindInbox_ArrivalsCheckingOne", name)
				: F("MediaMindInbox_ArrivalsCheckingUnknown", name);
		}

		// Built from the batch's result keys: folder, new, filed, filed_to, ready, ready_for, questions,
		// duplicates (copies within this folder), copies_elsewhere (copies of files in other folders;
		// an older engine sends only copies), unknown_groups, group_pictures, no_faces, needs_home.
		// Missing or odd values count as nothing.
		private void ShowSummary(JobSnapshot job, string fallbackName)
		{
			var folder = ResultString(job, "folder");
			var name = folder.Length > 0 ? folder : fallbackName;
			var arrived = ResultInt(job, "new");
			var filed = ResultInt(job, "filed");
			var questions = ResultInt(job, "questions");
			var duplicates = ResultInt(job, "duplicates");
			var copies = job.Result?.ContainsKey("copies_elsewhere") == true ? ResultInt(job, "copies_elsewhere") : ResultInt(job, "copies");
			var ready = ResultInt(job, "ready");
			var noFaces = ResultInt(job, "no_faces");
			var faces = ResultInt(job, "unknown_groups");
			var groups = ResultInt(job, "group_pictures");
			var homeless = ResultStrings(job, "needs_home");

			List<string> parts = [];
			if (filed > 0)
			{
				var people = ResultStrings(job, "filed_to");
				parts.Add(people.Count > 0
					? F("MediaMindInbox_ArrivalsFiledTo", filed, NameList(people))
					: F("MediaMindInbox_ArrivalsFiled", filed));
			}
			if (ready > 0)
			{
				var people = ResultStrings(job, "ready_for");
				parts.Add(people.Count > 0
					? F("MediaMindInbox_ArrivalsReady", ready, NameList(people))
					: F("MediaMindWatchSummaryReady", ready));
			}
			if (questions > 0)
				parts.Add(F(questions == 1 ? "MediaMindInbox_ArrivalsQuestionOne" : "MediaMindInbox_ArrivalsQuestions", questions));
			if (duplicates > 0)
				parts.Add(F("MediaMindInbox_ArrivalsDuplicates", duplicates));
			if (copies > 0)
				parts.Add(F("MediaMindInbox_ArrivalsCopiesElsewhere", copies));
			if (faces > 0)
				parts.Add(F("MediaMindInbox_ArrivalsFaces", faces));
			if (groups > 0)
				parts.Add(F("MediaMindInbox_ArrivalsGroups", groups));
			if (homeless.Count > 0)
				parts.Add(F("MediaMindInbox_ArrivalsNeedsHome", NameList(homeless)));
			if (noFaces > 0)
				parts.Add(F("MediaMindInbox_ArrivalsNoFaces", noFaces));

			IsRunning = false;
			IsError = false;
			Text = parts.Count > 0
				? F("MediaMindInbox_ArrivalsSummary", name, arrived, string.Join(", ", parts))
				: F("MediaMindInbox_ArrivalsNothing", name, arrived);

			// Something waits in Suggestions when there is an answer, a duplicate or copy, a file ready
			// to move, a new face, a group picture or a home folder to decide.
			var waits = questions + duplicates + copies + ready + faces + groups + homeless.Count > 0;
			WaitsForYou = waits;
			CloseAt = DateTimeOffset.UtcNow + Shown;
		}

		// "Kestrel", "Kestrel and Xylo", "Kestrel, Xylo and Nimbus", "Kestrel, Xylo and 3 more".
		private static string NameList(List<string> names)
		{
			if (names.Count == 1)
				return names[0];
			if (names.Count <= 3)
				return string.Format("MediaMind_NamesAnd".GetLocalizedResource(), string.Join(", ", names.Take(names.Count - 1)), names[names.Count - 1]);
			return string.Format("MediaMind_NamesAndMore".GetLocalizedResource(), string.Join(", ", names.Take(2)), names.Count - 2);
		}

		// The job's result values arrive as JsonElement; a plain number or string is accepted too.
		private static int ResultInt(JobSnapshot job, string key)
		{
			if (job.Result is null || !job.Result.TryGetValue(key, out var value))
				return 0;
			if (value is JsonElement element)
				return element.ValueKind == JsonValueKind.Number && element.TryGetDouble(out var number) ? (int)number : 0;
			return value is int i ? i : value is long l ? (int)l : 0;
		}

		private static string ResultString(JobSnapshot job, string key)
		{
			if (job.Result is null || !job.Result.TryGetValue(key, out var value))
				return string.Empty;
			if (value is JsonElement element)
				return element.ValueKind == JsonValueKind.String ? element.GetString() ?? string.Empty : string.Empty;
			return value as string ?? string.Empty;
		}

		private static List<string> ResultStrings(JobSnapshot job, string key)
		{
			List<string> names = [];
			if (job.Result is null || !job.Result.TryGetValue(key, out var value) || value is not JsonElement element || element.ValueKind != JsonValueKind.Array)
				return names;
			foreach (var entry in element.EnumerateArray())
			{
				var name = entry.ValueKind == JsonValueKind.String ? entry.GetString() : null;
				if (!string.IsNullOrWhiteSpace(name))
					names.Add(name);
			}
			return names;
		}
	}
}
