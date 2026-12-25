// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.ViewModels.Studio;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Navigation;
using Windows.ApplicationModel.DataTransfer;

namespace Files.App.Views.Studio
{
	// MediaMind Studio: one Duplicates set's pictures made into a collage ("studio:{library}:{group}:{under}"),
	// or pictures sent from Suggestions ("studio:files:…", MediaMindPages.StudioFilesAddress).
	// Back returns to the same set, where the originals can be removed once the collage is saved.
	public sealed partial class StudioPage : Page
	{
		private IShellPage? appInstance;

		public StudioPageViewModel ViewModel { get; private set; } = null!;

		// The pictures being dragged from the list, for a drop on the collage.
		private List<StudioPictureViewModel> dragged = [];

		public StudioPage()
		{
			InitializeComponent();
		}

		protected override async void OnNavigatedTo(NavigationEventArgs e)
		{
			if (e.Parameter is not NavigationArguments parameters || parameters.NavPathParam is not string navPath)
				return;
			appInstance = parameters.AssociatedTabInstance!;

			if (Utils.MediaMind.MediaMindPages.TryStudioFiles(navPath, out var files))
				ViewModel = new StudioPageViewModel(files);
			else
			{
				var parts = navPath.Split(':', 4);
				ViewModel = new StudioPageViewModel(
					parts.Length > 1 ? parts[1] : string.Empty,
					parts.Length > 2 && long.TryParse(parts[2], out var group) ? group : 0,
					parts.Length > 3 ? parts[3] : string.Empty);
			}
			Bindings.Update();

			var shellViewModel = appInstance.GetRequiredShellViewModel();
			appInstance.InstanceViewModel.IsPageTypeNotHome = true;
			appInstance.InstanceViewModel.IsPageTypeSearchResults = false;
			appInstance.InstanceViewModel.IsPageTypeMtpDevice = false;
			appInstance.InstanceViewModel.IsPageTypeRecycleBin = false;
			appInstance.InstanceViewModel.IsPageTypeCloudDrive = false;
			appInstance.InstanceViewModel.IsPageTypeFtp = false;
			appInstance.InstanceViewModel.IsPageTypeZipFolder = false;
			appInstance.InstanceViewModel.IsPageTypeLibrary = false;
			appInstance.InstanceViewModel.GitRepositoryPath = null;
			appInstance.InstanceViewModel.IsGitRepository = false;
			appInstance.InstanceViewModel.IsPageTypeReleaseNotes = false;
			appInstance.ToolbarViewModel.CanRefresh = true;
			appInstance.ToolbarViewModel.CanGoBack = appInstance.CanNavigateBackward;
			appInstance.ToolbarViewModel.CanGoForward = appInstance.CanNavigateForward;
			appInstance.ToolbarViewModel.CanNavigateToParent = true;

			await shellViewModel.SetWorkingDirectoryAsync("Home");

			_ = Utils.MediaMind.MediaMindPages.ShowFolderPathAsync(appInstance, navPath, Strings.MediaMind_StudioTitle.GetLocalizedResource());

			Utils.MediaMind.SidebarAutoCollapse.Enter();
			base.OnNavigatedTo(e);
			await ViewModel.LoadAsync();
		}

		protected override void OnNavigatedFrom(NavigationEventArgs e)
		{
			Utils.MediaMind.SidebarAutoCollapse.Leave();
			base.OnNavigatedFrom(e);
		}

		private void Back_Click(object sender, RoutedEventArgs e)
			=> appInstance?.NavigateToPath(ViewModel.BackAddress, Utils.MediaMind.MediaMindPages.PageTypeFor(ViewModel.BackAddress));

		private void ShowInFolder_Click(object sender, RoutedEventArgs e)
		{
			// A vault library's paths come back as UNC, which the shell can't open: use its drive letter.
			if (SystemIO.Path.GetDirectoryName(ViewModel.SavedPath) is { Length: > 0 } folder)
				appInstance?.NavigateToPath(Utils.MediaMind.MediaMindPaths.OnMappedDrive(folder), null);
		}

		private async void Save_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.SaveAsync();

		// The preview is made for the size it is shown at (in real pixels), so it stays sharp.
		private void PreviewArea_SizeChanged(object sender, SizeChangedEventArgs e)
		{
			// The page can be laid out before its set is known; the next change of size measures it then.
			if (ViewModel is null)
				return;
			var scale = XamlRoot?.RasterizationScale ?? 1;
			var side = (int)Math.Clamp(Math.Max(e.NewSize.Width, e.NewSize.Height) * scale, 400, 2400);
			if (Math.Abs(side - ViewModel.PreviewMaxSide) < ViewModel.PreviewMaxSide / 5)
				return;
			ViewModel.PreviewMaxSide = side;
			if (ViewModel.Pictures.Count > 0)
				ViewModel.SchedulePreview();
		}

		private void PictureList_DragItemsStarting(object sender, DragItemsStartingEventArgs e)
			=> dragged = e.Items.OfType<StudioPictureViewModel>().ToList();

		private void PictureList_DragItemsCompleted(ListViewBase sender, DragItemsCompletedEventArgs args)
			=> dragged = [];

		private void PreviewArea_DragOver(object sender, DragEventArgs e)
		{
			if (dragged.Count == 0)
				return;
			e.AcceptedOperation = DataPackageOperation.Copy;
			e.DragUIOverride.Caption = Strings.MediaMind_StudioAddToCollage.GetLocalizedResource();
		}

		private void PreviewArea_Drop(object sender, DragEventArgs e)
		{
			ViewModel.AddToEnd(dragged);
			dragged = [];
		}
	}
}
