// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Microsoft.UI.Dispatching;

namespace Files.App.Utils.MediaMind
{
	// Says in the log when the window stopped answering and for how long. Windows only shows "Not
	// Responding"; without this a freeze leaves nothing to look into afterwards.
	internal static class UiStallLog
	{
		private const int StallMs = 1000;

		private static System.Threading.Timer? timer;
		private static long askedAt;

		public static void Start(DispatcherQueue queue)
			=> timer ??= new System.Threading.Timer(_ => Ask(queue), null, 1000, 1000);

		private static void Ask(DispatcherQueue queue)
		{
			var now = Environment.TickCount64;
			if (Interlocked.CompareExchange(ref askedAt, now, 0) != 0)
				return;
			if (!queue.TryEnqueue(DispatcherQueuePriority.High, () => Answered(now)))
				Interlocked.Exchange(ref askedAt, 0);
		}

		private static void Answered(long asked)
		{
			Interlocked.Exchange(ref askedAt, 0);
			var took = Environment.TickCount64 - asked;
			if (took >= StallMs)
				App.Logger.LogWarning("The window did not answer for {Seconds:F1} s", took / 1000.0);
		}
	}
}
