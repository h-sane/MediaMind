// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Windows.ApplicationModel;

namespace Files.App.Utils.MediaMind
{
	// Start at Windows sign-in (WATCHDOG_PLAN D10): the package's StartupTask, the same one the
	// Advanced settings switch drives. It is on by default: MediaMind turns it on once, and after
	// that the user's choice stands. A task turned off in Task Manager or by a policy stays off.
	// Keeping running in the tray when the window closes is turned on once the same way.
	internal static class MediaMindStartup
	{
		public const string TaskId = "3AA55462-A5FA-4933-88C4-712D0B6CDEBB";

		public static async Task<StartupTaskState> ReadStateAsync()
		{
			try
			{
				return (await StartupTask.GetAsync(TaskId)).State;
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "The startup task state could not be read.");
				return StartupTaskState.Disabled;
			}
		}

		// The state after the change.
		public static async Task<StartupTaskState> SetAsync(bool enabled)
		{
			try
			{
				var task = await StartupTask.GetAsync(TaskId);
				if (enabled)
					return await task.RequestEnableAsync();
				task.Disable();
				return task.State;
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "The startup task could not be changed.");
				return await ReadStateAsync();
			}
		}

		public static async Task ApplyDefaultAsync()
		{
			try
			{
				var userSettings = Ioc.Default.GetRequiredService<IUserSettingsService>();
				var settings = userSettings.AppSettingsService;
				// Files saved its own default (off) in existing settings, so the new default needs this once.
				if (!settings.MediaMindBackgroundDefaultApplied)
				{
					userSettings.GeneralSettingsService.LeaveAppRunning = true;
					settings.MediaMindBackgroundDefaultApplied = true;
				}
				if (settings.MediaMindStartupDefaultApplied)
					return;
				if (await ReadStateAsync() == StartupTaskState.Disabled)
					await SetAsync(true);
				settings.MediaMindStartupDefaultApplied = true;
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "Start at sign-in could not be turned on.");
			}
		}
	}
}
