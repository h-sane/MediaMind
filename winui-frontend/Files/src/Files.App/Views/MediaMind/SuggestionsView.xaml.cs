// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Files.App.ViewModels.People;
using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.Views.MediaMind
{
	// The Suggestions page. While it shows, the folders are read again every few seconds
	// (SuggestionsViewModel.Shown).
	public sealed partial class SuggestionsView : UserControl
	{
		public SuggestionsViewModel ViewModel { get; }

		public SuggestionsView()
		{
			ViewModel = Ioc.Default.GetRequiredService<SuggestionsViewModel>();
			SuggestionsViewModel.UseDispatcher(DispatcherQueue);
			InitializeComponent();
			Loaded += (_, _) => ViewModel.Shown();
			Unloaded += (_, _) => ViewModel.Hidden();
		}

		private static T? Of<T>(object sender) where T : class
			=> (sender as FrameworkElement)?.Tag as T;

		private void OpenRow_Click(object sender, RoutedEventArgs e)
		{
			if (Of<SuggestionRowViewModel>(sender) is { } row)
				_ = SuggestionsViewModel.OpenAsync(row.Target);
		}

		private void OpenTile_Click(object sender, RoutedEventArgs e)
		{
			if (Of<SuggestionTileViewModel>(sender) is { } tile)
				_ = SuggestionsViewModel.OpenAsync(tile.Target);
		}

		private void OpenFolder_Click(object sender, RoutedEventArgs e)
		{
			if (Of<SuggestionFolderViewModel>(sender) is { } folder)
				_ = SuggestionsNavigation.OpenAsync(folder.Path);
		}

		private void Folder_Click(object sender, RoutedEventArgs e)
		{
			if (Of<SuggestionFolderViewModel>(sender) is { } folder)
				folder.IsOpen = !folder.IsOpen;
			ViewModel.OnOpenChanged();
		}

		private void Tile_Expanding(Expander sender, ExpanderExpandingEventArgs args)
			=> DispatcherQueue.TryEnqueue(ViewModel.OnOpenChanged);

		private void Tile_Collapsed(Expander sender, ExpanderCollapsedEventArgs args)
			=> DispatcherQueue.TryEnqueue(ViewModel.OnOpenChanged);

		private void ToggleAll_Click(object sender, RoutedEventArgs e)
			=> ViewModel.ToggleAll();

		private void Chip_Click(object sender, RoutedEventArgs e)
		{
			if (sender is not Microsoft.UI.Xaml.Controls.Primitives.ToggleButton button || button.Tag is not FilterChipViewModel chip)
				return;
			ViewModel.PickKind(chip.Key);
			button.IsChecked = chip.IsOn;
		}

		private void PickAll_Click(object sender, RoutedEventArgs e)
		{
			if (sender is not CheckBox box || box.Tag is not SuggestionTileViewModel tile)
				return;
			tile.PickAll();
			box.IsChecked = tile.AllPicked;
		}

		// Who goes where, from what is ticked on screen; the move joins the queue at once.
		private async void Move_Click(object sender, RoutedEventArgs e)
		{
			if (Of<SuggestionTileViewModel>(sender) is not { CanMove: true } tile)
				return;
			var picked = tile.PickedRows;
			var lines = picked.Select(r => r.IsPerson ? r.Title + ": " + r.Detail
				: Counts.Format(Strings.MediaMind_InboxPlanGroupsReady.GetLocalizedResource(), r.Count)).ToList();
			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = string.Format(Strings.MediaMindSuggest_MoveTitle.GetLocalizedResource(), tile.LibraryName),
				Content = new StackPanel
				{
					Spacing = 12,
					Children =
					{
						new ScrollViewer
						{
							MaxHeight = 300,
							Content = new TextBlock { Text = string.Join("\n", lines), TextWrapping = TextWrapping.Wrap, LineHeight = 24 },
						},
						new TextBlock { Text = Strings.MediaMind_InboxMoveSafety.GetLocalizedResource(), TextWrapping = TextWrapping.Wrap, Opacity = 0.8 },
					},
				},
				PrimaryButtonText = tile.MoveText,
				CloseButtonText = "Cancel".GetLocalizedResource(),
				DefaultButton = ContentDialogButton.Primary,
			};
			if (await dialog.ShowOrSkipAsync() == ContentDialogResult.Primary)
				await ViewModel.MoveAsync(tile, picked);
		}

		// The bar stays open inside its border, which is what shows and hides.
		private void Status_Closing(InfoBar sender, InfoBarClosingEventArgs args)
		{
			args.Cancel = true;
			ViewModel.CloseStatus();
		}

		private async void StatusUndo_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.UndoMoveAsync();

		private void StatusCopies_Click(object sender, RoutedEventArgs e)
			=> _ = ViewModel.OpenCopiesAsync();

		private void Retry_Click(object sender, RoutedEventArgs e)
			=> _ = ViewModel.RefreshAsync();
	}
}
