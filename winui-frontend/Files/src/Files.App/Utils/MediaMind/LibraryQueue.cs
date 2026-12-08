// Copyright (c) Files Community
// Licensed under the MIT License.

using System.Collections.Concurrent;

namespace Files.App.Utils.MediaMind
{
	// Work that changes a folder's files or sorts its faces runs one at a time per folder, in the
	// order asked; the engine refuses a second one. The page does not wait for it, and it carries
	// on after the page is left.
	internal static class LibraryQueue
	{
		private static readonly ConcurrentDictionary<string, SemaphoreSlim> gates = new();
		private static readonly ConcurrentDictionary<string, bool> pending = new();

		public static bool IsPending(string libraryId, string key)
			=> pending.ContainsKey(libraryId + "|" + key);

		public static bool IsBusy(string libraryId)
			=> gates.TryGetValue(libraryId, out var gate) && gate.CurrentCount == 0;

		// False when the same work is already waiting or running.
		public static bool TryClaim(string libraryId, string key)
			=> pending.TryAdd(libraryId + "|" + key, true);

		// For work that failed before it got to RunAsync.
		public static void Release(string libraryId, string key)
			=> pending.TryRemove(libraryId + "|" + key, out _);

		public static async Task RunAsync(string libraryId, string key, Func<Task> work)
		{
			var gate = gates.GetOrAdd(libraryId, _ => new SemaphoreSlim(1, 1));
			await gate.WaitAsync();
			try
			{
				await work();
			}
			finally
			{
				gate.Release();
				pending.TryRemove(libraryId + "|" + key, out _);
			}
		}
	}
}
