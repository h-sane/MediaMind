// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml.Controls;
using System.Collections.ObjectModel;

namespace Files.App.Utils.MediaMind
{
	// Selecting or scrolling a list while it is still handling its own change (a set taken out
	// after an answer moves the selection, which moves the page on) throws inside WinUI and
	// closed the app (2026-11-30, Duplicates Keep). Selection and scrolling that follow the view
	// model therefore run once the list has settled.
	internal static class ListSync
	{
		// Makes `list` read like `fresh` with the fewest changes, so a bound list keeps its scroll
		// position. An item with a known key stays unless `same` says it changed.
		public static void SyncTo<T>(this ObservableCollection<T> list, IReadOnlyList<T> fresh, Func<T, object> key, Func<T, T, bool>? same = null)
		{
			var keys = fresh.Select(key).ToHashSet();
			for (var i = list.Count - 1; i >= 0; i--)
				if (!keys.Contains(key(list[i])))
					list.RemoveAt(i);
			for (var i = 0; i < fresh.Count; i++)
			{
				var wanted = key(fresh[i]);
				var at = i;
				while (at < list.Count && !Equals(key(list[at]), wanted))
					at++;
				if (at >= list.Count)
				{
					list.Insert(i, fresh[i]);
					continue;
				}
				if (at != i)
					list.Move(at, i);
				if (!ReferenceEquals(list[i], fresh[i]) && same?.Invoke(list[i], fresh[i]) != true)
					list[i] = fresh[i];
			}
			while (list.Count > fresh.Count)
				list.RemoveAt(list.Count - 1);
		}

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
