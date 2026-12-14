// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.Shared.Helpers;
using Microsoft.Extensions.Logging;
using Microsoft.Windows.AppNotifications;
using Microsoft.Windows.AppNotifications.Builder;
using System.Globalization;
using Windows.Storage;

namespace Files.App.Services.MediaMind
{
	// Windows notifications for what arrives in watched folders (WATCHDOG_PLAN D11, §8): each exact
	// copy at once with Review (more than 3 in one batch: one notification for them), everything else
	// in at most one summary every 30 seconds that opens Suggestions. Runs from the engine's job feed,
	// so it works with the window hidden in the tray. Each kind can be turned off in Settings.
	internal sealed class MediaMindArrivalNotifier
	{
		private const int MostSingleCopyNotifications = 3;
		private const string NotificationGroup = "mediamind";
		// At most one summary this often, so a stream of new files is one notification, not dozens.
		private static readonly TimeSpan SummaryGap = TimeSpan.FromSeconds(30);
		// Notifications leave Windows' notification list by themselves: what waits stays in Suggestions.
		private static readonly TimeSpan Lasts = TimeSpan.FromMinutes(1);

		private readonly IMediaMindEngineService engine;
		private readonly IGeneralSettingsService settings;
		private readonly ILogger logger;
		private readonly Lock gate = new();
		private readonly HashSet<string> notifiedJobs = [];
		private Summary pending = new();
		private DateTime lastSummaryAt = DateTime.MinValue;
		private bool summaryScheduled;

		public MediaMindArrivalNotifier(IMediaMindEngineService engine, IGeneralSettingsService settings, ILogger<App> logger)
		{
			this.engine = engine;
			this.settings = settings;
			this.logger = logger;
			engine.JobUpdated += Engine_JobUpdated;
		}

		private void Engine_JobUpdated(object? sender, JobSnapshot job)
		{
			if (job.Type != "arrivals" || job.State != "succeeded" || job.Result is null)
				return;

			// The feed repeats a finished job (e.g. after a reconnect); each is told once
			lock (gate)
			{
				if (!notifiedJobs.Add(job.Id))
					return;
			}

			_ = NotifyAsync(job.Result);
		}

		private async Task NotifyAsync(Dictionary<string, object> result)
		{
			try
			{
				var folder = StringOf(result, "folder");
				var copies = CopiesOf(result);
				var copiesTold = 0;

				if (settings.MediaMindNotifyCopies && copies.Count > 0)
				{
					if (copies.Count > MostSingleCopyNotifications)
					{
						copiesTold = Math.Max(copies.Count, IntOf(result, "copies"));
						ShowManyCopies(folder, copiesTold);
					}
					else
					{
						foreach (var copy in copies)
							await ShowCopyAsync(folder, copy);
						copiesTold = copies.Count;
					}
				}

				if (settings.MediaMindNotifyArrivals)
					AddToSummary(folder, result, copiesTold);
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "An arrival notification could not be shown.");
			}
		}

		private async Task ShowCopyAsync(string folder, ArrivedCopy copy)
		{
			var id = copy.Id.ToString(CultureInfo.InvariantCulture);
			var isVideo = FileExtensionHelpers.IsVideoFile(SystemIO.Path.GetExtension(copy.Path));
			var text = string.Format(
				(isVideo ? Strings.MediaMindWatchNotifyCopyVideo : Strings.MediaMindWatchNotifyCopyPicture).GetLocalizedResource(),
				folder.Length > 0 ? folder : ParentName(copy.Path),
				copy.OtherFolder);

			var builder = new AppNotificationBuilder()
				.AddArgument("mediamind", "copy")
				.AddArgument("id", id)
				.AddText(text)
				.AddText(SystemIO.Path.GetFileName(copy.Path))
				.AddButton(new AppNotificationButton(Strings.MediaMindWatchReview.GetLocalizedResource())
					.AddArgument("mediamind", "copy")
					.AddArgument("id", id))
				.SetTag("copy-" + id)
				.SetGroup(NotificationGroup);

			var picture = await SavePictureAsync(copy);
			if (picture is not null)
				builder.SetInlineImage(picture);

			Show(builder.BuildNotification());
		}

		private static void Show(AppNotification notification)
		{
			notification.Expiration = DateTimeOffset.Now + Lasts;
			AppNotificationManager.Default.Show(notification);
		}

