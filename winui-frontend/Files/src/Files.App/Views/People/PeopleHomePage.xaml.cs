// Copyright (c) Files Community
// Licensed under the MIT License.

using CommunityToolkit.WinUI;
using Files.App.Utils.MediaMind;
using Files.App.Services.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Navigation;
using Windows.ApplicationModel.DataTransfer;
using Windows.System;

namespace Files.App.Views.People
{
	// MediaMind: "People": everyone in every scanned folder, and "people-in:{folder}": the people whose
	// own folders lie in that one (docs/PEOPLE_TAB_V4_DESIGN.md). A click on somebody opens their
	// page. Always opens, even with nothing scanned yet.
	public sealed partial class PeopleHomePage : Page
	{
		private IShellPage? appInstance;
		private IShellPage AppInstance
			=> appInstance ?? throw new InvalidOperationException("The People home page has not been initialized.");

		private string address = "People";

		public PeopleHomePageViewModel ViewModel { get; } = new();

		public PeopleHomePage()
		{
			InitializeComponent();
		}

		protected override async void OnNavigatedTo(NavigationEventArgs e)
		{
			if (e.Parameter is NavigationArguments parameters)
			{
				appInstance = parameters.AssociatedTabInstance;
				address = parameters.NavPathParam ?? address;
			}

			var place = address.StartsWith(MediaMindPages.PeopleInPrefix, StringComparison.Ordinal) ? address[MediaMindPages.PeopleInPrefix.Length..] : null;
			if (place is not null)
				ViewModel.OpenGroupFolder(place);
			if (e.NavigationMode == NavigationMode.Back && ViewModel.Return(address) is double scroll and > 0)
				ListSync.AfterSettled(PeopleGrid, () => Scroller()?.ChangeView(null, scroll, null, true));

			if (appInstance is not null)
			{
				var shellViewModel = AppInstance.GetRequiredShellViewModel();

				AppInstance.InstanceViewModel.IsPageTypeNotHome = true;
				AppInstance.InstanceViewModel.IsPageTypeSearchResults = false;
				AppInstance.InstanceViewModel.IsPageTypeMtpDevice = false;
				AppInstance.InstanceViewModel.IsPageTypeRecycleBin = false;
				AppInstance.InstanceViewModel.IsPageTypeCloudDrive = false;
				AppInstance.InstanceViewModel.IsPageTypeFtp = false;
				AppInstance.InstanceViewModel.IsPageTypeZipFolder = false;
				AppInstance.InstanceViewModel.IsPageTypeLibrary = false;
				AppInstance.InstanceViewModel.GitRepositoryPath = null;
				AppInstance.InstanceViewModel.IsGitRepository = false;
				AppInstance.InstanceViewModel.IsPageTypeReleaseNotes = false;
				AppInstance.ToolbarViewModel.CanRefresh = true;
				AppInstance.ToolbarViewModel.CanGoBack = AppInstance.CanNavigateBackward;
				AppInstance.ToolbarViewModel.CanGoForward = AppInstance.CanNavigateForward;
				AppInstance.ToolbarViewModel.CanNavigateToParent = false;

				await shellViewModel.SetWorkingDirectoryAsync("Home");

				AppInstance.ToolbarViewModel.PathComponents.Clear();
				AppInstance.ToolbarViewModel.PathComponents.Add(new PathBoxItem()
				{
					Title = Strings.People.GetLocalizedResource(),
					Path = "People",
				});
				if (address != "People")
					AppInstance.ToolbarViewModel.PathComponents.Add(new PathBoxItem()
					{
						// A collection's address is "c:{id}", which is no name to show.
						Title = place?.StartsWith(PeopleHomePageViewModel.CollectionPlace(string.Empty), StringComparison.Ordinal) == true
							? Loc("MediaMind_PeopleCollections")
							: System.IO.Path.GetFileName(address.TrimEnd('\\', '/')),
						Path = address,
					});
			}

			base.OnNavigatedTo(e);
		}

