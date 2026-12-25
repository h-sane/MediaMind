// Copyright (c) Files Community
// Licensed under the MIT License.

namespace Files.App.Utils.MediaMind
{
	// A few at a time, and who asked last goes next: that is what is on screen now, not the page left behind.
	internal sealed class NewestFirstGate(int width)
	{
		private readonly Stack<TaskCompletionSource> waiting = new();
		private int free = width;

		public Task EnterAsync()
		{
			lock (waiting)
			{
				if (free > 0)
				{
					free--;
					return Task.CompletedTask;
				}

				var turn = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
				waiting.Push(turn);
				return turn.Task;
			}
		}

		public void Leave()
		{
			TaskCompletionSource? next;
			lock (waiting)
			{
				if (!waiting.TryPop(out next))
				{
					free++;
					return;
				}
			}

			next.SetResult();
		}
	}
}
