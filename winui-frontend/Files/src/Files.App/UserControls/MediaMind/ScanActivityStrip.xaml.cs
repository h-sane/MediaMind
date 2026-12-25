// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.UserControls.MediaMind
{
	// MediaMind: the live "what is the engine doing" strip (see ScanActivityViewModel).
	public sealed partial class ScanActivityStrip : UserControl
	{
		public ScanActivityViewModel ViewModel { get; } = Ioc.Default.GetRequiredService<ScanActivityViewModel>();

		public ScanActivityStrip()
		{
			InitializeComponent();
		}

		// Their folder, where each of them carries the downloading mark.
		private void ShowDownloads_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is DownloadsLineViewModel { FolderPath.Length: > 0 } line)
				_ = NavigationHelpers.OpenPathInNewTab(line.FolderPath, true);
		}

		private void ReviewDuplicates_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is not ScanJobRowViewModel row)
				return;
			Ioc.Default.GetRequiredService<IContentPageContext>().ShellPage?
				.NavigateToPath($"duplicates:{row.LibraryId}::", typeof(Views.People.DuplicatesPage));
			ViewModel.Dismiss(row);
		}

		private async void Cancel_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is not ScanJobRowViewModel row)
				return;
			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = (row.IsMove ? "MediaMind_JobCancelMoveTitle" : "MediaMind_JobCancelScanTitle").GetLocalizedResource(),
				Content = new TextBlock
				{
					Text = (row.IsMove ? "MediaMind_JobCancelMoveText" : "MediaMind_JobCancelScanText").GetLocalizedResource(),
					TextWrapping = TextWrapping.Wrap,
					MaxWidth = 440,
				},
				PrimaryButtonText = "MediaMind_JobCancelConfirm".GetLocalizedResource(),
				CloseButtonText = "MediaMind_JobCancelKeepGoing".GetLocalizedResource(),
				DefaultButton = ContentDialogButton.Close,
			};
			if (await dialog.ShowOrSkipAsync() != ContentDialogResult.Primary)
				return;
			row.MarkCancelling();
			try
			{
				var engine = Ioc.Default.GetRequiredService<Files.App.Data.Contracts.IMediaMindEngineService>();
				if (engine.Api is not null)
					await engine.Api.Jobs.CancelAsync(row.JobId);
			}
			// Already finished: the row shows how it ended.
			catch (Exception)
			{
			}
		}

		// A stopped move puts back what it moved, so that one asks first.
		private async void PageCancel_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is not ViewModels.People.TeachPageViewModel page)
				return;
			if (page.ActivityJobIsMove)
			{
				var dialog = new ContentDialog
				{
					XamlRoot = XamlRoot,
					Title = "MediaMind_JobCancelMoveTitle".GetLocalizedResource(),
					Content = new TextBlock { Text = "MediaMind_JobCancelMoveText".GetLocalizedResource(), TextWrapping = TextWrapping.Wrap, MaxWidth = 440 },
					PrimaryButtonText = "MediaMind_JobCancelConfirm".GetLocalizedResource(),
					CloseButtonText = "MediaMind_JobCancelKeepGoing".GetLocalizedResource(),
					DefaultButton = ContentDialogButton.Close,
				};
				if (await dialog.ShowOrSkipAsync() != ContentDialogResult.Primary)
					return;
			}
			await page.CancelActivityAsync();
		}

		private void Dismiss_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is ScanJobRowViewModel row)
				ViewModel.Dismiss(row);
		}

		// Opens the Suggestions page and clears the line: what it named is waiting there.
		private void OpenSuggestions_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is not ArrivalsLineViewModel line)
				return;
			_ = Utils.MediaMind.SuggestionsNavigation.OpenPageAsync();
			ViewModel.Dismiss(line);
		}

		private void DismissArrivals_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is ArrivalsLineViewModel line)
				ViewModel.Dismiss(line);
		}

		private void Watch_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is WatchPromptViewModel prompt)
				_ = ViewModel.AnswerAsync(prompt, true);
		}

		private void AddFaces_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is WatchPromptViewModel prompt)
				_ = ViewModel.AddFacesAsync(prompt);
		}

		private void NotNow_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is WatchPromptViewModel prompt)
				_ = ViewModel.AnswerAsync(prompt, false);
		}

		private void DismissPrompt_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is WatchPromptViewModel prompt)
				ViewModel.Dismiss(prompt);
		}
	}
}
