// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Microsoft.Extensions.Logging;
using Microsoft.Windows.AppNotifications;
using Microsoft.Windows.AppNotifications.Builder;
using System.Globalization;

namespace Files.App.Services.MediaMind
{
	// The one Windows notification about watched folders: how many files arrived, how many faces
	// were found in them and how many are duplicates. The engine decides when (nothing new for 30
	// minutes) and sends it as an "arrivals-summary" job; this only shows it. Runs from the job
	// feed, so it works with the window hidden in the tray.
	internal sealed class MediaMindArrivalNotifier
	{
		private readonly IGeneralSettingsService settings;
		private readonly ILogger logger;
		private readonly Lock gate = new();
		private readonly HashSet<string> notifiedJobs = [];

		public MediaMindArrivalNotifier(IMediaMindEngineService engine, IGeneralSettingsService settings, ILogger<App> logger)
		{
			this.settings = settings;
			this.logger = logger;
			engine.JobUpdated += Engine_JobUpdated;
		}

		private void Engine_JobUpdated(object? sender, JobSnapshot job)
		{
			if (job.Type != "arrivals-summary" || job.State != "succeeded" || job.Result is null)
				return;

			// The feed repeats a finished job (e.g. after a reconnect); each is told once
			lock (gate)
			{
				if (!notifiedJobs.Add(job.Id))
					return;
			}

			var files = IntOf(job.Result, "new");
			if (files == 0 || !settings.MediaMindNotifyArrivals)
				return;

			try
			{
				var notification = new AppNotificationBuilder()
					.AddArgument("mediamind", "suggestions")
					.AddText(string.Format(CultureInfo.CurrentCulture, Strings.MediaMindWatchDoneTitle.GetLocalizedResource(), files))
					.AddText(string.Format(CultureInfo.CurrentCulture, Strings.MediaMindWatchDoneFaces.GetLocalizedResource(), IntOf(job.Result, "faces")))
					.AddText(string.Format(CultureInfo.CurrentCulture, Strings.MediaMindWatchDoneDuplicates.GetLocalizedResource(), IntOf(job.Result, "duplicates")))
					.AddButton(new AppNotificationButton(Strings.MediaMindWatchOpenSuggestions.GetLocalizedResource())
						.AddArgument("mediamind", "suggestions"))
					.SetTag("arrivals")
					.SetGroup("mediamind")
					.BuildNotification();
				AppNotificationManager.Default.Show(notification);
				logger.LogInformation("MediaMind: showed the new-files notification.");
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "The new-files notification could not be shown.");
			}
		}

		private static int IntOf(Dictionary<string, object> result, string key)
		{
			if (result.TryGetValue(key, out var value) && value is JsonElement element && element.ValueKind == JsonValueKind.Number && element.TryGetInt32(out var number))
				return number;
			return 0;
		}
	}
}
