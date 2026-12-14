// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.UI.Xaml;

namespace Files.App.Views.MediaMind
{
	// Copies and duplicates go to the Studio as they are: both pictures of each pair picked (else
	// of the row), side by side in a collage to compare or to save. Videos stay out (the Studio
	// makes pictures). It opens in a tab of its own in the main window, so this page stays as it is.
	public sealed partial class SuggestionsView
	{
		// The Studio takes at most this many pictures at once.
		private const int StudioMax = 60;

		private static List<string> StudioPaths(IEnumerable<SuggestionEntry> entries)
			=> entries
				.SelectMany(e => e.IsPair ? new[] { e.Path, e.OtherPath } : new[] { e.Path })
				.Where(p => p.Length > 0 && !Files.Shared.Helpers.FileExtensionHelpers.IsVideoFile(SystemIO.Path.GetExtension(p)))
				.Distinct(StringComparer.OrdinalIgnoreCase)
				.Take(StudioMax)
				.ToList();

		private void LabelStudio()
		{
			var count = StudioPaths(Picked()).Count;
			var label = F(Strings.MediaMindSugg_OpenInStudioN, count);
			CopyStudioButton.Content = DupStudioButton.Content = label;
			CopyStudioButton.IsEnabled = DupStudioButton.IsEnabled = count > 0;
		}

		private static void OpenStudio(IEnumerable<SuggestionEntry> entries)
		{
			var paths = StudioPaths(entries);
			if (paths.Count > 0)
				_ = SuggestionsNavigation.OpenAsync(MediaMindPages.StudioFilesAddress(paths));
		}

		private void Studio_Click(object sender, RoutedEventArgs e)
			=> OpenStudio(Picked());

		private void ViewerStudio_Click(object sender, RoutedEventArgs e)
			=> OpenStudio(One());

		// The picked pictures (else the row) one at a time, full screen, with every answer beside them.
		private void FullScreen_Click(object sender, RoutedEventArgs e)
		{
			if (Picked().FirstOrDefault() is not { } entry)
				return;
			OpenViewer(entry);
			if (IsViewerOpen)
				SetFullScreen(true);
		}
	}
}
