// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Data;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Navigation;
using System.ComponentModel;
using Windows.System;

namespace Files.App.Views.People
{
	// MediaMind: one person's page, "people:{tab}:{person}" (docs/PEOPLE_TAB_V4_DESIGN.md). What it
	// does with files and faces is in .Actions.cs, the viewer in .Viewer.cs.
	public sealed partial class PersonPage : Page
	{
		// Narrower than this the column on the right lies over the page and opens on request.
		private const double WidePage = 1040;

		private IShellPage? appInstance;
		private bool isWide;

		public PersonPageViewModel ViewModel { get; private set; } = null!;

		public PersonPage()
		{
			InitializeComponent();
		}

		protected override async void OnNavigatedTo(NavigationEventArgs e)
		{
			var parameters = e.Parameter as NavigationArguments;
			appInstance = parameters?.AssociatedTabInstance;
			MediaMindPages.TryPerson(parameters?.NavPathParam, out var person, out var tab);
			ViewModel = new PersonPageViewModel(person) { Tab = tab };
			ViewModel.PropertyChanged += ViewModel_PropertyChanged;
			ViewModel.Viewer.PropertyChanged += Viewer_PropertyChanged;
			ViewModel.Renamed += ViewModel_Renamed;
			ViewModel.Left += ViewModel_Left;
			ViewModel.NotOneIndex += ViewModel_NotOneIndex;
			ListenForChanges();
			Bindings.Update();
			TabBar.SelectedItem = TabBar.Items[Math.Clamp(tab, 0, TabBar.Items.Count - 1)];
			ShowFileGroups();
			ShowFaceGroups();
			ShowGroupFolders();

			if (appInstance is IShellPage shell)
			{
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
				shell.ToolbarViewModel.CanRefresh = true;
				shell.ToolbarViewModel.CanGoBack = shell.CanNavigateBackward;
				shell.ToolbarViewModel.CanGoForward = shell.CanNavigateForward;
				shell.ToolbarViewModel.CanNavigateToParent = false;

				await shell.GetRequiredShellViewModel().SetWorkingDirectoryAsync("Home");
				shell.ToolbarViewModel.PathComponents.Clear();
				shell.ToolbarViewModel.PathComponents.Add(new PathBoxItem() { Title = Strings.People.GetLocalizedResource(), Path = "People" });
				shell.ToolbarViewModel.PathComponents.Add(new PathBoxItem()
				{
					Title = await MediaMindPages.TitleForAsync(parameters!.NavPathParam!) ?? string.Empty,
					Path = parameters.NavPathParam!,
				});
			}

			base.OnNavigatedTo(e);
		}

		protected override void OnNavigatedFrom(NavigationEventArgs e)
		{
			SetFullScreen(false);
			StopVideo();
			StopListeningForChanges();
			ViewModel.Dispose();
			base.OnNavigatedFrom(e);
		}

		private void ViewModel_PropertyChanged(object? sender, PropertyChangedEventArgs e)
		{
			switch (e.PropertyName)
			{
				case nameof(PersonPageViewModel.FileGroups):
					ShowFileGroups();
					break;
				case nameof(PersonPageViewModel.GroupFolders):
					ShowGroupFolders();
					break;
				case nameof(PersonPageViewModel.PickedGroup):
					GroupsList.SelectedItem = ViewModel.PickedGroup;
					break;
				// In a part shown for something to be done, a click adds to what is picked.
				case nameof(PersonPageViewModel.FileFilter):
					FilesGrid.SelectionMode = ViewModel.FileMoveVisibility == Visibility.Visible ? ListViewSelectionMode.Multiple : ListViewSelectionMode.Extended;
					break;
				// Last of what a new list tells: how many can be picked now.
				case nameof(PersonPageViewModel.FileMoveVisibility):
				case nameof(PersonPageViewModel.GroupEveryVisibility):
					ShowPicked();
					break;
				case nameof(PersonPageViewModel.FaceGroups):
					ShowFaceGroups();
					break;
				case nameof(PersonPageViewModel.UndoVisibility):
				case nameof(PersonPageViewModel.ZipVisibility):
					ShowMessageButton();
					break;
			}
		}

