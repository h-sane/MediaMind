// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using System.Net;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// The answers on the inbox cards (docs/WATCHDOG_PLAN.md §5). Each one shows on its own card
	// while it runs and how it ended: working, done (the card leaves a moment later) or the error
	// with the buttons still there to try again.
	public sealed partial class SuggestionsViewModel
	{
		private static string T(string key)
			=> key.GetLocalizedResource();

		private static string F(string key, params object?[] args)
			=> Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);

		// removeAfterMs: how long "done" stays on the card; 0 takes the card away at once.
		// conflictText: what a 409 means for this action (the file changed or is gone).
		private async Task RunInboxActionAsync(SuggestionItem item, string busyText, string doneText, int removeAfterMs, string failedKey, string? conflictText, Func<MediaMindApiClient, Task<InboxActionResult>> call)
		{
			var api = engine.Api;
			if (api is null)
			{
				await Ui(() => item.ShowError(T("MediaMind_EngineUnavailable")));
				return;
			}

			await Ui(() => item.ShowBusy(busyText));
			try
			{
				var result = await call(api);
				if (result.Status is "error" or "failed")
				{
					await Ui(() => item.ShowError(F(failedKey, string.IsNullOrEmpty(result.Detail) ? result.Status : result.Detail)));
					return;
				}

				// A job does the work: the card stays "working" until it ends, and the strip shows it too.
				if (!string.IsNullOrEmpty(result.JobId))
				{
					var jobId = result.JobId;
					await Ui(() =>
					{
						item.DoneAfterJob = doneText;
						item.JobId = jobId;
					});

					// It may have finished before its id was written on the card.
					var job = await api.Jobs.GetAsync(jobId);
					if (job.State is "succeeded" or "failed" or "cancelled")
						await JobEndedAsync(job);
					return;
				}

				if (removeAfterMs <= 0)
				{
					await Ui(() => Items.Remove(item));
					return;
				}

				await Ui(() => item.ShowDone(doneText));
				await RemoveAfterAsync(item, removeAfterMs);
			}
			catch (MediaMindApiException ex) when (ex.StatusCode == HttpStatusCode.Conflict && conflictText is not null)
			{
				logger.LogInformation(ex, "Inbox action on {Kind} {Id} refused: the file changed or is gone.", item.Kind, item.InboxId);
				var message = conflictText ?? string.Empty;
				await Ui(() => item.ShowError(message));
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Inbox action on {Kind} {Id} failed.", item.Kind, item.InboxId);
				await Ui(() => item.ShowError(F(failedKey, ex.Message)));
			}
		}

		private async Task RemoveAfterAsync(SuggestionItem item, int milliseconds)
		{
			await Task.Delay(milliseconds);
			await Ui(() => Items.Remove(item));
		}

		// The job a card started has ended: the card says how.
		private Task JobEndedAsync(JobSnapshot job)
			=> Ui(() =>
			{
				var item = Items.FirstOrDefault(i => i.JobId == job.Id);
				if (item is null)
					return;

				item.JobId = null;
				if (job.State == "succeeded")
				{
					item.ShowDone(item.DoneAfterJob);
					_ = RemoveAfterAsync(item, 2500);
				}
				else
				{
					item.ShowError(F("MediaMindInbox_ActionFailed", job.State == "cancelled" ? T("MediaMindInbox_JobStopped") : job.Error));
				}
			});

		// Filed for you

		public Task UndoFiledAsync(SuggestionItem item)
			=> RunInboxActionAsync(item, T("MediaMindInbox_UndoBusy"), T("MediaMindInbox_UndoDone"), 2500, "MediaMindInbox_UndoFailed", null, api => api.Inbox.UndoFiledAsync(item.InboxId));

		public Task DismissFiledAsync(SuggestionItem item)
			=> RunInboxActionAsync(item, T("MediaMindInbox_Working"), string.Empty, 0, "MediaMindInbox_ActionFailed", null, api => api.Inbox.DismissFiledAsync(item.InboxId));

		// Who is this?

		public Task NameUnknownGroupAsync(SuggestionItem item)
		{
			var name = item.NameText.Trim();
			if (name.Length == 0)
				return Task.CompletedTask;
			return RunInboxActionAsync(item, T("MediaMindInbox_Saving"), F("MediaMindInbox_NamedDone", name), 3000, "MediaMindInbox_NameFailed", null, api => api.Inbox.NameUnknownGroupAsync(item.InboxId, name));
		}

		public Task DismissUnknownGroupAsync(SuggestionItem item)
			=> RunInboxActionAsync(item, T("MediaMindInbox_Working"), string.Empty, 0, "MediaMindInbox_ActionFailed", null, api => api.Inbox.DismissUnknownGroupAsync(item.InboxId));

		// Copies: the caller has already asked before a removal.

		public Task KeepCopyAsync(SuggestionItem item)
			=> RunInboxActionAsync(item, T("MediaMindInbox_Working"), T("MediaMindInbox_CopyKept"), 2000, "MediaMindInbox_ActionFailed", null, api => api.Inbox.KeepCopyAsync(item.InboxId));

		public Task RemoveCopyAsync(SuggestionItem item, bool permanent)
			=> RunInboxActionAsync(item, T("MediaMindInbox_Removing"), T("MediaMindInbox_CopyRemoved"), 2500, "MediaMindInbox_CopyRemoveFailed", T("MediaMindInbox_CopyChanged"), api => api.Inbox.RemoveCopyAsync(item.InboxId, permanent));

		// Home folder: the folder the user picked becomes this person's folder, for that name in
		// every folder. Nothing moves now; their next pictures can be filed there.

		public async Task SetHomeFolderAsync(SuggestionItem item, string folder)
		{
			var api = engine.Api;
			if (api is null)
			{
				await Ui(() => item.ShowError(T("MediaMind_EngineUnavailable")));
				return;
			}

			await Ui(() => item.ShowBusy(T("MediaMindInbox_Saving")));
			try
			{
				var result = await api.Teach.SetPrimaryLocationAsync(item.LibraryId, item.PersonId, folder);
				Utils.MediaMind.FolderPicker.Remember(result.PrimaryLocation);
				await Ui(() => item.ShowDone(F("MediaMindInbox_HomeDone", item.PersonName, result.PrimaryLocation ?? folder)));
				await RemoveAfterAsync(item, 4000);
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Could not set the home folder of person {PersonId} in {LibraryId}.", item.PersonId, item.LibraryId);
				await Ui(() => item.ShowError(F("MediaMindInbox_HomeFailed", ex.Message)));
			}
		}

		public Task DismissNeedsHomeAsync(SuggestionItem item)
			=> RunInboxActionAsync(item, T("MediaMindInbox_Working"), string.Empty, 0, "MediaMindInbox_ActionFailed", null, api => api.Inbox.DismissNeedsHomeAsync(item.PersonName));

		// Empty panel: "Watch a folder…"

		public async Task WatchFolderAsync()
		{
			if (IsWatchBusy || !Utils.MediaMind.FolderPicker.Pick(out var folder))
				return;

			var name = Utils.MediaMind.WatchedFolders.FolderName(folder);
			IsWatchBusy = true;
			WatchMessage = F("MediaMind_WatchWorking", name);
			try
			{
				var status = await Utils.MediaMind.WatchedFolders.SetAsync(folder, true);
				WatchMessage = status.CoveredBy is not null && !status.Watched
					? F("MediaMind_WatchCovered", name, status.CoveredBy.Name)
					: F("MediaMind_WatchStarted", name);
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Could not start watching a folder from the Suggestions panel.");
				WatchMessage = F("MediaMind_WatchFailed", name, ex.Message);
			}
			finally
			{
				IsWatchBusy = false;
			}
		}
	}
}
