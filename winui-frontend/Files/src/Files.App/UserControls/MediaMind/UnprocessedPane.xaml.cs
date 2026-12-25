// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;

namespace Files.App.UserControls.MediaMind
{
	// MediaMind: the "Not scanned" pane under a folder view (see UnprocessedPaneViewModel).
	public sealed partial class UnprocessedPane : UserControl
	{
		public UnprocessedPaneViewModel ViewModel { get; } = new();

		public UnprocessedPane()
		{
			InitializeComponent();
		}

		// Called by the shell whenever its working directory changes.
		public void ShowFor(string? directory)
			=> _ = ViewModel.ShowForAsync(directory);

		private void Header_Click(object sender, RoutedEventArgs e)
			=> ViewModel.IsExpanded = !ViewModel.IsExpanded;

		private static UnprocessedItemViewModel? ItemOf(object sender)
			=> (sender as FrameworkElement)?.Tag as UnprocessedItemViewModel;

		private void Open_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is { } item)
				Open(item);
		}

		private void Item_DoubleTapped(object sender, DoubleTappedRoutedEventArgs e)
		{
			if (ItemOf(sender) is { } item && e.OriginalSource is not Button)
				Open(item);
		}

		// In MediaMind's own viewer, so the user sees who is in it before tagging it.
		private static void Open(UnprocessedItemViewModel item)
			=> Utils.MediaMind.MediaMindWindows.ShowMedia(item.AbsPath, item.IsVideo);

		private async void Tag_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is { } item)
				await TagAsync([item]);
		}

		private async void TagSelected_Click(object sender, RoutedEventArgs e)
			=> await TagAsync(FileList.SelectedItems.OfType<UnprocessedItemViewModel>().ToList());

		private void SelectAll_Click(object sender, RoutedEventArgs e)
			=> FileList.SelectAll();

		private void FileList_SelectionChanged(object sender, SelectionChangedEventArgs e)
			=> ViewModel.SelectedCount = FileList.SelectedItems.Count;

		private async Task TagAsync(IReadOnlyList<UnprocessedItemViewModel> items)
		{
			if (items.Count == 0)
				return;

			var chooser = new PersonChooser();
			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = items.Count == 1
					? "MediaMind_UnprocessedTagTitle".GetLocalizedResource()
					: Utils.MediaMind.Counts.Format("MediaMind_UnprocessedTagManyTitle".GetLocalizedResource(), items.Count),
				Content = chooser,
				PrimaryButtonText = "Confirm".GetLocalizedResource(),
				CloseButtonText = "Cancel".GetLocalizedResource(),
				DefaultButton = ContentDialogButton.Primary,
				IsPrimaryButtonEnabled = false,
			};
			chooser.SelectionChanged += () => dialog.IsPrimaryButtonEnabled = chooser.Selected is not null;
			chooser.SetPeople(await ViewModel.LoadPersonChoicesAsync());

			if (await dialog.ShowOrSkipAsync() == ContentDialogResult.Primary && chooser.Selected is { } chosen)
				await ViewModel.TagAsync(items, chosen.Person.Id);
		}

		private async void Untag_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is { } item)
				await ViewModel.UntagAsync(item);
		}
	}
}
