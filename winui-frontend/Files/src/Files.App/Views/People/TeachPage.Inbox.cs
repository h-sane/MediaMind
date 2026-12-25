// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.Views.People
{
	// Inboxes: the folder's role, moving this folder's pictures into people's folders, and Undo.
	public sealed partial class TeachPage
	{
		// The buttons change with the folder's kind and counts: place them again (ApplyColumns).
		private void HeaderActions_SizeChanged(object sender, SizeChangedEventArgs e)
		{
			if (e.PreviousSize.Width != e.NewSize.Width)
				ApplyColumns(ContainerGrid.ActualWidth);
		}

		private async void RoleInbox_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.SetRoleAsync("inbox");

		private async void RolePeople_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.SetRoleAsync("people");

		private void AutoFile_Click(object sender, RoutedEventArgs e)
		{
			if (sender is ToggleMenuFlyoutItem item)
				ViewModel.AutoFile = item.IsChecked;
		}

		private async void MoveAll_Click(object sender, RoutedEventArgs e)
			=> await MoveInboxAsync(null);

		private async void MoveGuests_Click(object sender, RoutedEventArgs e)
			=> await MoveInboxAsync(null, guests: true);

		private async void ConfirmMoves_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.ConfirmMovesAsync();

		private async void AskGroupsAgain_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.AskGroupsAgainAsync();

		private void OpenGroups_Click(object sender, RoutedEventArgs e)
			=> ViewModel.OpenGroupPictures();

		private async void StatusUndo_Click(object sender, RoutedEventArgs e)
		{
			ViewModel.StatusOpen = false;
			await ViewModel.UndoMoveAsync();
		}

		// What moves where, from the counts on screen, then the move joins the queue at once.
		// Guests: only the confirmed files of people whose own folder is outside this one.
		private async Task MoveInboxAsync(string? person, bool guests = false)
		{
			if (ViewModel.Ready is not { } ready)
				return;
			string F(string key, params object[] args) => Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);
			static string Leaf(string folder) => SystemIO.Path.GetFileName(folder.TrimEnd('\\'));

			// Move everyone keeps to folders inside this one; guests' files go with their own button.
			var people = ready.People.Where(p => p.Folder is not null && p.Ready > 0
				&& (person is not null ? string.Equals(p.Name, person, StringComparison.CurrentCultureIgnoreCase)
					: guests ? p.Leaving : ViewModel.IsInbox || !p.Leaving)).ToList();
			var count = person is not null ? people.Sum(p => p.Ready) : guests ? ready.GuestsReadyTotal : ready.ReadyTotal;
			if (count == 0)
				return;
			var lines = people.Select(p => F("MediaMind_InboxPlanLine", p.Ready, Leaf(p.Folder!))).ToList();
			var groups = person is null && !guests ? ready.GroupsReady?.Count ?? 0 : 0;
			if (groups > 0)
				lines.Add(F("MediaMind_InboxPlanGroupsReady", groups));
			if (!guests && ready.GroupsWaiting > 0)
				lines.Add(F("MediaMind_InboxPlanGroups", ready.GroupsWaiting));
			if (person is null && !guests && ViewModel.NoFolderFiles > 0)
				lines.Add(F("MediaMind_InboxPlanNoFolder", ViewModel.NoFolderFiles));
			// Files of a guest nobody has looked at yet stay; say so, so the count is no surprise.
			var waiting = person is not null
				? ready.People.Where(p => string.Equals(p.Name, person, StringComparison.CurrentCultureIgnoreCase)).Sum(p => p.Confirm?.Count ?? 0)
				: ViewModel.IsInbox ? 0 : ready.ConfirmTotal;
			if (waiting > 0)
				lines.Add(F("MediaMind_InboxPlanConfirm", waiting));
			if (person is null && !guests && !ViewModel.IsInbox && ready.GuestsReadyTotal > 0)
				lines.Add(F("MediaMind_InboxPlanGuestsApart", ready.GuestsReadyTotal));
			lines.Add("MediaMind_InboxMoveSafety".GetLocalizedResource());

			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = person is not null ? F("MediaMind_InboxMoveTitle", person)
					: (guests ? "MediaMind_InboxMoveGuestsTitle" : "MediaMind_InboxMoveAllTitle").GetLocalizedResource(),
				Content = new ScrollViewer
				{
					MaxHeight = 360,
					Content = new TextBlock { Text = string.Join("\n\n", lines), TextWrapping = TextWrapping.Wrap, MaxWidth = 480 },
				},
				PrimaryButtonText = F("MediaMind_InboxMoveConfirm", count),
				CloseButtonText = "Cancel".GetLocalizedResource(),
				DefaultButton = ContentDialogButton.Primary,
			};
			if (await dialog.ShowOrSkipAsync() != ContentDialogResult.Primary)
				return;
			var where = groups > 0 ? "MediaMind_InboxTheirFolders".GetLocalizedResource() : people.Count == 1 ? Leaf(people[0].Folder!) : F("MediaMind_InboxFolders", people.Count);
			await ViewModel.MoveInboxAsync(person, count, where, guests);
		}

		private void OpenDuplicates_Click(object sender, RoutedEventArgs e)
			=> AppInstance.NavigateToPath($"duplicates:{ViewModel.LibraryId}::", typeof(DuplicatesPage));
	}
}
