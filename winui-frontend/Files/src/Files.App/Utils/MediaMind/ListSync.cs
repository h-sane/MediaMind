// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.Utils.MediaMind
{
	// Selecting or scrolling a list while it is still handling its own change (a set taken out
	// after an answer moves the selection, which moves the page on) throws inside WinUI and
	// closed the app (2026-11-30, Duplicates Keep). Selection and scrolling that follow the view
	// model therefore run once the list has settled.
	internal static class ListSync
	{
		public static void AfterSettled(ListViewBase list, Action action)
			=> list.DispatcherQueue.TryEnqueue(Microsoft.UI.Dispatching.DispatcherQueuePriority.Low, () =>
			{
				try
				{
					action();
				}
				catch (Exception ex)
				{
					Ioc.Default.GetRequiredService<ILogger<App>>().LogWarning(ex, "Could not move a list to the item on screen");
				}
			});
	}
}
