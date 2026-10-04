// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Windows.AppNotifications;
using Windows.ApplicationModel.Activation;

namespace Files.App.Utils.MediaMind
{
	// What a clicked MediaMind notification asks for: Review on a copy ("mediamind=copy", "id=12") or
	// the Suggestions panel ("mediamind=suggestions"). Windows starts the app with the notification's
	// arguments as its launch arguments; a running MediaMind, in the tray or not, receives them as a
	// redirected activation (App.OnActivatedAsync).
	internal static class MediaMindActivation
	{
		private const string Key = "mediamind";

		public static string? ArgumentOf(object? activationData)
		{
			string? argument = null;
			if (activationData is ILaunchActivatedEventArgs launchArgs)
				argument = launchArgs.Arguments;
			else if (activationData is AppNotificationActivatedEventArgs notificationArgs)
				argument = notificationArgs.Argument;

			return argument is not null && argument.Contains(Key + "=", StringComparison.Ordinal) ? argument : null;
		}

		public static async Task HandleAsync(string argument)
		{
			var values = Parse(argument);
			values.TryGetValue(Key, out var kind);
			if (kind == "copy" && values.TryGetValue("id", out var idText) && long.TryParse(idText, out var id))
				await MediaMindWindows.ShowCopyAsync(id);
			else
				await MediaMindWindows.ShowMainWindowAsync(true);
		}

		// "a=1;b=2" (how the notification builder joins arguments) or "a=1&b=2".
		private static Dictionary<string, string> Parse(string argument)
		{
			var values = new Dictionary<string, string>(StringComparer.Ordinal);
			foreach (var pair in argument.Split(';', '&'))
			{
				var at = pair.IndexOf('=');
				if (at > 0)
					values[pair.Substring(0, at).Trim()] = Uri.UnescapeDataString(pair.Substring(at + 1).Trim());
			}
			return values;
		}
	}
}
