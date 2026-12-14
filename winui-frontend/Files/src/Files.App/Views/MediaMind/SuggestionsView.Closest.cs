// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.Views.MediaMind
{
	// "Is this Kestrel?" also shows who else the face looks most like, best first, each as a
	// one-click answer ("It's Willow"), so a wrong guess is put right without typing a name. The
	// row's column is about the first picture picked (else the first in the row); the viewer's is
	// about the picture on screen. The answer goes to the same pictures as Yes and No.
	public sealed partial class SuggestionsView
	{
		private const int ClosestCount = 3;

		// Only the latest ask of each list is shown, even when pictures change quickly.
		private readonly Dictionary<StackPanel, int> closestLoads = [];
		private SuggestionEntry? closestFor;

		// The row's column: follows the first picture picked.
		private void ShowRowClosest()
		{
			var entry = shownGroup is { Kind: SuggestionKind.Question } ? Picked().FirstOrDefault() : null;
			if (entry == closestFor && entry is not null)
				return;
			closestFor = entry;
			_ = ShowClosestAsync(ClosestPanel, ClosestTitle, entry, viewer: false);
		}

		private async Task ShowClosestAsync(StackPanel panel, TextBlock title, SuggestionEntry? entry, bool viewer)
		{
			var mine = closestLoads[panel] = closestLoads.GetValueOrDefault(panel) + 1;
			panel.Children.Clear();
			title.Visibility = Visibility.Collapsed;
			if (shownGroup is not { Kind: SuggestionKind.Question } group || entry is null || entry.FaceId <= 0)
				return;
			var library = entry.FaceLibraryId.Length > 0 ? entry.FaceLibraryId : entry.LibraryId;
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (library.Length == 0 || engine.Api is null)
				return;
			List<global::Files.App.Services.MediaMind.TeachName> names;
			try
			{
				// One more than shown: the person asked about is usually among them.
				names = await engine.Api.Teach.ClosestAsync(library, entry.FaceId, ClosestCount + 1);
			}
			catch (Exception ex)
			{
				App.Logger.LogInformation(ex, "MediaMind: closest people for a suggestion could not be read");
				return;
			}
			if (mine != closestLoads[panel] || shownGroup != group)
				return;
			var others = names
				.Select(n => n.Name)
				.Where(n => !string.IsNullOrWhiteSpace(n) && !string.Equals(n, group.PersonName, StringComparison.CurrentCultureIgnoreCase))
				.Distinct(StringComparer.CurrentCultureIgnoreCase)
				.Take(ClosestCount)
				.ToList();
			foreach (var name in others)
			{
				var button = new Button
				{
					Tag = name,
					HorizontalAlignment = HorizontalAlignment.Stretch,
					HorizontalContentAlignment = HorizontalAlignment.Left,
					IsEnabled = group.CanAct && (!viewer || pickedFace is null),
				};
				if (viewer)
					button.Click += ViewerClosest_Click;
				else
					button.Click += Closest_Click;
				panel.Children.Add(button);
			}
			title.Visibility = others.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
			LabelClosest();
		}

		// Each button says how many pictures it answers for, like Yes and No.
		private void LabelClosest()
		{
			if (shownGroup is not { } group)
				return;
			var picked = EntryGrid.SelectedItems.Count;
			var n = picked > 0 ? picked : group.Entries.Count;
			foreach (var button in ClosestPanel.Children.OfType<Button>())
			{
				button.Content = F(Strings.MediaMindSugg_ClosestN, n, button.Tag as string ?? string.Empty);
				button.IsEnabled = group.CanAct;
			}
			foreach (var button in ViewerClosestPanel.Children.OfType<Button>())
				button.Content = F(Strings.MediaMindSugg_ClosestOne, button.Tag as string ?? string.Empty);
		}

		// While another face of the picture is picked, these wait like Yes and No.
		private void EnableViewerClosest(bool enabled)
		{
			foreach (var button in ViewerClosestPanel.Children.OfType<Button>())
				button.IsEnabled = enabled;
		}

		private void Closest_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is string name && shownGroup is { } group)
				_ = ViewModel.AnswerQuestionsAsync(group, Picked(), false, name);
		}

		private void ViewerClosest_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.Tag is string name && shownGroup is { } group)
				_ = ViewModel.AnswerQuestionsAsync(group, One(), false, name);
		}

		// ---- Yes for the whole row, from the viewer ----

		private void ViewerYesAll_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { Kind: SuggestionKind.Question } group && group.Entries.Count > 0)
				_ = ViewModel.AnswerQuestionsAsync(group, group.Entries.ToList(), true);
		}

		// ---- Same person? (the row and the viewer) ----

		private void SamePerson_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { Kind: SuggestionKind.SamePerson } group)
				_ = ViewModel.MergeSameAsync(group);
		}

		private void NotSamePerson_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { Kind: SuggestionKind.SamePerson } group)
				_ = ViewModel.KeepApartAsync(group);
		}

		// ---- Delete the files themselves ----

		private static bool CanDeletePictures(SuggestionKind kind)
			=> kind is SuggestionKind.Question or SuggestionKind.Unknown or SuggestionKind.SamePerson or SuggestionKind.Filed
				or SuggestionKind.WrongFolder or SuggestionKind.Consistency;

		private async void DeletePictures_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is not { } group || !CanDeletePictures(group.Kind))
				return;
			var entries = Picked();
			var paths = entries.Select(x => x.Path).Where(p => !string.IsNullOrEmpty(p)).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
			if (paths.Count == 0)
				return;
			if (await DeleteConfirmation.ConfirmRemoveManyAsync(XamlRoot, paths, RemoveAskKey) is not { } permanent)
				return;
			await ViewModel.DeletePicturesAsync(group, entries, permanent);
		}
	}
}
