// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.System;

namespace Files.App.Views.People
{
	// Ignored files: open one, bring one back, or move the whole list into a folder.
	public sealed partial class TeachPage
	{
		private async void ReviewIgnoreFile_Click(object sender, RoutedEventArgs e)
		{
			await ViewModel.IgnoreReviewFilesAsync();
			FocusQueue();
		}

		private void IgnoredList_ContainerContentChanging(ListViewBase sender, ContainerContentChangingEventArgs args)
		{
			if (!args.InRecycleQueue && args.Item is TeachIgnoredItem item)
				item.EnsureThumbnail();
		}

		private async void IgnoredList_ItemClick(object sender, ItemClickEventArgs e)
		{
			if (e.ClickedItem is not TeachIgnoredItem item)
				return;
			try
			{
				await Launcher.LaunchFileAsync(await Utils.MediaMind.MediaMindPaths.FileAsync(item.File.AbsPath));
			}
			// The drive may be offline; the row stays as it is.
			catch (Exception)
			{
			}
		}

		private async void IgnoredRestore_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.DataContext is TeachIgnoredItem item)
				await ViewModel.RestoreIgnoredAsync([item]);
		}

		private async void IgnoredMoveAll_Click(object sender, RoutedEventArgs e)
		{
			if (!Utils.MediaMind.FolderPicker.Pick(out var folder, ViewModel.WorkingFolder))
				return;
			await ViewModel.MoveAllIgnoredAsync(folder);
		}
	}
}
