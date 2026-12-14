// Copyright (c) Files Community
// Licensed under the MIT License.

using System.Collections.Concurrent;

namespace Files.App.Utils.MediaMind
{
	// What a Who's who tab opened from Suggestions shows first: a person on the tab that has their
	// waiting files (Ready, Check, Other faces, To confirm), or "Needs your check", or Group
	// pictures. Suggestions leaves it here just before it opens the tab; the page takes it once,
	// when it first loads (TeachPageViewModel.ApplyFocus). The address itself stays as it was, so a
	// tab opened by hand is never changed by it, and an unused one expires.
	internal static class WhosWhoFocus
	{
		public sealed record Focus(string FilterKey, string Name, int Section);

		private static readonly TimeSpan Expiry = TimeSpan.FromSeconds(30);

		private static readonly ConcurrentDictionary<string, (Focus Focus, DateTimeOffset At)> waiting = new();

		public static void Set(string address, Focus focus)
			=> waiting[address] = (focus, DateTimeOffset.UtcNow);

		public static Focus? Take(string address)
			=> waiting.TryRemove(address, out var entry) && DateTimeOffset.UtcNow - entry.At < Expiry ? entry.Focus : null;
	}
}
