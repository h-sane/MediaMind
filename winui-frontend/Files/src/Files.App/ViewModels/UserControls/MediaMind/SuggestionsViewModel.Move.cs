// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using System.Text.Json;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// Moving the people ticked in a folder's Ready to move, as one move with one Undo. It takes the
	// same files as Move on each person's page in Who's who, and waits its turn like that one.
	public sealed partial class SuggestionsViewModel
	{
		private const string MoveKey = "move:picked";

		private string statusLibrary = string.Empty;
		private string? undoManifest;
		private bool statusCopies;

		public bool StatusOpen { get; private set; }

		public InfoBarSeverity StatusSeverity { get; private set; }

		public string StatusTitle { get; private set; } = string.Empty;

		public string StatusMessage { get; private set; } = string.Empty;

		public Visibility StatusVisibility => StatusOpen ? Visibility.Visible : Visibility.Collapsed;

		public Visibility StatusUndoVisibility => undoManifest is not null ? Visibility.Visible : Visibility.Collapsed;

		public Visibility StatusCopiesVisibility => statusCopies ? Visibility.Visible : Visibility.Collapsed;

		private Task ShowStatusAsync(InfoBarSeverity severity, string title, string message = "", string library = "", string? undo = null, bool copies = false)
			=> Ui(() =>
			{
				StatusSeverity = severity;
				StatusTitle = title;
				StatusMessage = message;
				statusLibrary = library;
				undoManifest = undo;
				statusCopies = copies;
				SetStatusOpen(true);
			});

		public void CloseStatus()
			=> SetStatusOpen(false);

		private void SetStatusOpen(bool open)
		{
			StatusOpen = open;
			OnPropertyChanged(nameof(StatusSeverity));
			OnPropertyChanged(nameof(StatusTitle));
			OnPropertyChanged(nameof(StatusMessage));
			OnPropertyChanged(nameof(StatusUndoVisibility));
			OnPropertyChanged(nameof(StatusCopiesVisibility));
			OnPropertyChanged(nameof(StatusVisibility));
		}

		// The user agreed to these rows (SuggestionsView asks first).
		public async Task MoveAsync(SuggestionTileViewModel tile, IReadOnlyList<SuggestionRowViewModel> picked)
		{
			var library = tile.LibraryId;
			if (picked.Count == 0 || !LibraryQueue.TryClaim(library, MoveKey))
				return;
			var people = picked.Where(r => r.IsPerson).Select(r => r.Title).ToList();
			var groups = picked.Any(r => !r.IsPerson);
			var where = people.Count == 1 && !groups
				? SystemIO.Path.GetFileName((picked[0].Folder ?? string.Empty).TrimEnd('\\'))
				: Strings.MediaMind_InboxTheirFolders.GetLocalizedResource();
			tile.MovingText = Strings.MediaMind_MoveWaiting.GetLocalizedResource();
			try
			{
				await LibraryQueue.RunAsync(library, MoveKey, async () =>
				{
					var api = await ApiAsync();
					var job = await StartWhenFreeAsync(() => api.Teach.InboxMovePeopleAsync(library, people, groups));
					logger.LogInformation("Suggestions: moving the files of {People} people (job {Job})", people.Count, job.Id);
					while (job.State is not ("succeeded" or "failed" or "cancelled"))
					{
						await Task.Delay(700);
						job = await api.Scans.GetAsync(library, job.Id);
						var text = job.Phase == "moving" && job.Total > 0
							? string.Format(Strings.MediaMindSuggest_Moving.GetLocalizedResource(), job.Done, job.Total)
							: Strings.MediaMind_MoveWaiting.GetLocalizedResource();
						await Ui(() => tile.MovingText = text);
					}
					await ShowMovedAsync(job, library, where);
				});
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Suggestions: the move failed");
				await ShowStatusAsync(InfoBarSeverity.Error, Strings.MediaMindSuggest_MoveFailed.GetLocalizedResource(), ex.Message);
			}
			await Ui(() => tile.MovingText = null);
			_ = App.PeopleManager.RefreshAsync();
			await RefreshAsync();
		}

		private Task ShowMovedAsync(JobSnapshot job, string library, string where)
		{
			if (job.State == "failed")
				throw new InvalidOperationException(string.IsNullOrEmpty(job.Error) ? job.State : job.Error);
			if (job.State == "cancelled")
			{
				var back = Number(job, "rolled_back");
				return ShowStatusAsync(InfoBarSeverity.Informational, Strings.MediaMind_TeachMoveStoppedTitle.GetLocalizedResource(), back > 0
					? Counts.Format(Strings.MediaMind_JobStoppedPutBack.GetLocalizedResource(), back)
					: Strings.MediaMind_JobStoppedNothingMoved.GetLocalizedResource());
			}

			var moved = Number(job, "moved");
			var copies = Number(job, "to_duplicates");
			var manifest = job.Result is not null && job.Result.TryGetValue("manifest_path", out var path) && path is JsonElement { ValueKind: JsonValueKind.String } text ? text.GetString() : null;
			return ShowStatusAsync(copies == 0 ? InfoBarSeverity.Success : InfoBarSeverity.Informational,
				Counts.Format(Strings.MediaMind_InboxMovedTitle.GetLocalizedResource(), moved, where),
				copies == 0 ? Strings.MediaMind_InboxMovedMessage.GetLocalizedResource() : Counts.Format(Strings.MediaMind_CopiesFound.GetLocalizedResource(), copies),
				library, moved > 0 ? manifest : null, copies > 0);
		}

		private static int Number(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var value) && int.TryParse(value?.ToString(), out var number) ? number : 0;

		// Something else has this folder: the move waits for it instead of being given up.
		private static async Task<JobSnapshot> StartWhenFreeAsync(Func<Task<JobSnapshot>> start)
		{
			for (var tries = 0; ; tries++)
			{
				try
				{
					return await start();
				}
				catch (MediaMindApiException ex) when (ex.StatusCode is System.Net.HttpStatusCode.Conflict && !ex.IsLibraryOffline && tries < 720)
				{
					await Task.Delay(5000);
				}
			}
		}

		private async Task<MediaMindApiClient> ApiAsync()
			=> await engine.EnsureStartedAsync(CancellationToken.None) && engine.Api is { } api
				? api
				: throw new InvalidOperationException("MediaMind_EngineUnavailable".GetLocalizedResource());

		public async Task UndoMoveAsync()
		{
			if (undoManifest is not { } manifest)
				return;
			var library = statusLibrary;
			await ShowStatusAsync(InfoBarSeverity.Informational, Strings.MediaMind_ActivityUndoingMove.GetLocalizedResource());
			try
			{
				await LibraryQueue.RunAsync(library, "undo", async () =>
				{
					var report = await (await ApiAsync()).GlobalPeople.UndoMoveAsync(manifest);
					await ShowStatusAsync(report.Ok ? InfoBarSeverity.Success : InfoBarSeverity.Warning,
						Counts.Format(Strings.MediaMind_InboxUndoneTitle.GetLocalizedResource(), report.Handled),
						report.Ok ? string.Empty : Strings.MediaMind_InboxUndonePartly.GetLocalizedResource(),
						library, report.Ok ? null : manifest);
				});
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Suggestions: the undo failed");
				await ShowStatusAsync(InfoBarSeverity.Error, Strings.MediaMindSuggest_UndoFailed.GetLocalizedResource(), ex.Message, library, manifest);
			}
			_ = App.PeopleManager.RefreshAsync();
			await RefreshAsync();
		}

		public Task OpenCopiesAsync()
			=> SuggestionsNavigation.OpenAsync($"duplicates:{statusLibrary}::");
	}
}