		protected override void OnNavigatedFrom(NavigationEventArgs e)
		{
			ViewModel.Leave(address, Scroller()?.VerticalOffset ?? 0);
			ViewModel.Dispose();
			base.OnNavigatedFrom(e);
		}

		private ScrollViewer? Scroller()
			=> PeopleGrid.FindDescendant<ScrollViewer>();

		private static object? TagOf(object sender)
			=> (sender as FrameworkElement)?.Tag;

		private static string Loc(string key)
			=> key.GetLocalizedResource();

		// ---- open ---------------------------------------------------------------

		private void GoTo(string to)
			=> appInstance?.NavigateToPath(to, MediaMindPages.PageTypeFor(to));

		private async void OpenWhosWho(string folder)
		{
			var path = MediaMindPaths.OnMappedDrive(folder);
			var (libraryId, under) = await MediaMindLibraryLookup.FindAsync(Ioc.Default.GetRequiredService<IMediaMindEngineService>(), path);
			GoTo(libraryId.Length > 0 ? $"teach:{libraryId}:{under}" : $"teach::{path}");
		}

		// One click: a person's page, or a group of people.
		private void Card_ItemClick(object sender, ItemClickEventArgs e)
		{
			switch (e.ClickedItem)
			{
				// While picking several people a click only picks.
				case PeopleTileViewModel when ReferenceEquals(sender, PeopleGrid) && ViewModel.IsSelecting:
					break;
				case PeopleTileViewModel tile:
					OpenPerson(tile, ViewModel.TabFor);
					break;
				case PeopleFamilyViewModel family when ViewModel.IsGroup(family.Path):
					GoTo(MediaMindPages.PeopleInPrefix + family.Path);
					break;
				case PeopleFamilyViewModel { HasFacesToName: true } toName:
					OpenWhosWho(toName.Path);
					break;
				// A pinned folder whose people have moved away is still a folder.
				case PeopleFamilyViewModel folder:
					OpenFolder(folder.Path);
					break;
			}
		}

		// Without a ref the folders are still indexed one by one: the pop-up, which can read that.
		private void OpenPerson(PeopleTileViewModel tile, int tab)
		{
			if (tile.Entry.Ref is string person)
				GoTo(MediaMindPages.PersonAddress(person, tile.Entry.Name, tab));
			else
				ViewModel.OpenDetail(tile);
		}

