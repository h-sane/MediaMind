// Copyright (c) Files Community
// Licensed under the MIT License.

namespace Files.App.Utils.MediaMind
{
	// Opens the Suggestions page, or a folder or page an answer leads to, in the main window: from
	// the toolbar, the scan strip, a notification, or the tray's Suggestions window. Always in a tab
	// of its own, so the Suggestions page stays open behind it. The main window may be hidden in the
	// tray; showing it again rebuilds its tabs.
	internal static class SuggestionsNavigation
	{
		public const string Address = "suggestions:";

		// A new tab every time, except when the tab on screen is Suggestions already. An older one
		// somewhere along the strip is not jumped to: that looked as if nothing opened.
		public static Task OpenPageAsync()
			=> OpenAsync(Address, stayIfShown: true);

		public static async Task OpenAsync(string address, bool stayIfShown = false)
		{
			var window = MainWindow.Instance;
			if (Program.Pool is not null || !window.AppWindow.IsVisible)
			{
				await window.ShowFolderAsync(address, null);
				return;
			}

			await MediaMindWindows.ShowMainWindowAsync();
			var shown = MainPageViewModel.AppInstances.ElementAtOrDefault(App.AppModel.TabStripSelectedIndex);
			if (stayIfShown && MediaMindPages.CurrentAddress((shown?.TabItemContent as Views.ShellPanesPage)?.ActivePane)?.StartsWith(address, StringComparison.Ordinal) == true)
				return;
			await NavigationHelpers.AddNewTabByPathAsync(typeof(Views.ShellPanesPage), address, true);
		}
	}
}
