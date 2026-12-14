// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.Views.MediaMind
{
	// The Suggestions page: the open notifications, each with one button to its page. While it
	// shows, the list is read again every few seconds (SuggestionsViewModel.Shown).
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

		private void NoticeList_ContainerContentChanging(ListViewBase sender, ContainerContentChangingEventArgs args)
		{
			if (!args.InRecycleQueue && args.Item is NoticeItem item)
				_ = item.LoadThumbsAsync();
		}

		private void Open_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.DataContext is NoticeItem item)
				_ = ViewModel.OpenAsync(item);
		}

		private void Retry_Click(object sender, RoutedEventArgs e)
			=> _ = ViewModel.RefreshAsync();
	}
}