		private static void ShowManyCopies(string folder, int count)
		{
			var text = folder.Length > 0
				? string.Format(Strings.MediaMindWatchNotifyCopiesMany.GetLocalizedResource(), folder, count)
				: string.Format(Strings.MediaMindWatchNotifyCopiesManyAnywhere.GetLocalizedResource(), count);

			var notification = new AppNotificationBuilder()
				.AddArgument("mediamind", "suggestions")
				.AddText(text)
				.AddButton(new AppNotificationButton(Strings.MediaMindWatchReview.GetLocalizedResource())
					.AddArgument("mediamind", "suggestions"))
				.SetTag("copies")
				.SetGroup(NotificationGroup)
				.BuildNotification();
			Show(notification);
		}

		// The arrived copy's thumbnail in the app's temporary folder, for the notification; null if
		// it can't be had quickly (the notification is then shown without a picture).
		private async Task<Uri?> SavePictureAsync(ArrivedCopy copy)
		{
			try
			{
				if (engine.Api is null)
					return null;

				using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(5));
				var bytes = await engine.Api.Fs.ThumbnailAsync(copy.Path, 512, timeout.Token);
				if (bytes is null)
					return null;

				var name = $"mediamind-copy-{copy.Id.ToString(CultureInfo.InvariantCulture)}.jpg";
				await SystemIO.File.WriteAllBytesAsync(SystemIO.Path.Combine(ApplicationData.Current.TemporaryFolder.Path, name), bytes);
				return new Uri("ms-appdata:///temp/" + name);
			}
			catch (Exception ex)
			{
				logger.LogDebug(ex, "No picture for the copy notification.");
				return null;
			}
		}

		private void AddToSummary(string folder, Dictionary<string, object> result, int copiesTold)
		{
			var filed = IntOf(result, "filed");
			var questions = IntOf(result, "questions");
			// Same-folder duplicates (copies arriving together included) and copies of files elsewhere.
			var copies = Math.Max(0, Math.Max(IntOf(result, "copies"), IntOf(result, "duplicates") + IntOf(result, "copies_elsewhere")) - copiesTold);
			var ready = IntOf(result, "ready");
			var faces = IntOf(result, "unknown_groups");
			var groupPictures = IntOf(result, "group_pictures");
			var homeless = StringsOf(result, "needs_home");

			// New files that need nothing and were not filed are only shown in the app
			if (filed + ready + questions + copies + faces + groupPictures + homeless.Count == 0)
				return;

			lock (gate)
			{
				pending.Pictures += IntOf(result, "new");
				pending.Filed += filed;
				pending.Ready += ready;
				pending.Questions += questions;
				pending.Copies += copies;
				pending.Faces += faces;
				pending.GroupPictures += groupPictures;
				if (folder.Length > 0 && !pending.Folders.Contains(folder))
					pending.Folders.Add(folder);
				foreach (var name in StringsOf(result, "filed_to"))
				{
					if (!pending.FiledTo.Contains(name))
						pending.FiledTo.Add(name);
				}
				foreach (var name in homeless)
				{
					if (!pending.NeedsHome.Contains(name))
						pending.NeedsHome.Add(name);
				}

				var wait = lastSummaryAt + SummaryGap - DateTime.UtcNow;
				if (wait <= TimeSpan.Zero)
				{
					ShowSummary();
				}
				else if (!summaryScheduled)
				{
					summaryScheduled = true;
					_ = ShowSummaryLaterAsync(wait);
				}
			}
		}

		private async Task ShowSummaryLaterAsync(TimeSpan wait)
		{
			await Task.Delay(wait);
			lock (gate)
			{
				summaryScheduled = false;
				if (pending.Pictures > 0 || pending.Filed + pending.Ready + pending.Questions + pending.Copies + pending.Faces + pending.GroupPictures + pending.NeedsHome.Count > 0)
					ShowSummary();
			}
		}

		// Called under the gate.
		private void ShowSummary()
		{
			var summary = pending;
			pending = new();
			lastSummaryAt = DateTime.UtcNow;

			try
			{
				var title = summary.Folders.Count switch
				{
					0 => Strings.MediaMindWatchSummaryTitleAny.GetLocalizedResource(),
					1 => string.Format(Strings.MediaMindWatchSummaryTitle.GetLocalizedResource(), summary.Folders[0]),
					_ => string.Format(Strings.MediaMindWatchSummaryTitleMany.GetLocalizedResource(), summary.Folders.Count),
				};

				var parts = new List<string>();
				if (summary.Filed > 0)
				{
					var names = summary.FiledTo.Count == 0
						? Strings.MediaMindWatchSummaryPeoplesFolders.GetLocalizedResource()
						: string.Join(", ", summary.FiledTo.Take(3)) + (summary.FiledTo.Count > 3 ? "…" : string.Empty);
					parts.Add(string.Format(Strings.MediaMindWatchSummaryFiled.GetLocalizedResource(), summary.Filed, names));
				}
				if (summary.Ready > 0)
					parts.Add(Counts.Format(Strings.MediaMindWatchSummaryReady.GetLocalizedResource(), summary.Ready));
				if (summary.Questions > 0)
					parts.Add(string.Format(Strings.MediaMindWatchSummaryToCheck.GetLocalizedResource(), summary.Questions));
				if (summary.Copies > 0)
					parts.Add(Counts.Format(Strings.MediaMindWatchSummaryCopies.GetLocalizedResource(), summary.Copies));
				if (summary.Faces > 0)
					parts.Add(Counts.Format(Strings.MediaMindWatchSummaryFaces.GetLocalizedResource(), summary.Faces));
				if (summary.GroupPictures > 0)
					parts.Add(Counts.Format(Strings.MediaMindWatchSummaryGroupPictures.GetLocalizedResource(), summary.GroupPictures));
				if (summary.NeedsHome.Count > 0)
					parts.Add(string.Format(Strings.MediaMindWatchSummaryNeedsHome.GetLocalizedResource(),
						string.Join(", ", summary.NeedsHome.Take(3)) + (summary.NeedsHome.Count > 3 ? "…" : string.Empty)));

				var body = string.Format(
					Strings.MediaMindWatchSummaryBody.GetLocalizedResource(),
					Counts.Format(Strings.MediaMindWatchSummaryPictures.GetLocalizedResource(), summary.Pictures),
					string.Join(", ", parts));

				var notification = new AppNotificationBuilder()
					.AddArgument("mediamind", "suggestions")
					.AddText(title)
					.AddText(body)
					.AddButton(new AppNotificationButton(Strings.MediaMindWatchOpenSuggestions.GetLocalizedResource())
						.AddArgument("mediamind", "suggestions"))
					.SetTag("arrivals")
					.SetGroup(NotificationGroup)
					.BuildNotification();
				Show(notification);
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "The arrivals summary could not be shown.");
			}
		}

		private static string ParentName(string path)
			=> SystemIO.Path.GetFileName(SystemIO.Path.GetDirectoryName(path) ?? string.Empty);

		private static int IntOf(Dictionary<string, object> result, string key)
		{
			if (result.TryGetValue(key, out var value) && value is JsonElement element && element.ValueKind == JsonValueKind.Number && element.TryGetInt32(out var number))
				return number;
			return 0;
		}

		private static string StringOf(Dictionary<string, object> result, string key)
		{
			if (result.TryGetValue(key, out var value) && value is JsonElement element && element.ValueKind == JsonValueKind.String)
				return element.GetString() ?? string.Empty;
			return string.Empty;
		}

		private static List<string> StringsOf(Dictionary<string, object> result, string key)
		{
			var list = new List<string>();
			if (result.TryGetValue(key, out var value) && value is JsonElement element && element.ValueKind == JsonValueKind.Array)
			{
				foreach (var item in element.EnumerateArray())
				{
					if (item.ValueKind == JsonValueKind.String && !string.IsNullOrEmpty(item.GetString()))
						list.Add(item.GetString()!);
				}
			}
			return list;
		}

		private static List<ArrivedCopy> CopiesOf(Dictionary<string, object> result)
		{
			var list = new List<ArrivedCopy>();
			if (!result.TryGetValue("exact_copies", out var value) || value is not JsonElement element || element.ValueKind != JsonValueKind.Array)
				return list;

			foreach (var item in element.EnumerateArray())
			{
				if (item.ValueKind != JsonValueKind.Object)
					continue;
				if (!item.TryGetProperty("id", out var id) || !id.TryGetInt64(out var copyId))
					continue;
				var path = item.TryGetProperty("path", out var p) && p.ValueKind == JsonValueKind.String ? p.GetString() ?? string.Empty : string.Empty;
				var otherFolder = item.TryGetProperty("other_folder", out var f) && f.ValueKind == JsonValueKind.String ? f.GetString() ?? string.Empty : string.Empty;
				if (path.Length > 0)
					list.Add(new ArrivedCopy(copyId, path, otherFolder));
			}
			return list;
		}

		private sealed record ArrivedCopy(long Id, string Path, string OtherFolder);

		private sealed class Summary
		{
			public List<string> Folders { get; } = [];
			public List<string> FiledTo { get; } = [];
			public List<string> NeedsHome { get; } = [];
			public int Pictures { get; set; }
			public int Filed { get; set; }
			public int Ready { get; set; }
			public int Questions { get; set; }
			public int Copies { get; set; }
			public int Faces { get; set; }
			public int GroupPictures { get; set; }
		}
	}
}
