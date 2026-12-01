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

		public static Task OpenPageAsync()
			=> OpenAsync(Address, reuseTab: true);

		// reuseTab: select a tab that already shows this address instead of opening another.
		public static async Task OpenAsync(string address, bool reuseTab = false)
		{
			var window = MainWindow.Instance;
			if (Program.Pool is not null || !window.AppWindow.IsVisible)
			{
				await window.ShowFolderAsync(address, null);
				return;
			}

			await MediaMindWindows.ShowMainWindowAsync();
			if (reuseTab)
			{
				for (var i = 0; i < MainPageViewModel.AppInstances.Count; i++)
				{
					var pane = (MainPageViewModel.AppInstances[i].TabItemContent as Views.ShellPanesPage)?.ActivePane;
					if (MediaMindPages.CurrentAddress(pane)?.StartsWith(address, StringComparison.Ordinal) == true)
					{
						App.AppModel.TabStripSelectedIndex = i;
						return;
					}
				}
			}
			await NavigationHelpers.AddNewTabByPathAsync(typeof(Views.ShellPanesPage), address, true);
		}
	}
}
