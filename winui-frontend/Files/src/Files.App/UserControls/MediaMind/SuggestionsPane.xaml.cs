// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;
using Files.App.Views.People;
using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using WinRT;

namespace Files.App.UserControls.MediaMind
{
	// The Suggestions panel: docked in the main window, and shown on its own in the tray's compact
	// window, so nothing here may assume the main window is the one it lives in.
	public sealed partial class SuggestionsPane : UserControl
	{
		private const string RemoveCopyAskKey = "MediaMind.InboxRemoveCopy.DontAsk";

		public SuggestionsViewModel ViewModel;

		public SuggestionsPane()
		{
			InitializeComponent();

			ViewModel = Ioc.Default.GetRequiredService<SuggestionsViewModel>();
			SuggestionsViewModel.UseDispatcher(DispatcherQueue);
			Loaded += SuggestionsPane_Loaded;
		}

		private void SuggestionsPane_Loaded(object sender, RoutedEventArgs e)
			=> _ = ViewModel.RefreshAsync();

		private static SuggestionItem? ItemOf(object sender)
			=> (sender as FrameworkElement)?.DataContext as SuggestionItem;

		// Opens a folder or a MediaMind page in the main window. From the tray's compact window the
		// main window may be hidden; showing it again rebuilds its tabs, so it opens in a new tab then.
		private static async Task OpenInMainWindowAsync(SuggestionItem item, string address, Type? pageType)
		{
			var window = MainWindow.Instance;
			if (Program.Pool is not null || !window.AppWindow.IsVisible)
			{
				await window.ShowFolderAsync(address, null);
				return;
			}

			await Utils.MediaMind.MediaMindWindows.ShowMainWindowAsync(false);
			var shell = Ioc.Default.GetRequiredService<IContentPageContext>().ShellPage;
			if (shell is null)
			{
				item.ShowError("MediaMindInbox_OpenFailed".GetLocalizedResource());
				return;
			}
			shell.NavigateToPath(address, pageType);
		}

		private void Retry_Click(object sender, RoutedEventArgs e)
			=> _ = ViewModel.RefreshAsync();

		private void WatchFolder_Click(object sender, RoutedEventArgs e)
			=> _ = ViewModel.WatchFolderAsync();

		// Filed for you

		private void UndoFiled_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is SuggestionItem item)
				_ = ViewModel.UndoFiledAsync(item);
		}

		private void DismissFiled_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is SuggestionItem item)
				_ = ViewModel.DismissFiledAsync(item);
		}

		private async void OpenFolder_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is not SuggestionItem item)
				return;

			await OpenInMainWindowAsync(item, item.DestFolder, null);
		}

		// Is this the same person?

		// Opens the full bulk-review gallery in the main content frame — a
		// "same person?" call needs to see every uncertain photo, not decide
		// blind from one thumbnail on a small card.
		[DynamicWindowsRuntimeCast(typeof(Button))]
		private async void ReviewPendingButton_Click(object sender, RoutedEventArgs e)
		{
			if (sender is not Button button || button.DataContext is not SuggestionItem item)
				return;

			await OpenInMainWindowAsync(item, $"pending:{item.LibraryId}:{item.PersonId}", typeof(PendingReviewPage));
		}

		// Who is this?

		private void Name_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is SuggestionItem item)
				_ = ViewModel.NameUnknownGroupAsync(item);
		}

		private void NameBox_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (e.Key == Windows.System.VirtualKey.Enter && ItemOf(sender) is SuggestionItem item && item.CanName)
			{
				e.Handled = true;
				_ = ViewModel.NameUnknownGroupAsync(item);
			}
		}

		private void NotKnown_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is SuggestionItem item)
				_ = ViewModel.DismissUnknownGroupAsync(item);
		}

		// Copies

		// Asks first, naming the picture and where it goes (Recycle Bin, or gone for good on a network drive).
		private async void RemoveCopy_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is not SuggestionItem item)
				return;

			var toRecycleBin = !item.Path.StartsWith(@"\\", StringComparison.Ordinal);
			if (!await Utils.MediaMind.DeleteConfirmation.ConfirmAsync(XamlRoot, [item.Path], toRecycleBin, RemoveCopyAskKey))
				return;

			await ViewModel.RemoveCopyAsync(item);
		}

		private void KeepCopy_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is SuggestionItem item)
				_ = ViewModel.KeepCopyAsync(item);
		}

		// Group pictures

		// The group-picture answers are on that folder's Who's who page.
		private async void OpenGroups_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is not SuggestionItem item)
				return;

			await OpenInMainWindowAsync(item, $"teach:{item.LibraryId}:", typeof(TeachPage));
		}

		// Home folder

		private void ChooseHome_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is SuggestionItem item && Utils.MediaMind.FolderPicker.Pick(out var folder))
				_ = ViewModel.SetHomeFolderAsync(item, folder);
		}

		private void NotNowHome_Click(object sender, RoutedEventArgs e)
		{
			if (ItemOf(sender) is SuggestionItem item)
				_ = ViewModel.DismissNeedsHomeAsync(item);
		}

		// Duplicate flags and consistency cards

		[DynamicWindowsRuntimeCast(typeof(Button))]
		private void NotADuplicateButton_Click(object sender, RoutedEventArgs e)
		{
			if (sender is Button button && button.DataContext is SuggestionItem item)
				_ = ViewModel.DismissDuplicateAsync(item);
		}

		[DynamicWindowsRuntimeCast(typeof(Button))]
		private void MoveOutlierButton_Click(object sender, RoutedEventArgs e)
		{
			if (sender is Button button && button.DataContext is SuggestionItem item)
				_ = ViewModel.MoveOutlierAsync(item);
		}

		[DynamicWindowsRuntimeCast(typeof(Button))]
		private void KeepOutlierButton_Click(object sender, RoutedEventArgs e)
		{
			if (sender is Button button && button.DataContext is SuggestionItem item)
				ViewModel.KeepOutlier(item);
		}
	}
}