		private void Tip_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PeopleTipViewModel tip)
				OpenPerson(tip.Person, tip.Tab);
		}

		private void GroupAll_Click(object sender, RoutedEventArgs e)
			=> GoTo("People");

		private void GroupCrumb_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is string path)
				GoTo(MediaMindPages.PeopleInPrefix + path);
		}

		private void GroupFiles_Click(object sender, RoutedEventArgs e)
			=> ViewModel.OpenGroupFiles();

		private async void GroupPin_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.ToggleGroupPinAsync();

		private static async void OpenFolder(string path)
			=> await NavigationHelpers.OpenPathInNewTab(MediaMindPaths.OnMappedDrive(path), true);

		private void Family_ContextRequested(UIElement sender, ContextRequestedEventArgs e)
		{
			if (TagOf(sender) is not PeopleFamilyViewModel family)
				return;

			var flyout = new MenuFlyout();
			flyout.Items.Add(PinItem(ViewModel.IsPinned(family.Path), () => ViewModel.TogglePinAsync(family)));
			ShowFlyout(flyout, sender, e);
		}

		private async void SharedAdd_Click(object sender, RoutedEventArgs e)
		{
			if (FolderPicker.Pick(out var folder, ViewModel.GroupPath, true))
				await ViewModel.SetSharedAsync(folder, null);
		}

		private async void SharedRemove_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is string path)
				await ViewModel.SetSharedAsync(null, path);
		}

		private void SharedOpen_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is string path)
				OpenFolder(path);
		}

		private async void GroupOpen_Click(object sender, RoutedEventArgs e)
			=> await NavigationHelpers.OpenPathInNewTab(ViewModel.GroupPath, true);

		// ---- finding and sorting ----------------------------------------------------

		// Enter opens whoever is first: a name typed out in full is one key away from their page.
		private void SearchBox_QuerySubmitted(AutoSuggestBox sender, AutoSuggestBoxQuerySubmittedEventArgs args)
		{
			if (sender.Text.Trim().Length > 0 && ViewModel.MainPeople.FirstOrDefault() is PeopleTileViewModel first)
				OpenPerson(first, ViewModel.TabFor);
		}

		private void SearchKey_Invoked(KeyboardAccelerator sender, KeyboardAcceleratorInvokedEventArgs args)
		{
			args.Handled = true;
			SearchBox.Focus(FocusState.Keyboard);
		}

		private void LensChip_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is FilterChipViewModel chip)
				ViewModel.Lens = chip.Key;
			// One of them is always on: pressing it again does not switch it off.
			if (sender is ToggleButton button)
				button.IsChecked = true;
		}

		private void SortMenu_Opening(object? sender, object e)
		{
			foreach (var item in (sender as MenuFlyout)?.Items.OfType<RadioMenuFlyoutItem>() ?? [])
				item.IsChecked = item.Tag as string == ViewModel.Sort;
		}

		private void Sort_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is string sort)
				ViewModel.Sort = sort;
		}

		private void CollectionChip_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is CollectionChipViewModel chip)
				GoTo(MediaMindPages.PeopleInPrefix + PeopleHomePageViewModel.CollectionPlace(chip.Id));
		}

		// A tag is a search: everyone with that tag, or everyone living in that folder.
		private void TagChip_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is string tag)
				ViewModel.SearchText = tag;
		}

		// ---- picking several people ----------------------------------------------

		private void SelectToggle_Changed(object sender, RoutedEventArgs e)
		{
			var on = SelectToggle.IsChecked == true;
			if (!on)
				PeopleGrid.SelectedItems.Clear();
			PeopleGrid.CanDragItems = !on;
			PeopleGrid.SelectionMode = on ? ListViewSelectionMode.Multiple : ListViewSelectionMode.None;
			ViewModel.SelectedCount = PeopleGrid.SelectedItems.Count;
		}

		private void PeopleGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
			=> ViewModel.SelectedCount = PeopleGrid.SelectedItems.Count;

		private void ShowSelected_Click(object sender, RoutedEventArgs e)
		{
			var picked = PeopleGrid.SelectedItems.OfType<PeopleTileViewModel>().ToList();
			// One person has a page of their own; the pop-up is for several together.
			if (picked.Count == 1)
				OpenPerson(picked[0], 0);
			else
				ViewModel.OpenGroup(picked);
		}

		private void ClearSelected_Click(object sender, RoutedEventArgs e)
			=> PeopleGrid.SelectedItems.Clear();

		// ---- person pop-up ------------------------------------------------------

		private void DetailScrim_Tapped(object sender, TappedRoutedEventArgs e)
			=> ViewModel.CloseDetail();

		private void DetailCard_Tapped(object sender, TappedRoutedEventArgs e)
			=> e.Handled = true;

		private void DetailClose_Click(object sender, RoutedEventArgs e)
			=> ViewModel.CloseDetail();

		private void DetailEscape_Invoked(KeyboardAccelerator sender, KeyboardAcceleratorInvokedEventArgs args)
		{
			args.Handled = true;
			ViewModel.CloseDetail();
		}

		// The full person view opens beside the People page, which stays as it is.
		private async void DetailOpenInTab_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Detail is not { } detail)
				return;

			ViewModel.CloseDetail();
			await NavigationHelpers.OpenPathInNewTab(detail.Path, true);
		}

		// Their own folder, as a normal folder tab.
		private async void DetailOpenHome_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Detail?.Home is { } home)
				await NavigationHelpers.OpenPathInNewTab(home, true);
		}

		// The zip goes into a folder they pick, named after the people shown.
		private async void DetailExport_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Detail is { CanExport: true } detail && FolderPicker.Pick(out var folder))
				await detail.ExportAsync(folder);
		}

		private async void DetailShowZip_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Detail?.ExportedZip is { } zip && System.IO.Path.GetDirectoryName(zip) is { } folder)
				await NavigationHelpers.OpenPathInNewTab(folder, true);
		}

		private async void DetailTagsBox_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (e.Key == VirtualKey.Enter)
			{
				e.Handled = true;
				await CommitDetailTagsAsync();
			}
		}

		private async void DetailTagsBox_LostFocus(object sender, RoutedEventArgs e)
			=> await CommitDetailTagsAsync();

		private async Task CommitDetailTagsAsync()
		{
			if (ViewModel.Detail is { } detail && await detail.SaveTagsAsync(DetailTagsBox.Text))
				await ViewModel.RefreshAsync();
		}

		private async void DetailNameBox_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (e.Key == VirtualKey.Enter)
			{
				e.Handled = true;
				await CommitDetailNameAsync();
			}
		}

		private async void DetailNameBox_LostFocus(object sender, RoutedEventArgs e)
			=> await CommitDetailNameAsync();

		private async Task CommitDetailNameAsync()
		{
			if (ViewModel.Detail is { } detail && await detail.RenameAsync(DetailNameBox.Text))
				await ViewModel.RefreshAsync();
		}

		private async void DetailGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
		{
			if (ViewModel.Detail is not { } detail)
				return;
			if (DetailFaces.Model != detail.FileFaces)
			{
				DetailFaces.Model = detail.FileFaces;
				detail.FileFaces.Corrected += async _ => await ViewModel.RefreshAsync();
			}
			await detail.CheckAsync((sender as GridView)?.SelectedItem as PersonMediaThumbViewModel);
		}

		private void DetailFace_Clicked(object? sender, FileFaceViewModel face)
			=> ViewModel.Detail?.FileFaces.Select(face);

		private async void MediaThumb_DoubleTapped(object sender, DoubleTappedRoutedEventArgs e)
		{
			if (TagOf(sender) is not PersonMediaThumbViewModel thumb)
				return;

			try
			{
				var file = await MediaMindPaths.FileAsync(thumb.AbsPath);
				await Launcher.LaunchFileAsync(file);
			}
			// The photo may have been moved or deleted since the scan.
			catch (Exception)
			{
			}
		}

		// ---- remove / merge / restore -------------------------------------------

		private async Task MergeAsync(PeopleTileViewModel source)
		{
			var box = new AutoSuggestBox { PlaceholderText = Loc("MediaMind_PeopleMergeName"), MinWidth = 300 };
			var error = new TextBlock
			{
				Foreground = (Microsoft.UI.Xaml.Media.Brush)Application.Current.Resources["SystemFillColorCriticalBrush"],
				TextWrapping = TextWrapping.Wrap,
				Visibility = Visibility.Collapsed,
			};
			box.TextChanged += (s, args) =>
			{
				error.Visibility = Visibility.Collapsed;
				if (args.Reason == AutoSuggestionBoxTextChangeReason.UserInput)
					s.ItemsSource = ViewModel.MergeNameChoices(source, s.Text).ToList();
			};

			PeopleTileViewModel? target = null;
			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = $"{Loc("MediaMind_PeopleMergeTitle")}…",
				Content = new StackPanel { Spacing = 8, Children = { FaceColumn(source), box, error } },
				PrimaryButtonText = Loc("MediaMind_PeopleMerge"),
				CloseButtonText = Loc("Cancel"),
				DefaultButton = ContentDialogButton.Primary,
			};
			dialog.PrimaryButtonClick += (_, args) =>
			{
				target = ViewModel.FindMergeTarget(source, box.Text);
				if (target is null)
				{
					args.Cancel = true;
					error.Text = string.Format(Loc("MediaMind_PeopleMergeNoMatch"), box.Text.Trim());
					error.Visibility = Visibility.Visible;
				}
			};

			if (await dialog.ShowOrSkipAsync() == ContentDialogResult.Primary && target is not null)
				await ViewModel.MergeAsync(source, target);
		}

		private async void HiddenButton_Click(object sender, RoutedEventArgs e)
		{
			var list = new StackPanel { Spacing = 8, MinWidth = 320 };
			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = Loc("MediaMind_PeopleHiddenTitle"),
				Content = new ScrollViewer { MaxHeight = 420, Content = list },
				CloseButtonText = Loc("Close"),
			};

			foreach (var tile in ViewModel.HiddenPeople.ToList())
			{
				var row = new Grid { ColumnSpacing = 12 };
				row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
				row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
				row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

				var picture = TilePicture(tile, 40);
				var label = new TextBlock { Text = $"{tile.Text}  ·  {tile.MediaCount}", VerticalAlignment = VerticalAlignment.Center };
				var restore = new Button { Content = Loc("MediaMind_PeopleRestore") };
				restore.Click += async (_, _) =>
				{
					restore.IsEnabled = false;
					list.Children.Remove(row);
					await ViewModel.UnhideAsync(tile);
					if (list.Children.Count == 0)
						dialog.Hide();
				};

				Grid.SetColumn(label, 1);
				Grid.SetColumn(restore, 2);
				row.Children.Add(picture);
				row.Children.Add(label);
				row.Children.Add(restore);
				list.Children.Add(row);
			}

			await dialog.ShowOrSkipAsync();
		}

		// ---- pin ----------------------------------------------------------------

		private void Tile_PointerEntered(object sender, PointerRoutedEventArgs e)
			=> SetHover(sender, true);

		private void Tile_PointerExited(object sender, PointerRoutedEventArgs e)
			=> SetHover(sender, false);

		private static void SetHover(object sender, bool hovered)
		{
			switch (TagOf(sender))
			{
				case PeopleTileViewModel tile:
					tile.IsHovered = hovered;
					break;
			}
		}

		private async void PinButton_Click(object sender, RoutedEventArgs e)
		{
			switch (TagOf(sender))
			{
				case PeopleTileViewModel tile:
					await ViewModel.TogglePinAsync(tile);
					break;
			}
		}

		// ---- context menus ------------------------------------------------------

		private void PersonTile_ContextRequested(UIElement sender, ContextRequestedEventArgs e)
		{
			if (TagOf(sender) is PeopleTileViewModel tile)
				ShowFlyout(PersonMenu(tile), sender, e);
		}

		// The same menu from the "…" on the tile and from a right-click.
		private void PersonMore_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PeopleTileViewModel tile)
				PersonMenu(tile).ShowAt((FrameworkElement)sender);
		}

		private MenuFlyout PersonMenu(PeopleTileViewModel tile)
		{
			var flyout = new MenuFlyout();
			void Add(string text, Func<Task> action, string? tip = null)
			{
				var item = new MenuFlyoutItem { Text = text };
				if (tip is not null)
					ToolTipService.SetToolTip(item, tip);
				item.Click += async (_, _) => await action();
				flyout.Items.Add(item);
			}

			Add(Loc("MediaMind_PH_OpenInTab"), () => NavigationHelpers.OpenPathInNewTab(tile.Address, true));
			flyout.Items.Add(PinItem(tile.IsPinned, () => ViewModel.TogglePinAsync(tile)));
			AddCollectionItems(flyout, tile.Keys, tile.Entry.CollectionId is not null);
			flyout.Items.Add(new MenuFlyoutSeparator());
			Add(Loc("MediaMind_PP_SameAs"), () => MergeAsync(tile));
			Add(Loc("MediaMind_PP_Remove"), () => ViewModel.HideAsync(tile), Loc("MediaMind_PeopleRemoveTip"));
			return flyout;
		}

		private void CollectionChip_ContextRequested(UIElement sender, ContextRequestedEventArgs e)
		{
			if (TagOf(sender) is not CollectionChipViewModel chip)
				return;

			var flyout = new MenuFlyout();
			AddCollectionManageItems(flyout, chip.Id, chip.Name);
			ShowFlyout(flyout, sender, e);
		}

		private static MenuFlyoutItem PinItem(bool isPinned, Func<Task> toggle)
		{
			var item = new MenuFlyoutItem { Text = Loc(isPinned ? "MediaMind_PeopleUnpin" : "MediaMind_PeoplePin") };
			item.Click += async (_, _) => await toggle();
			return item;
		}

		private void AddCollectionItems(MenuFlyout flyout, IReadOnlyList<string> keys, bool canRemove)
		{
			var move = new MenuFlyoutSubItem
			{
				Text = Loc("MediaMind_PeopleMoveToCollection"),
				IsEnabled = ViewModel.Collections.Count > 0,
			};
			foreach (var collection in ViewModel.Collections)
			{
				var id = collection.Id;
				var item = new MenuFlyoutItem { Text = collection.Name };
				item.Click += async (_, _) => await ViewModel.MoveToCollectionAsync(id, keys);
				move.Items.Add(item);
			}

			flyout.Items.Add(move);

			if (canRemove)
			{
				var remove = new MenuFlyoutItem { Text = Loc("MediaMind_PeopleRemoveFromCollection") };
				remove.Click += async (_, _) => await ViewModel.RemoveFromCollectionAsync(keys);
				flyout.Items.Add(remove);
			}
		}

		private void AddCollectionManageItems(MenuFlyout flyout, string collectionId, string name)
		{
			var rename = new MenuFlyoutItem { Text = Loc("Rename") };
			rename.Click += async (_, _) =>
			{
				var newName = await PromptNameAsync(Loc("Rename"), Loc("Rename"), name);
				if (newName is not null)
					await ViewModel.RenameCollectionAsync(collectionId, newName);
			};
			flyout.Items.Add(rename);

			var delete = new MenuFlyoutItem { Text = Loc("Delete") };
			delete.Click += async (_, _) => await ViewModel.DeleteCollectionAsync(collectionId);
			flyout.Items.Add(delete);
		}

		private static void ShowFlyout(MenuFlyout flyout, UIElement sender, ContextRequestedEventArgs e)
		{
			e.Handled = true;
			if (e.TryGetPosition(sender, out var point))
				flyout.ShowAt(sender, new FlyoutShowOptions { Position = point });
			else
				flyout.ShowAt((FrameworkElement)sender);
		}

		// ---- collections: create, drag and drop ---------------------------------

		private async void NewCollection_Click(object sender, RoutedEventArgs e)
		{
			var name = await PromptNameAsync(Loc("MediaMind_PeopleNewCollection"), Loc("Create"));
			if (name is not null)
				await ViewModel.CreateCollectionAsync(name);
		}

		private async Task<string?> PromptNameAsync(string title, string primaryText, string initial = "")
		{
			var box = new TextBox
			{
				PlaceholderText = Loc("MediaMind_PeopleCollectionName"),
				Text = initial,
			};
			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = title,
				Content = box,
				PrimaryButtonText = primaryText,
				CloseButtonText = Loc("Cancel"),
				DefaultButton = ContentDialogButton.Primary,
			};

			var result = await dialog.ShowOrSkipAsync();
			return result == ContentDialogResult.Primary && !string.IsNullOrWhiteSpace(box.Text) ? box.Text.Trim() : null;
		}

		// A person can be dragged onto a collection.
		private void Tiles_DragItemsStarting(object sender, DragItemsStartingEventArgs e)
		{
			if (e.Items.FirstOrDefault() is not PeopleTileViewModel tile)
			{
				e.Cancel = true;
				return;
			}
			PeopleDragPayload.Keys = tile.Keys;
			PeopleDragPayload.Label = tile.Text;
			e.Data.SetText(PeopleDragPayload.Label);
			e.Data.RequestedOperation = DataPackageOperation.Move;
		}

		private static (string Id, string Name)? CollectionTarget(object sender)
			=> TagOf(sender) is CollectionChipViewModel chip ? (chip.Id, chip.Name) : null;

		private void Collection_DragOver(object sender, DragEventArgs e)
		{
			if (PeopleDragPayload.Keys is null || CollectionTarget(sender) is not { } target)
				return;

			e.AcceptedOperation = DataPackageOperation.Move;
			e.DragUIOverride.Caption = $"{Loc("MediaMind_PeopleMoveToCollection")}: {target.Name}";
			e.Handled = true;
		}

		private async void Collection_Drop(object sender, DragEventArgs e)
		{
			var keys = PeopleDragPayload.Keys;
			PeopleDragPayload.Keys = null;
			e.Handled = true;

			if (keys is null || CollectionTarget(sender) is not { } target)
				return;

			await ViewModel.MoveToCollectionAsync(target.Id, keys);
		}

		// ---- the same-person question ---------------------------------------------

		private void SameNameYes_Click(object sender, RoutedEventArgs e)
			=> ViewModel.IsChoosingName = true;

		private void SameNameBack_Click(object sender, RoutedEventArgs e)
			=> ViewModel.IsChoosingName = false;

		private async void SameNameNo_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.KeepApartAsync();

		private async void SameNameKeepA_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.KeepNameAsync(keepA: true);

		private async void SameNameKeepB_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.KeepNameAsync(keepA: false);

		// A look at that person's photos before answering.
		private void QuestionFace_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PeopleTileViewModel tile)
				OpenPerson(tile, PersonPageViewModel.FilesTab);
		}

		private static PersonPicture TilePicture(PeopleTileViewModel tile, double size)
		{
			var picture = new PersonPicture
			{
				Width = size,
				Height = size,
				DisplayName = tile.Text,
				ProfilePicture = tile.Thumbnail,
			};
			// The thumbnail arrives asynchronously after the dialog is already up.
			tile.PropertyChanged += (_, args) =>
			{
				if (args.PropertyName == nameof(PeopleTileViewModel.Thumbnail))
					picture.ProfilePicture = tile.Thumbnail;
			};
			return picture;
		}

		private static StackPanel FaceColumn(PeopleTileViewModel tile)
		{
			var picture = TilePicture(tile, 112);
			var column = new StackPanel { Spacing = 8, HorizontalAlignment = HorizontalAlignment.Center };
			column.Children.Add(picture);
			column.Children.Add(new TextBlock
			{
				Text = tile.Text,
				FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
				HorizontalAlignment = HorizontalAlignment.Center,
			});
			return column;
		}

		// ---- inline naming ------------------------------------------------------

		private async void PersonNameTextBox_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			if (e.Key != VirtualKey.Enter)
				return;

			e.Handled = true;
			if (sender is TextBox { Tag: PeopleTileViewModel tile })
				await ViewModel.NamedAsync(tile, tile.NameDraft);
		}

		private async void PersonNameTextBox_LostFocus(object sender, RoutedEventArgs e)
		{
			if (sender is TextBox { Tag: PeopleTileViewModel tile })
				await ViewModel.NamedAsync(tile, tile.NameDraft);
		}

		private async void PersonNameConfirmButton_Click(object sender, RoutedEventArgs e)
		{
			if (sender is Button { Tag: PeopleTileViewModel tile })
				await ViewModel.NamedAsync(tile, tile.NameDraft);
		}
	}
}
