// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.UserControls.MediaMind
{
	// MediaMind: the window's bottom bar. One line says what runs or what waits for the user;
	// clicking it opens every task above the bar (the digiKam progress manager's place).
	public sealed partial class ActivityBar : UserControl
	{
		public ScanActivityViewModel ViewModel { get; } = Ioc.Default.GetRequiredService<ScanActivityViewModel>();

		public ActivityBar()
		{
			InitializeComponent();
		}

		private void Toggle_Click(object sender, RoutedEventArgs e)
			=> ViewModel.IsExpanded = !ViewModel.IsExpanded;
	}
}
