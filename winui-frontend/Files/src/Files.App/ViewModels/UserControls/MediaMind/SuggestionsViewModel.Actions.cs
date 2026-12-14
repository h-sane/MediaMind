// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// The answers on the Suggestions page, for a whole row, the pictures picked in it, or the one
	// picture in the viewer. Each shows where it was given: working, done, or why it failed, with
	// the buttons still there to try again. Removals are asked about first, by the view.
	public sealed partial class SuggestionsViewModel
	{
		private static string T(string key)
			=> key.GetLocalizedResource();

		private static string F(string key, params object?[] args)
			=> Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);

		// Jobs an answer started, and the row waiting for them.
		private readonly Dictionary<string, SuggestionGroup> jobOwners = [];

		private static string Reason(Exception ex)
			=> ex.Message;

		// Runs `call` for each picture in turn: answered ones leave the row, a failure stops there and says why.
		private async Task EachAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries, string busy, string done, Func<MediaMindApiClient, SuggestionEntry, Task> call)
		{
			if (engine.Api is not { } api)
			{
				await Ui(() => group.ShowError(T("MediaMind_EngineUnavailable")));
				return;
			}
			await Ui(() => group.ShowBusy(busy));
			var answered = new List<SuggestionEntry>();
			foreach (var entry in entries)
			{
				try
				{
					await Ui(() => entry.State = busy);
					await call(api, entry);
					answered.Add(entry);
				}
				catch (Exception ex)
				{
					logger.LogWarning(ex, "Suggestions: answer on {Kind} {Key} failed.", group.Kind, entry.Key);
					await Ui(() =>
					{
						entry.State = string.Empty;
						RemoveEntries(group, answered);
						group.ShowError(F("MediaMindInbox_ActionFailed", Reason(ex)));
					});
					return;
				}
			}
			await Ui(() =>
			{
				group.ShowDone(done);
				RemoveEntries(group, answered);
			});
		}

		// A whole-row answer that the engine may run as a job: the row stays "working" until it ends.
		private async Task RowAsync(SuggestionGroup group, string busy, string done, bool removeRow, Func<MediaMindApiClient, Task<InboxActionResult>> call)
		{
			if (engine.Api is not { } api)
			{
				await Ui(() => group.ShowError(T("MediaMind_EngineUnavailable")));
				return;
			}
			await Ui(() => group.ShowBusy(busy));
			try
			{
				var result = await call(api);
				if (result.Status is "error" or "failed")
				{
					await Ui(() => group.ShowError(F("MediaMindInbox_ActionFailed", string.IsNullOrEmpty(result.Detail) ? result.Status : result.Detail)));
					return;
				}
				if (!string.IsNullOrEmpty(result.JobId))
				{
					var jobId = result.JobId;
					await Ui(() =>
					{
						group.DoneAfterJob = done;
						jobOwners[jobId] = group;
					});
					var job = await api.Jobs.GetAsync(jobId);
					if (job.State is "succeeded" or "failed" or "cancelled")
						await JobEndedAsync(job);
					return;
				}
				await Ui(() =>
				{
					group.ShowDone(done);
					if (removeRow)
						RemoveGroup(group);
				});
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Suggestions: answer on {Kind} {Key} failed.", group.Kind, group.Key);
				await Ui(() => group.ShowError(F("MediaMindInbox_ActionFailed", Reason(ex))));
			}
		}

		private Task JobEndedAsync(JobSnapshot job)
			=> Ui(() =>
			{
				if (!jobOwners.Remove(job.Id, out var group))
					return;
				if (job.State == "succeeded")
					group.ShowDone(group.DoneAfterJob);
				else
					group.ShowError(F("MediaMindInbox_ActionFailed", job.State == "cancelled" ? T("MediaMindInbox_JobStopped") : job.Error));
			});

		// ---- Copies ----

		// side "new": the copies that arrived; "there": the ones already there; "both": the two of each
		// pair. To the Recycle Bin (permanent: a drive without one, and the user agreed).
		public Task RemoveCopiesAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries, string side, bool permanent)
		{
			var busy = F(Strings.MediaMindSugg_Removing, entries.Count);
			var done = side switch
			{
				"there" => F(Strings.MediaMindSugg_RemovedThere, entries.Count),
				"both" => F(Strings.MediaMindSugg_RemovedBoth, entries.Count),
				_ => F(Strings.MediaMindSugg_Removed, entries.Count),
			};
			// One copy too: only the job can take the time to compare large files in full.
			var ids = entries.Select(e => e.CopyId).ToList();
			foreach (var entry in entries)
				entry.State = busy;
			return RowAsync(group, busy, done, false, api => api.Inbox.RemoveCopiesAsync(ids, permanent, side));
		}

		// Duplicate flags: the flagged file and the one it matched, both to the Recycle Bin.
		public Task DeleteBothFlaggedAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries, bool permanent)
			=> EachAsync(group, entries, F(Strings.MediaMindSugg_Removing, entries.Count), F(Strings.MediaMindSugg_RemovedBoth, entries.Count),
				(api, e) => api.DuplicateFlags.RemoveAsync(e.LibraryId, e.FlagId, both: true, permanent));

		public Task KeepCopiesAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries)
			=> EachAsync(group, entries, T(Strings.MediaMindInbox_Working), F(Strings.MediaMindSugg_Kept, entries.Count), (api, e) => api.Inbox.KeepCopyAsync(e.CopyId));

		// ---- Duplicate flags ----

		public Task RemoveFlaggedAsync(SuggestionGroup group, SuggestionEntry entry, bool permanent)
			=> EachAsync(group, new[] { entry }, T(Strings.MediaMindInbox_Removing), T(Strings.MediaMindInbox_CopyRemoved),
				(api, e) => api.DuplicateFlags.RemoveAsync(e.LibraryId, e.FlagId, both: false, permanent));

		public Task NotDuplicatesAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries)
			=> EachAsync(group, entries, T(Strings.MediaMindInbox_Working), F(Strings.MediaMindSugg_Kept, entries.Count), (api, e) => api.DuplicateFlags.DismissAsync(e.LibraryId, e.FlagId));

		// ---- "Is this Kestrel?" ----

		// yes: they are; no: they aren't; someoneElse: they are that name (made in that folder if new there).
		public async Task AnswerQuestionsAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries, bool yes, string? someoneElse = null)
		{
			if (engine.Api is not { } api)
			{
				group.ShowError(T("MediaMind_EngineUnavailable"));
				return;
			}
			var name = someoneElse?.Trim();
			var done = !string.IsNullOrEmpty(name) ? F(Strings.MediaMindSugg_AnsweredElse, entries.Count, name)
				: yes ? F(Strings.MediaMindSugg_AnsweredYes, entries.Count, group.PersonName)
				: F(Strings.MediaMindSugg_AnsweredNo, entries.Count, group.PersonName);
			group.ShowBusy(T(Strings.MediaMindInbox_Saving));
			foreach (var entry in entries)
				entry.State = T(Strings.MediaMindInbox_Saving);
			try
			{
				foreach (var library in entries.GroupBy(e => e.LibraryId))
				{
					var decisions = library.Select(e => new PendingDecisionItem(
						e.PendingId, yes || !string.IsNullOrEmpty(name) ? "confirmed" : "rejected",
						FaceId: e.FaceId, PersonId: e.PersonId,
						ReassignToName: string.IsNullOrEmpty(name) ? null : name)).ToList();
					await api.Pending.DecideAsync(library.Key, decisions);
				}
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Suggestions: answering about {Person} failed.", group.PersonName);
				await Ui(() =>
				{
					foreach (var entry in entries)
						entry.State = string.Empty;
					group.ShowError(F("MediaMindInbox_ActionFailed", Reason(ex)));
				});
				return;
			}
			await Ui(() =>
			{
				group.ShowDone(done);
				RemoveEntries(group, entries);
			});
			if (!string.IsNullOrEmpty(name) && !PersonNames.Contains(name, StringComparer.CurrentCultureIgnoreCase))
				await LoadNamesAsync(api);
		}

		// ---- Delete the pictures themselves ----

		// For a row that asks about people (who it is, someone new, filed, the wrong folder): the
		// files go to the Recycle Bin (the view asked first), then the folder forgets what is gone,
		// so their questions leave every page. A file that could not be deleted stays in the row.
		public async Task DeletePicturesAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries, bool permanent)
		{
			if (engine.Api is not { } api)
			{
				group.ShowError(T("MediaMind_EngineUnavailable"));
				return;
			}
			var paths = entries.Select(e => e.Path).Where(p => !string.IsNullOrEmpty(p)).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
			if (paths.Count == 0)
				return;
			group.ShowBusy(F(Strings.MediaMindSugg_DeletingPictures, paths.Count));
			foreach (var entry in entries)
				entry.State = T(Strings.MediaMindInbox_Removing);
			var failed = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
			try
			{
				var report = await api.FsOps.DeleteAsync(paths, permanent);
				foreach (var row in report.Entries.Where(r => !string.IsNullOrEmpty(r.Error)))
					failed.Add(row.Source);
				if (!report.Ok && failed.Count == 0)
					failed.UnionWith(paths);
				foreach (var library in entries.Select(e => e.LibraryId).Concat(entries.Select(e => e.FaceLibraryId))
					.Where(id => id.Length > 0).Distinct())
				{
					try
					{
						await api.Teach.ForgetMissingAsync(library);
					}
					catch (Exception ex)
					{
						// The next refresh of that folder forgets them instead.
						logger.LogWarning(ex, "Suggestions: forgetting deleted files in {Library} failed.", library);
					}
				}
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Suggestions: deleting pictures from {Kind} failed.", group.Kind);
				await Ui(() =>
				{
					foreach (var entry in entries)
						entry.State = string.Empty;
					group.ShowError(F("MediaMindInbox_ActionFailed", Reason(ex)));
				});
				return;
			}
			var deleted = entries.Where(e => !failed.Contains(e.Path)).ToList();
			var gone = paths.Count - failed.Count;
			await Ui(() =>
			{
				foreach (var entry in entries.Where(e => failed.Contains(e.Path)))
					entry.State = string.Empty;
				RemoveEntries(group, deleted);
				if (failed.Count > 0)
					group.ShowError(F(Strings.MediaMindSugg_DeleteSomeFailed, gone, failed.Count));
				else
					group.ShowDone(F(Strings.MediaMindSugg_DeletedPictures, gone));
			});
			_ = RefreshAsync();
		}

		// ---- Someone new ----

		public Task NameUnknownAsync(SuggestionGroup group, string name)
			=> RowAsync(group, T(Strings.MediaMindInbox_Saving), F("MediaMindInbox_NamedDone", name.Trim()), true, api => api.Inbox.NameUnknownGroupAsync(group.InboxId, name.Trim()));

		public Task NotSomeoneToFollowAsync(SuggestionGroup group)
			=> RowAsync(group, T(Strings.MediaMindInbox_Working), string.Empty, true, api => api.Inbox.DismissUnknownGroupAsync(group.InboxId));

		public Task NotThisOneAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries)
			=> EachAsync(group, entries, T(Strings.MediaMindInbox_Working), F(Strings.MediaMindSugg_Dropped, entries.Count),
				(api, e) => api.Inbox.DropUnknownFaceAsync(group.InboxId, new InboxFaceRef(e.LibraryId, e.FaceId)));

		// ---- Same person? ----

		// "Same person": the second new face's pictures join the first, then the list is read again
		// so the two "Someone new" rows show as one.
		public async Task MergeSameAsync(SuggestionGroup group)
		{
			await RowAsync(group, T(Strings.MediaMindInbox_Working), T(Strings.MediaMindSugg_SameMerged), true,
				api => api.Inbox.MergeUnknownGroupsAsync(group.InboxId, [group.OtherInboxId]));
			await RefreshAsync();
		}

		// "Not the same person": both stay, and they are not suggested together again.
		public Task KeepApartAsync(SuggestionGroup group)
			=> RowAsync(group, T(Strings.MediaMindInbox_Working), T(Strings.MediaMindSugg_SameApart), true,
				api => api.Inbox.KeepUnknownGroupsApartAsync(group.InboxId, group.OtherInboxId));

		// ---- Filed for you ----

		public async Task UndoFiledAsync(SuggestionGroup group)
		{
			foreach (var id in group.BatchIds)
				await RowAsync(group, T(Strings.MediaMindInbox_UndoBusy), T(Strings.MediaMindInbox_UndoDone), false, api => api.Inbox.UndoFiledAsync(id));
		}

		public async Task DoneFiledAsync(SuggestionGroup group)
		{
			foreach (var id in group.BatchIds)
				await RowAsync(group, T(Strings.MediaMindInbox_Working), string.Empty, false, api => api.Inbox.DismissFiledAsync(id));
			await Ui(() => RemoveGroup(group));
		}

		public Task PutBackAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries)
			=> EachAsync(group, entries, T(Strings.MediaMindInbox_UndoBusy), F(Strings.MediaMindSugg_PutBack, entries.Count),
				async (api, e) => await api.Inbox.UndoFiledOneAsync(e.BatchId, e.Path));

		// ---- Home folder ----

		public async Task SetHomeFolderAsync(SuggestionGroup group, string folder)
		{
			if (engine.Api is not { } api)
			{
				group.ShowError(T("MediaMind_EngineUnavailable"));
				return;
			}
			group.ShowBusy(T(Strings.MediaMindInbox_Saving));
			try
			{
				var result = await api.Teach.SetPrimaryLocationAsync(group.LibraryId, group.PersonId, folder);
				Utils.MediaMind.FolderPicker.Remember(result.PrimaryLocation);
				await Ui(() => group.ShowDone(F("MediaMindInbox_HomeDone", group.PersonName, result.PrimaryLocation ?? folder)));
				await Task.Delay(2500);
				await Ui(() => RemoveGroup(group));
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Could not set the home folder of person {PersonId} in {LibraryId}.", group.PersonId, group.LibraryId);
				await Ui(() => group.ShowError(F("MediaMindInbox_HomeFailed", ex.Message)));
			}
		}

		public Task NotNowHomeAsync(SuggestionGroup group)
			=> RowAsync(group, T(Strings.MediaMindInbox_Working), string.Empty, true, api => api.Inbox.DismissNeedsHomeAsync(group.PersonName));

		// ---- Folder check ----

		// "Move out": the model was right; the next sort moves the file out of the person's folder.
		public Task MoveOutAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries)
			=> EachAsync(group, entries, T(Strings.MediaMindInbox_Working), F(Strings.MediaMindSugg_MovedOut, entries.Count), async (api, e) =>
			{
				var result = await api.Bindings.ListAsync(e.LibraryId);
				if (result.Bindings.FirstOrDefault(b => b.Id == e.BindingId) is not { } binding)
					return;
				var accepted = new HashSet<long>(binding.AcceptedOutlierFileIds) { e.FileId };
				await api.Bindings.SetOutliersAsync(e.LibraryId, e.BindingId, accepted.ToList());
			});

		// "Keep here": it stays (frozen is the default), so nothing to tell the engine.
		public void KeepHere(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries)
		{
			RemoveEntries(group, entries);
			group.ShowDone(F(Strings.MediaMindSugg_Kept, entries.Count));
		}

		// ---- In the wrong person's folder ----

		// Each picture goes to the folder of the person it shows, one at a time (copy, then the
		// original leaves; the move can be undone from the activity history like any other).
		// A picture whose people have no single home folder stays, and the row says why.
		public async Task MoveMisplacedAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries)
		{
			var movable = entries.Where(e => e.MoveTo.Length > 0).ToList();
			var stuck = entries.Count - movable.Count;
			if (movable.Count == 0)
			{
				group.ShowError(F(Strings.MediaMindSugg_WrongNoHome, stuck));
				return;
			}
			await EachAsync(group, movable, T(Strings.MediaMindSugg_WrongMoving), F(Strings.MediaMindSugg_WrongMoved, movable.Count), async (api, e) =>
			{
				var result = await api.Inbox.MoveMisplacedAsync(e.MisplacedId);
				if (string.IsNullOrEmpty(result.JobId))
					throw new InvalidOperationException(result.Detail ?? result.Status);
				await WaitForJobAsync(api, result.JobId);
			});
			if (stuck > 0)
				await Ui(() => group.ShowError(F(Strings.MediaMindSugg_WrongNoHome, stuck)));
		}

		// "It belongs here": stays where it is and is not asked about again.
		public Task KeepMisplacedAsync(SuggestionGroup group, IReadOnlyList<SuggestionEntry> entries)
			=> EachAsync(group, entries, T(Strings.MediaMindInbox_Working), F(Strings.MediaMindSugg_Kept, entries.Count),
				(api, e) => api.Inbox.KeepMisplacedAsync(e.MisplacedId));

		// ---- Ready to move ----

		// "Move from all folders": the person's ready pictures from every folder on the row, into
		// their folder, one folder after another (each one undoable on its own). A folder that is
		// busy or offline is left for later and the row says so; the next read shows what is left.
		public async Task MoveEverywhereAsync(SuggestionGroup group)
		{
			if (engine.Api is not { } api)
			{
				group.ShowError(T("MediaMind_EngineUnavailable"));
				return;
			}
			group.ShowBusy(F(Strings.MediaMindSugg_ReadyMoving, group.Count, group.PersonName));
			try
			{
				var started = await api.Inbox.MoveEverywhereAsync(group.PersonName, group.ReadyFolders.Select(f => f.LibraryId).ToList());
				var job = await JobEndAsync(api, started.Id);
				if (job.State != "succeeded")
				{
					await Ui(() => group.ShowError(F("MediaMindInbox_ActionFailed", job.State == "cancelled" ? T("MediaMindInbox_JobStopped") : job.Error)));
					return;
				}
				var moved = ResultInt(job, "moved");
				var copies = ResultCount(job, "already_there_files");
				var skipped = SkippedFolders(job);
				var errors = ResultCount(job, "errors");
				var text = F(Strings.MediaMindSugg_ReadyMoved, moved, group.PersonName);
				if (copies > 0)
					text += " " + F(Strings.MediaMindSugg_ReadyCopies, copies);
				if (skipped > 0)
					text += " " + F(Strings.MediaMindSugg_ReadySkipped, skipped);
				await Ui(() =>
				{
					if (errors > 0)
						group.ShowError(text + " " + F(Strings.MediaMindSugg_ReadyErrors, errors));
					else
						group.ShowDone(text);
				});
				_ = RefreshAsync();
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Suggestions: moving {Person} from all folders failed.", group.PersonName);
				await Ui(() => group.ShowError(F("MediaMindInbox_ActionFailed", Reason(ex))));
			}
		}

		private static int ResultInt(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var v) && v is System.Text.Json.JsonElement e
				&& e.ValueKind == System.Text.Json.JsonValueKind.Number ? e.GetInt32() : 0;

		private static int ResultCount(JobSnapshot job, string key)
			=> job.Result is not null && job.Result.TryGetValue(key, out var v) && v is System.Text.Json.JsonElement e
				&& e.ValueKind == System.Text.Json.JsonValueKind.Array ? e.GetArrayLength() : 0;

		// Folders the move left alone because they were busy or offline.
		private static int SkippedFolders(JobSnapshot job)
		{
			if (job.Result is null || !job.Result.TryGetValue("folders", out var v) || v is not System.Text.Json.JsonElement e
				|| e.ValueKind != System.Text.Json.JsonValueKind.Array)
				return 0;
			return e.EnumerateArray().Count(f => f.TryGetProperty("skipped", out var s) && s.ValueKind == System.Text.Json.JsonValueKind.String);
		}

		// The job's last state, once it has ended.
		private static async Task<JobSnapshot> JobEndAsync(MediaMindApiClient api, string jobId)
		{
			while (true)
			{
				var job = await api.Jobs.GetAsync(jobId);
				if (job.State is "succeeded" or "failed" or "cancelled")
					return job;
				await Task.Delay(400);
			}
		}

		// Waits for a job an answer started; a failed or stopped job fails the answer.
		private static async Task WaitForJobAsync(MediaMindApiClient api, string jobId)
		{
			while (true)
			{
				var job = await api.Jobs.GetAsync(jobId);
				if (job.State == "succeeded")
					return;
				if (job.State is "failed" or "cancelled")
					throw new InvalidOperationException(job.State == "cancelled" ? T("MediaMindInbox_JobStopped") : job.Error);
				await Task.Delay(400);
			}
		}

		// ---- Empty page: "Watch a folder…" ----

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
				WatchMessage = Utils.MediaMind.WatchedFolders.StartedText(status);
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Could not start watching a folder from Suggestions.");
				WatchMessage = F("MediaMind_WatchFailed", name, ex.Message);
			}
			finally
			{
				IsWatchBusy = false;
			}
		}
	}
}
