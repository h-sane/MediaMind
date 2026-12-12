// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using System.Collections.Concurrent;

namespace Files.App.Utils.MediaMind
{
	// Exact copies a Move left behind, per page folder, until the user decides. Kept for the
	// session only: moving again finds them again.
	internal static class FoundCopies
	{
		private static readonly ConcurrentDictionary<string, List<CopyPair>> pairs = new();

		public static event EventHandler? Changed;

		public static IReadOnlyList<CopyPair> Of(string libraryId)
		{
			if (!pairs.TryGetValue(libraryId, out var list))
				return [];
			lock (list)
				return list.ToList();
		}

		public static void Add(string libraryId, IEnumerable<CopyPair> found)
		{
			var list = pairs.GetOrAdd(libraryId, _ => []);
			lock (list)
				foreach (var pair in found)
				{
					list.RemoveAll(p => p.LibraryId == pair.LibraryId && p.Path == pair.Path);
					list.Add(pair);
				}
			Changed?.Invoke(null, EventArgs.Empty);
		}

		public static void Remove(string libraryId, CopyPair pair)
		{
			if (pairs.TryGetValue(libraryId, out var list))
				lock (list)
					list.Remove(pair);
			Changed?.Invoke(null, EventArgs.Empty);
		}
	}
}
