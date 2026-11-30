// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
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

		private async void StatusUndo_Click(object sender, RoutedEventArgs e)
		{
			ViewModel.StatusOpen = false;
			await ViewModel.UndoMoveAsync();
		}

		// The plan, a confirmation with what moves where, then the move (or the copies to the Recycle Bin).
		private async Task MoveInboxAsync(string? person)
		{
			if (await ViewModel.GetInboxPlanAsync(person) is not { } plan)
				return;
			string F(string key, params object[] args) => Utils.MediaMind.Counts.Format(key.GetLocalizedResource(), args);

			var lines = new List<string>();
			if (plan.Moves == 0)
				lines.Add("MediaMind_InboxPlanNothing".GetLocalizedResource());
			foreach (var d in plan.Destinations)
				lines.Add(F("MediaMind_InboxPlanLine", d.Moves, SystemIO.Path.GetFileName(d.Folder.TrimEnd('\\'))));
			if (plan.AlreadyThere > 0)
				lines.Add(F("MediaMind_InboxPlanAlready", plan.AlreadyThere));
			if (plan.GroupsWaiting > 0)
				lines.Add(F("MediaMind_InboxPlanGroups", plan.GroupsWaiting));
			if (person is null && ViewModel.NoFolderFiles > 0)
				lines.Add(F("MediaMind_InboxPlanNoFolder", ViewModel.NoFolderFiles));
			if (plan.Moves > 0)
				lines.Add("MediaMind_TeachMoveSafety".GetLocalizedResource());

			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = person is null ? "MediaMind_InboxMoveAllTitle".GetLocalizedResource() : F("MediaMind_InboxMoveTitle", person),
				Content = new ScrollViewer
				{
					MaxHeight = 360,
					Content = new TextBlock { Text = string.Join("\n\n", lines), TextWrapping = TextWrapping.Wrap, MaxWidth = 480 },
				},
				PrimaryButtonText = plan.Moves > 0 ? F("MediaMind_InboxMoveConfirm", plan.Moves) : string.Empty,
				SecondaryButtonText = plan.AlreadyThere > 0 ? F("MediaMind_InboxRemoveCopies", plan.AlreadyThere) : string.Empty,
				CloseButtonText = plan.Moves > 0 || plan.AlreadyThere > 0 ? "Cancel".GetLocalizedResource() : "MediaMind_TeachMoveOk".GetLocalizedResource(),
				DefaultButton = plan.Moves > 0 ? ContentDialogButton.Primary : ContentDialogButton.Close,
			};
			switch (await dialog.ShowAsync())
			{
				case ContentDialogResult.Primary:
					await ViewModel.MoveInboxAsync(plan);
					break;
				case ContentDialogResult.Secondary:
					await ViewModel.RemoveCopiesAsync(plan);
					break;
			}
		}
	}
}
