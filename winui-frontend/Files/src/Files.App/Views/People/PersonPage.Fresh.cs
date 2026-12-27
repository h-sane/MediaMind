// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;

namespace Files.App.Views.People
{
	// The page follows whatever changes what it shows: an answer, a name, a face taken away, a deleted
	// or moved file, a scan, from here or from any other page. In a tab behind another it waits, and
	// reads again as it comes back.
	public sealed partial class PersonPage
	{
		// Several changes in a row are read once.
		private static readonly TimeSpan ChangeSettles = TimeSpan.FromMilliseconds(300);

		private DispatcherQueueTimer? changedTimer;
		private bool isOld;
		private int loadsThen;

		private void ListenForChanges()
		{
			MediaMindApiClient.Wrote += Changed;
			Ioc.Default.GetRequiredService<IMediaMindEngineService>().JobUpdated += Job_Updated;
			Loaded += Changes_PageLoaded;
		}

		private void StopListeningForChanges()
		{
			MediaMindApiClient.Wrote -= Changed;
			Ioc.Default.GetRequiredService<IMediaMindEngineService>().JobUpdated -= Job_Updated;
			Loaded -= Changes_PageLoaded;
			changedTimer?.Stop();
			isOld = false;
		}

		private void Job_Updated(object? sender, JobSnapshot job)
		{
			if (job.State is "succeeded" or "failed" or "cancelled" && job.Type != "people-export")
				Changed();
		}

		// Raised off the UI thread.
		private void Changed()
			=> DispatcherQueue.TryEnqueue(() =>
			{
				isOld = true;
				loadsThen = ViewModel.Loads;
				ReadSoon();
			});

		private void Changes_PageLoaded(object sender, RoutedEventArgs e)
			=> ReadSoon();

		private void ReadSoon()
		{
			if (!isOld || !IsLoaded)
				return;
			if (changedTimer is null)
			{
				changedTimer = DispatcherQueue.CreateTimer();
				changedTimer.Interval = ChangeSettles;
				changedTimer.IsRepeating = false;
				changedTimer.Tick += ChangedTimer_Tick;
			}
			changedTimer.Start();
		}

		private void ChangedTimer_Tick(DispatcherQueueTimer sender, object args)
		{
			if (!isOld || !IsLoaded)
				return;
			isOld = false;
			// What this page does itself reads again by itself.
			if (ViewModel.Loads == loadsThen)
				_ = ViewModel.LoadAsync();
		}
	}
}