		private void ShowFileGroups()
			=> FilesGrid.ItemsSource = new CollectionViewSource { IsSourceGrouped = true, Source = ViewModel.FileGroups }.View;

		private void ShowGroupFolders()
			=> GroupGrid.ItemsSource = new CollectionViewSource { IsSourceGrouped = true, Source = ViewModel.GroupFolders }.View;

		private void ShowFaceGroups()
			=> FacesGrid.ItemsSource = new CollectionViewSource { IsSourceGrouped = true, Source = ViewModel.FaceGroups }.View;

		private static object? TagOf(object sender)
			=> (sender as FrameworkElement)?.Tag;

		private static string Loc(string key)
			=> key.GetLocalizedResource();

		// ---- where to go from here ------------------------------------------------------

		/// <summary>Where this page is now, its tab included: what Refresh opens again.</summary>
		internal string Address
			=> MediaMindPages.PersonAddress(ViewModel.Person, null, ViewModel.Tab);

		private void GoTo(string address)
			=> appInstance?.NavigateToPath(address, MediaMindPages.PageTypeFor(address));

		// The page is about the same person under another address: Back must not lead to the old one.
		private void ViewModel_Renamed(string person, string name)
		{
			GoTo(MediaMindPages.PersonAddress(person, name, ViewModel.Tab));
			if (Frame?.BackStack.Count > 0)
				Frame.BackStack.RemoveAt(Frame.BackStack.Count - 1);
			if (appInstance is IShellPage shell)
				shell.ToolbarViewModel.CanGoBack = shell.CanNavigateBackward;
		}

		private void ViewModel_Left()
			=> GoTo("People");

		// Somebody of one folder ("p:{library}:{number}") still has the plain list of their files.
		private async void ViewModel_NotOneIndex()
		{
			if (appInstance is IShellPage shell && ViewModel.Person.StartsWith("p:", StringComparison.Ordinal))
				await NavigationHelpers.OpenPath("person:" + ViewModel.Person[2..], shell);
		}

		private void BackToPeople_Click(object sender, RoutedEventArgs e)
			=> GoTo("People");

