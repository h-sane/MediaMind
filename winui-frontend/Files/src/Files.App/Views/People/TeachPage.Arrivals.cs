// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media;

namespace Files.App.Views.People
{
	// Pictures a watched folder took in, and what a face scan found, show here by themselves, as soon as the page is on screen
	// and the user is not in the middle of something on it.
	public sealed partial class TeachPage
	{
		private static readonly TimeSpan ArrivalsCheck = TimeSpan.FromSeconds(2);

		private DispatcherQueueTimer? arrivalsTimer;
		private bool arrivalsWaiting;

		private void ListenForArrivals()
		{
			Ioc.Default.GetRequiredService<IMediaMindEngineService>().JobUpdated += Engine_JobUpdated;
			Utils.MediaMind.FolderChoicesDialog.FoldersChanged += FolderChoices_FoldersChanged;
			Loaded += Arrivals_PageLoaded;
		}

		private void StopListeningForArrivals()
		{
			Ioc.Default.GetRequiredService<IMediaMindEngineService>().JobUpdated -= Engine_JobUpdated;
			Utils.MediaMind.FolderChoicesDialog.FoldersChanged -= FolderChoices_FoldersChanged;
			Loaded -= Arrivals_PageLoaded;
			arrivalsTimer?.Stop();
			arrivalsWaiting = false;
		}

		// Raised off the UI thread, for every job of every folder.
		private void Engine_JobUpdated(object? sender, JobSnapshot job)
		{
			if (job.Type is not ("arrivals" or "faces" or "folder-choices") || job.State is not ("succeeded" or "failed" or "cancelled")
				|| (job.LibraryId != ViewModel.LibraryId && job.Type != "folder-choices"))
				return;
			DispatcherQueue.TryEnqueue(() =>
			{
				arrivalsWaiting = true;
				WaitToShowArrivals();
			});
		}

		// Ignored, or no longer looked at for faces, from another tab: its faces leave this page. This page's own Choose folders loads by itself.
		private void FolderChoices_FoldersChanged(object? sender, EventArgs e)
		{
			if (ViewModel.IsChoosingFolders)
				return;
			arrivalsWaiting = true;
			WaitToShowArrivals();
		}

		private void Arrivals_PageLoaded(object sender, RoutedEventArgs e)
			=> WaitToShowArrivals();

		private void WaitToShowArrivals()
		{
			if (!arrivalsWaiting || !IsLoaded)
				return;
			if (arrivalsTimer is null)
			{
				arrivalsTimer = DispatcherQueue.CreateTimer();
				arrivalsTimer.Interval = ArrivalsCheck;
				arrivalsTimer.Tick += ArrivalsTimer_Tick;
			}
			arrivalsTimer.Start();
		}

		private async void ArrivalsTimer_Tick(DispatcherQueueTimer sender, object args)
		{
			// A page in a tab behind another is unloaded; coming back to it starts the timer again.
			if (!IsLoaded || !arrivalsWaiting)
			{
				sender.Stop();
				return;
			}
			// A tooltip is a popup too, and one can stay open for as long as its button has the focus.
			if (ViewModel.IsLoading || ViewModel.IsChoosing || VisualTreeHelper.GetOpenPopupsForXamlRoot(XamlRoot).Any(p => p.Child is not Microsoft.UI.Xaml.Controls.ToolTip))
				return;
			sender.Stop();
			arrivalsWaiting = false;
			App.Logger.LogInformation("MediaMind: Who's who reads again, new files arrived, a scan ended or folders were ignored");
			await ViewModel.RefreshAsync();
		}
	}
}
