// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Navigation;

namespace Files.App.Views.MediaMind
{
	// The Suggestions page in a tab ("suggestions:"): the toolbar's Suggestions button, the scan
	// strip and the tray's "Open MediaMind" open it. All of it is SuggestionsView.
	public sealed partial class SuggestionsPage : Page
	{
		public SuggestionsPage()
		{
			InitializeComponent();
		}

		protected override async void OnNavigatedTo(NavigationEventArgs e)
		{
			if (e.Parameter is not NavigationArguments parameters || parameters.AssociatedTabInstance is not { } shell)
				return;

			var instance = shell.InstanceViewModel;
			instance.IsPageTypeNotHome = true;
			instance.IsPageTypeSearchResults = false;
			instance.IsPageTypeMtpDevice = false;
			instance.IsPageTypeRecycleBin = false;
			instance.IsPageTypeCloudDrive = false;
			instance.IsPageTypeFtp = false;
			instance.IsPageTypeZipFolder = false;
			instance.IsPageTypeLibrary = false;
			instance.GitRepositoryPath = null;
			instance.IsGitRepository = false;
			instance.IsPageTypeReleaseNotes = false;
			shell.ToolbarViewModel.CanRefresh = false;
			shell.ToolbarViewModel.CanGoBack = shell.CanNavigateBackward;
			shell.ToolbarViewModel.CanGoForward = shell.CanNavigateForward;
			shell.ToolbarViewModel.CanNavigateToParent = false;

			await shell.GetRequiredShellViewModel().SetWorkingDirectoryAsync("Home");

			shell.ToolbarViewModel.PathComponents.Clear();
			shell.ToolbarViewModel.PathComponents.Add(new PathBoxItem()
			{
				Title = Strings.MediaMind_Suggestions.GetLocalizedResource(),
				Path = parameters.NavPathParam,
			});

			Utils.MediaMind.SidebarAutoCollapse.Enter();
			base.OnNavigatedTo(e);
		}

		protected override void OnNavigatedFrom(NavigationEventArgs e)
		{
			Utils.MediaMind.SidebarAutoCollapse.Leave();
			base.OnNavigatedFrom(e);
		}
	}
}