		private void Avatar_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PersonAvatarViewModel person)
				GoTo(MediaMindPages.PersonAddress(person.Ref, person.Name));
		}

		// A group: the People page on just that folder.
		private void Group_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is string path)
				GoTo(MediaMindPages.PeopleInPrefix + path);
		}

		private static Task OpenFolderAsync(string path)
			=> NavigationHelpers.OpenPathInNewTab(MediaMindPaths.OnMappedDrive(path), true);

		private static async Task OpenDuplicatesAsync(string folder)
		{
			var (libraryId, under) = await MediaMindLibraryLookup.FindAsync(Ioc.Default.GetRequiredService<IMediaMindEngineService>(), folder);
			await NavigationHelpers.OpenPathInNewTab(libraryId.Length > 0 ? $"duplicates:{libraryId}::{under}" : $"duplicates:::{folder}", true);
		}

		// ---- tabs, filters, sorting --------------------------------------------------------

		private void TabBar_SelectionChanged(SelectorBar sender, SelectorBarSelectionChangedEventArgs args)
		{
			if (ViewModel is not null && sender.SelectedItem is SelectorBarItem item)
			{
				ViewModel.Tab = sender.Items.IndexOf(item);
				ShowPicked();
			}
		}

		private void FileChip_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is FilterChipViewModel chip)
				ViewModel.FileFilter = chip.Key;
			KeepOn(sender);
		}

		private void FaceChip_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is FilterChipViewModel chip)
				ViewModel.FaceFilter = chip.Key;
			KeepOn(sender);
		}

		// One of them is always on: pressing it again does not switch it off.
		private static void KeepOn(object sender)
		{
			if (sender is Microsoft.UI.Xaml.Controls.Primitives.ToggleButton button)
				button.IsChecked = true;
		}

		private void SortMenu_Opening(object? sender, object e)
		{
			foreach (var item in (sender as MenuFlyout)?.Items.OfType<RadioMenuFlyoutItem>() ?? [])
				item.IsChecked = item.Tag as string == (item.GroupName == "Files" ? ViewModel.FileSort : ViewModel.FolderSort);
		}

		private void FileSort_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is string sort)
				ViewModel.FileSort = sort;
		}

		private void FolderSort_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is string sort)
				ViewModel.FolderSort = sort;
		}

		// ---- the column on the right ----------------------------------------------------------

		private void ContainerGrid_SizeChanged(object sender, SizeChangedEventArgs e)
		{
			FileSearchBox.Width = Math.Clamp(e.NewSize.Width - 560, 96, 240);
			GroupsColumn.Width = new GridLength(e.NewSize.Width < 720 ? 168 : 220);
			var wide = e.NewSize.Width >= WidePage;
			if (wide == isWide && e.PreviousSize.Width > 0)
				return;
			isWide = wide;
			Split.DisplayMode = wide ? SplitViewDisplayMode.Inline : SplitViewDisplayMode.Overlay;
			Split.IsPaneOpen = wide;
			PaneToggle.IsChecked = wide;
			// Over the page it needs a background of its own.
			PaneScroller.Background = (Microsoft.UI.Xaml.Media.Brush)Application.Current.Resources[
				wide ? "LayerFillColorDefaultBrush" : "SolidBackgroundFillColorBaseBrush"];
		}

		private void PaneToggle_Click(object sender, RoutedEventArgs e)
			=> Split.IsPaneOpen = PaneToggle.IsChecked == true;

		private void Split_PaneClosed(SplitView sender, object args)
			=> PaneToggle.IsChecked = false;

		// To the files of that folder.
		private void Place_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is not PersonPlaceViewModel place)
				return;
			TabBar.SelectedItem = FilesTabItem;
			if (!isWide)
				Split.IsPaneOpen = false;
			if (ViewModel.GroupOf(place.Path) is PersonFolderGroup { Count: > 0 } group)
				ListSync.AfterSettled(FilesGrid, () => FilesGrid.ScrollIntoView(group[0], ScrollIntoViewAlignment.Leading));
		}

		// ---- name and tags ----------------------------------------------------------------------

		private async void NameBox_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (e.Key == VirtualKey.Enter)
			{
				e.Handled = true;
				await ViewModel.RenameAsync(NameBox.Text);
			}
			else if (e.Key == VirtualKey.Escape)
			{
				e.Handled = true;
				NameBox.Text = ViewModel.Name;
			}
		}

		// Clicking away names somebody who had no name; a name that was there is only changed by
		// Enter, so a stray key in the box never renames anyone.
		private async void NameBox_LostFocus(object sender, RoutedEventArgs e)
		{
			if (ViewModel.IsNamed)
				NameBox.Text = ViewModel.Name;
			else
				await ViewModel.RenameAsync(NameBox.Text);
		}

		private async void TagsBox_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (e.Key != VirtualKey.Enter)
				return;
			e.Handled = true;
			await ViewModel.SaveTagsAsync(TagsBox.Text);
		}

		private async void TagsBox_LostFocus(object sender, RoutedEventArgs e)
			=> await ViewModel.SaveTagsAsync(TagsBox.Text);

		// ---- the message ----------------------------------------------------------------------------

		private void ShowMessageButton()
		{
			var undo = ViewModel.UndoVisibility == Visibility.Visible;
			MessageButton.Content = Loc(undo ? "MediaMind_PP_Undo" : "MediaMind_PeopleShowZip");
			MessageButton.Visibility = undo || ViewModel.Zip is not null ? Visibility.Visible : Visibility.Collapsed;
		}

		private async void Message_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.UndoVisibility == Visibility.Visible)
				await ViewModel.UndoAsync();
			else if (System.IO.Path.GetDirectoryName(ViewModel.Zip) is string folder)
				await OpenFolderAsync(folder);
		}
	}
}
