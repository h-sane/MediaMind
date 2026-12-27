// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Data;
using Microsoft.UI.Xaml.Input;
using Windows.System;

namespace Files.App.Views.People
{
	// Moving files, where they belong, and who a face is.
	public sealed partial class PersonPage
	{
		private IReadOnlyList<PersonFileViewModel> PickedFiles
			=> FileList.SelectedItems.OfType<PersonFileViewModel>().ToList();

		// The files on screen: Group pictures has a grid of its own.
		private GridView FileList => ViewModel.Tab == PersonPageViewModel.GroupsTab ? GroupGrid : FilesGrid;

		private IReadOnlyList<PersonFaceViewModel> PickedFaces
			=> FacesGrid.SelectedItems.OfType<PersonFaceViewModel>().ToList();

		// ---- picking ---------------------------------------------------------------------

		private void FilesGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
			=> ShowPicked();

		private void ShowPicked()
		{
			if (ViewModel is null)
				return;
			var count = ViewModel.Tab == PersonPageViewModel.FacesTab ? 0 : FileList.SelectedItems.Count;
			FilesBar.Visibility = count > 0 ? Visibility.Visible : Visibility.Collapsed;
			FilesBarText.Text = Counts.Format(Loc("MediaMind_PeopleSelectedCount"), count);
			FilesHomeButton.IsEnabled = ViewModel.IsNamed;

			ShowPicked(GroupSelectAllButton, GroupMoveButton, GroupGrid.SelectedItems.Count, ViewModel.GroupFolders.Sum(g => g.Count));
			ShowPicked(FileSelectAllButton, FileMoveButton, FilesGrid.SelectedItems.Count, ViewModel.FileGroups.Sum(g => g.Count));
		}

		private static void ShowPicked(Button all, Button move, int picked, int shown)
		{
			move.IsEnabled = picked > 0;
			move.Content = picked > 0 ? Counts.Format(Loc("MediaMind_PP_MoveN"), picked) : Loc("MediaMind_PP_Move");
			all.IsEnabled = shown > 0;
			all.Content = picked > 0 && picked == shown ? Loc("MediaMind_PeopleClearSelected") : Counts.Format(Loc("MediaMind_PP_GroupSelectAll"), shown);
		}

		// ---- the part of Files on screen: what to do with it --------------------------------

		private async void FileNext_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.FileGroups.FirstOrDefault()?.FirstOrDefault() is not PersonFileViewModel first)
				return;
			switch (ViewModel.FileFilter)
			{
				case "check":
					ViewModel.View(first);
					break;
				case "group":
					TabBar.SelectedItem = GroupsTabItem;
					break;
				case "copy":
					await OpenDuplicatesAsync(System.IO.Path.GetDirectoryName(first.Path) ?? string.Empty);
					break;
			}
		}

		private void FileSelectAll_Click(object sender, RoutedEventArgs e)
			=> SelectAllOrNone(FilesGrid);

		private void FileDest_Click(object sender, RoutedEventArgs e)
			=> ShowFileDestinations();

		private void ShowFileDestinations()
		{
			var menu = new MenuFlyout();
			if (ViewModel.Home is string home)
			{
				var own = new RadioMenuFlyoutItem
				{
					Text = Counts.Format(Loc("MediaMind_PP_FolderOf"), ViewModel.Name),
					GroupName = "FileWhere",
					IsChecked = string.Equals(home, ViewModel.FileDest, StringComparison.OrdinalIgnoreCase),
				};
				ToolTipService.SetToolTip(own, MediaMindPaths.OnMappedDrive(home));
				own.Click += (_, _) => ViewModel.ChooseFileDest(null);
				menu.Items.Add(own);
			}
			else
			{
				var choose = new MenuFlyoutItem { Text = Loc("MediaMind_PP_TheirFolder") + "…" };
				choose.Click += (_, _) => ShowHomeMenu(FileDestButton);
				menu.Items.Add(choose);
			}
			var other = new MenuFlyoutItem { Text = Loc("MediaMind_PP_RuleOther") };
			other.Click += (_, _) =>
			{
				if (FolderPicker.Pick(out var folder, ViewModel.FileDest, true))
					ViewModel.ChooseFileDest(folder);
			};
			menu.Items.Add(other);
			menu.ShowAt(FileDestButton);
		}

		private async void FileMove_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.FileDest is string folder)
				await MoveAsync(PickedFiles, folder == ViewModel.Home ? null : folder);
			else
				ShowFileDestinations();
		}

		private static void LetGo(GridView grid)
		{
			if (grid.SelectedItems.Count > 0 && grid.Items.Count > 0)
				grid.DeselectRange(new ItemIndexRange(0, (uint)grid.Items.Count));
		}

		private void FacesGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
		{
			var picked = PickedFaces;
			FacesBar.Visibility = picked.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
			FacesBarText.Text = Counts.Format(Loc("MediaMind_PeopleSelectedCount"), picked.Count);
			FacesYesButton.IsEnabled = picked.Any(f => f.Section is PersonFaceViewModel.Filed or PersonFaceViewModel.Question);
			FacesLeaveOutButton.IsEnabled = picked.Any(f => f.Section == PersonFaceViewModel.Learns);
		}

		private async void FilesDelete_Click(object sender, RoutedEventArgs e)
			=> await DeletePickedAsync(PickedFiles.Select(f => f.Path).ToList());

		private async void FacesDelete_Click(object sender, RoutedEventArgs e)
			=> await DeletePickedAsync(PickedFaces.Select(f => f.Face.Path).OfType<string>().ToList());

		private async Task DeletePickedAsync(IReadOnlyList<string> paths)
		{
			if (appInstance is null || await Utils.MediaMind.ViewerDelete.DeleteManyAsync(appInstance, XamlRoot, paths) is not { } done)
				return;
			LetGo(FileList);
			FacesGrid.SelectedItems.Clear();
			ViewModel.Tell(Utils.MediaMind.ViewerDelete.Describe(done));
			ViewModel.TakeOut(await Task.Run(() => paths.Where(p => !SystemIO.File.Exists(p)).ToList()));
			await ViewModel.LoadAsync();
		}

		private void FilesClear_Click(object sender, RoutedEventArgs e)
			=> LetGo(FileList);

		private void FacesClear_Click(object sender, RoutedEventArgs e)
			=> FacesGrid.SelectedItems.Clear();

		private void FolderSelect_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is not PersonFolderGroup group)
				return;
			// As a range: one by one, a folder of thousands would tell the page of each.
			var before = (ViewModel.Tab == PersonPageViewModel.GroupsTab ? ViewModel.GroupFolders : ViewModel.FileGroups).TakeWhile(g => g != group).Sum(g => g.Count);
			var range = new ItemIndexRange(before, (uint)group.Count);
			// Pressed again with all of them picked, it lets go of them.
			var picked = FileList.SelectedItems.ToHashSet();
			if (group.All(picked.Contains))
				FileList.DeselectRange(range);
			else
				FileList.SelectRange(range);
		}

		private void FilesGrid_ContextRequested(UIElement sender, ContextRequestedEventArgs e)
		{
			// A right-click lands inside the tile, the menu key on the item around it.
			var at = e.OriginalSource as FrameworkElement;
			var file = at?.DataContext as PersonFileViewModel ?? (at as GridViewItem)?.Content as PersonFileViewModel;
			if (file is null)
				return;
			var grid = (GridView)sender;
			if (!grid.SelectedItems.Contains(file))
			{
				// Where a click adds to what is picked, so does this: hundreds may be picked by now.
				if (grid.SelectionMode != ListViewSelectionMode.Multiple)
					grid.SelectedItems.Clear();
				grid.SelectedItems.Add(file);
			}
			e.Handled = true;
			var menu = (MenuFlyout)Resources["FileMenu"];
			if (e.TryGetPosition(grid, out var point))
				menu.ShowAt(grid, new Microsoft.UI.Xaml.Controls.Primitives.FlyoutShowOptions { Position = point });
			else
				menu.ShowAt(at);
		}

		private void FilesGrid_DoubleTapped(object sender, DoubleTappedRoutedEventArgs e)
		{
			if ((e.OriginalSource as FrameworkElement)?.DataContext is PersonFileViewModel file)
				ViewModel.View(file);
		}

		private void FacesGrid_DoubleTapped(object sender, DoubleTappedRoutedEventArgs e)
		{
			if ((e.OriginalSource as FrameworkElement)?.DataContext is PersonFaceViewModel face)
				ViewModel.View(face);
		}

		private void FacesSee_Click(object sender, RoutedEventArgs e)
		{
			if (PickedFaces.FirstOrDefault() is PersonFaceViewModel face)
				ViewModel.View(face);
		}

		// ---- moving --------------------------------------------------------------------------

		private async void MoveReady_Click(object sender, RoutedEventArgs e)
			=> await MoveAsync(ViewModel.ReadyFiles, null);

		private async void FolderMove_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PersonFolderGroup group)
				await MoveAsync(group.Where(f => f.Why == "ready").ToList(), null);
		}

		private async void FilesHome_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Home is null)
				ShowHomeMenu(FilesHomeButton);
			else
				await MoveAsync(PickedFiles, null);
		}

		private async void FilesMove_Click(object sender, RoutedEventArgs e)
		{
			var files = PickedFiles;
			if (files.Count > 0 && FolderPicker.Pick(out var folder, ViewModel.Home))
				await MoveAsync(files, folder);
		}

		private async void GroupMove_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.GroupDest is string folder)
				await MoveAsync(PickedFiles, folder);
			else
				ShowGroupDestinations();
		}

		// Planning takes seconds on a network drive; Move pressed again meanwhile does nothing.
		private bool askingToMove;

		// What would happen, then the move itself. to null: their own folder.
		private async Task MoveAsync(IReadOnlyList<PersonFileViewModel> files, string? to)
		{
			if (files.Count == 0 || askingToMove)
				return;
			PersonFilesMovePlan? plan;
			askingToMove = true;
			try
			{
				plan = await AskToMoveAsync(files, to);
			}
			finally
			{
				askingToMove = false;
			}
			if (plan is null)
				return;
			LetGo(FileList);
			await ViewModel.MoveAsync(files, to, plan);
		}

		// The plan the user agreed to, or null.
		private async Task<PersonFilesMovePlan?> AskToMoveAsync(IReadOnlyList<PersonFileViewModel> files, string? to)
		{
			if (await ViewModel.PlanMoveAsync(files, to) is not PersonFilesMovePlan plan)
				return null;
			var name = System.IO.Path.GetFileName(plan.Dest.TrimEnd('\\', '/'));
			if (plan.Moves == 0)
			{
				ViewModel.Tell(Counts.Format(Loc("MediaMind_PP_AllThere"), name));
				return null;
			}
			var lines = new List<string> { MediaMindPaths.OnMappedDrive(plan.Dest) };
			if (plan.AlreadyThere > 0)
				lines.Add(Counts.Format(Loc("MediaMind_PP_PlanThere"), plan.AlreadyThere));
			if (plan.Group > 0)
				lines.Add(Counts.Format(Loc("MediaMind_PP_PlanGroup"), plan.Group, string.Join(", ", plan.With)));
			foreach (var owner in plan.Leaving)
				lines.Add(Counts.Format(Loc("MediaMind_PP_PlanLeaving"), owner.Value, owner.Key));
			if (plan.Missing > 0)
				lines.Add(Counts.Format(Loc("MediaMind_PP_PlanMissing"), plan.Missing));
			lines.Add(Loc("MediaMind_PP_PlanSafe"));
			return await ConfirmAsync(Counts.Format(Loc("MediaMind_PP_PlanTitle"), plan.Moves, name), lines, Loc("MediaMind_PP_Move")) ? plan : null;
		}

		private async Task<bool> ConfirmAsync(string title, IEnumerable<string> lines, string yes)
		{
			var text = new StackPanel { Spacing = 8, MaxWidth = 460 };
			foreach (var line in lines)
				text.Children.Add(new TextBlock { Text = line, TextWrapping = TextWrapping.Wrap });
			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = title,
				Content = text,
				PrimaryButtonText = yes,
				CloseButtonText = Loc("Cancel"),
				DefaultButton = ContentDialogButton.Primary,
			};
			return await dialog.ShowOrSkipAsync() == ContentDialogResult.Primary;
		}

		// ---- their folder ------------------------------------------------------------------------

		private void Home_Click(object sender, RoutedEventArgs e)
			=> ShowHomeMenu((FrameworkElement)sender);

		private async void HomeOpen_Click(object sender, RoutedEventArgs e)
		{
			if (ViewModel.Home is string home)
				await OpenFolderAsync(home);
		}

		// The folders most of their files are in already, any other, or a new one named after them.
		private void ShowHomeMenu(FrameworkElement at)
		{
			var menu = new MenuFlyout();
			void Add(string text, Func<Task> action, string? tip = null)
			{
				var item = new MenuFlyoutItem { Text = text };
				if (tip is not null)
					ToolTipService.SetToolTip(item, tip);
				item.Click += async (_, _) => await action();
				menu.Items.Add(item);
			}

			foreach (var place in ViewModel.HomeSuggestions)
				Add(Counts.Format(Loc("MediaMind_PP_HomeUse"), place.Name, place.CountText), () => ViewModel.SetHomeAsync(place.Path), place.Path);
			if (menu.Items.Count > 0)
				menu.Items.Add(new MenuFlyoutSeparator());
			var near = ViewModel.Home ?? ViewModel.Places.FirstOrDefault()?.Path;
			Add(Loc("MediaMind_PP_HomePick"), async () =>
			{
				if (FolderPicker.Pick(out var folder, near, true))
					await ViewModel.SetHomeAsync(folder);
			});
			Add(Counts.Format(Loc("MediaMind_PP_HomeNew"), ViewModel.Name), async () =>
			{
				if (FolderPicker.Pick(out var parent, near is null ? null : System.IO.Path.GetDirectoryName(near), true))
					await ViewModel.SetHomeAsync(System.IO.Path.Combine(parent, FolderNameOf(ViewModel.Name)), true);
			});
			if (ViewModel.Home is string home)
			{
				menu.Items.Add(new MenuFlyoutSeparator());
				Add(Loc("MediaMind_PersonOpenHome"), () => OpenFolderAsync(home));
				Add(Loc("MediaMind_PP_HomeNone"), () => ViewModel.SetHomeAsync(null));
			}
			menu.ShowAt(at);
		}

		private static string FolderNameOf(string name)
			=> new string(name.Select(c => System.IO.Path.GetInvalidFileNameChars().Contains(c) ? '_' : c).ToArray()).Trim();

		// ---- group pictures: who with, and where to ------------------------------------------------

		private void GroupsList_SelectionChanged(object sender, SelectionChangedEventArgs e)
		{
			if (GroupsList.SelectedItem is PersonGroupViewModel group)
				ViewModel.PickedGroup = group;
		}

		private void GroupChip_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is FilterChipViewModel chip)
				ViewModel.GroupFilter = chip.Key;
			KeepOn(sender);
		}

		private void GroupSelectAll_Click(object sender, RoutedEventArgs e)
			=> SelectAllOrNone(GroupGrid);

		private static void SelectAllOrNone(GridView grid)
		{
			if (grid.SelectedItems.Count == grid.Items.Count)
				LetGo(grid);
			else
				grid.SelectAll();
		}

		private void GroupDest_Click(object sender, RoutedEventArgs e)
			=> ShowGroupDestinations();

		private void ShowGroupDestinations()
		{
			if (ViewModel.PickedGroup is not PersonGroupViewModel group)
				return;
			var menu = new MenuFlyout();
			void Choose(string text, string? start, Func<string, Task> chosen)
			{
				var item = new MenuFlyoutItem { Text = text };
				item.Click += async (_, _) =>
				{
					if (FolderPicker.Pick(out var folder, start, true))
						await chosen(folder);
				};
				menu.Items.Add(item);
			}

			foreach (var (text, path) in ViewModel.GroupDestinations())
			{
				var item = new RadioMenuFlyoutItem { Text = text, GroupName = "Where", IsChecked = string.Equals(path, ViewModel.GroupDest, StringComparison.OrdinalIgnoreCase) };
				ToolTipService.SetToolTip(item, MediaMindPaths.OnMappedDrive(path));
				item.Click += async (_, _) => await ViewModel.ChooseGroupDestAsync(path);
				menu.Items.Add(item);
			}
			if (menu.Items.Count > 0)
				menu.Items.Add(new MenuFlyoutSeparator());
			Choose(Loc("MediaMind_PP_RuleOther"), ViewModel.GroupDest ?? group.Group?.GroupDir ?? ViewModel.Home, ViewModel.ChooseGroupDestAsync);
			if (group.Group?.GroupDir is string dir)
				Choose(Counts.Format(Loc("MediaMind_PP_AddShared"), PersonGroupViewModel.FolderName(dir)), dir, folder => ViewModel.AddSharedAsync(dir, folder));
			if (group.Group is not null)
			{
				menu.Items.Add(new MenuFlyoutSeparator());
				var stay = new RadioMenuFlyoutItem { Text = Loc("MediaMind_PP_RuleStay"), GroupName = "Where", IsChecked = group.Stays && ViewModel.GroupDest is null };
				stay.Click += async (_, _) => await ViewModel.LeaveGroupAsync();
				menu.Items.Add(stay);
			}
			menu.ShowAt(GroupDestButton);
		}

		private async void GroupEvery_Click(object sender, RoutedEventArgs e)
		{
			await ViewModel.SetGroupEveryAsync(GroupEveryBox.IsChecked == true);
			// A click unticks it by itself; what is saved decides.
			GroupEveryBox.IsChecked = ViewModel.GroupEvery;
		}

		// ---- files: open, not them, zip ----------------------------------------------------------------

		private void FilesSee_Click(object sender, RoutedEventArgs e)
		{
			if (PickedFiles.FirstOrDefault() is PersonFileViewModel file)
				ViewModel.View(file);
		}

		private async void FilesOpen_Click(object sender, RoutedEventArgs e)
		{
			if (PickedFiles.FirstOrDefault() is PersonFileViewModel file)
				await OpenFileAsync(file.Path);
		}

		private async void FilesOpenFolder_Click(object sender, RoutedEventArgs e)
		{
			if (System.IO.Path.GetDirectoryName(PickedFiles.FirstOrDefault()?.Path) is string folder)
				await OpenFolderAsync(folder);
		}

		private async void FolderOpen_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is string path)
				await OpenFolderAsync(path);
		}

		private async Task OpenFileAsync(string path)
		{
			try
			{
				await Launcher.LaunchFileAsync(await MediaMindPaths.FileAsync(path));
			}
			// The drive may be away, or the file moved since it was read.
			catch (Exception)
			{
				ViewModel.Tell(Loc("MediaMind_PP_CantShow"));
			}
		}

		private async void FilesNotThem_Click(object sender, RoutedEventArgs e)
			=> await FilesAreAsync(null);

		private async void FilesSomeone_Click(object sender, RoutedEventArgs e)
		{
			if (PickedFiles.Count > 0 && await AskNameAsync(Loc("MediaMind_PP_WhoTitle"), null, Loc("Save")) is string name)
				await FilesAreAsync(name);
		}

		private async Task FilesAreAsync(string? name)
		{
			var files = PickedFiles;
			if (files.Count == 0)
				return;
			FilesGrid.SelectedItems.Clear();
			await ViewModel.NotThemInAsync(files, name);
		}

		private async void FilesZip_Click(object sender, RoutedEventArgs e)
		{
			var files = PickedFiles;
			if (files.Count > 0 && FolderPicker.Pick(out var folder))
				await ViewModel.ExportAsync(folder, files);
		}

		private async void Export_Click(object sender, RoutedEventArgs e)
		{
			if (FolderPicker.Pick(out var folder))
				await ViewModel.ExportAsync(folder, null);
		}

		// ---- faces ------------------------------------------------------------------------------------------

		private async void FaceFirst_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PersonFaceViewModel face)
				await ViewModel.AnswerAsync([face], face.FirstAnswer);
		}

		private async void FaceNo_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PersonFaceViewModel face)
				await ViewModel.AnswerAsync([face], "no");
		}

		private async void FacesYes_Click(object sender, RoutedEventArgs e)
			=> await FacesAreAsync(PickedFaces.Where(f => f.Section is PersonFaceViewModel.Filed or PersonFaceViewModel.Question).ToList(), "yes");

		private async void FacesNo_Click(object sender, RoutedEventArgs e)
			=> await FacesAreAsync(PickedFaces, "no");

		private async void FacesLeaveOut_Click(object sender, RoutedEventArgs e)
			=> await FacesAreAsync(PickedFaces.Where(f => f.Section == PersonFaceViewModel.Learns).ToList(), "leave_out");

		private async void FacesSomeone_Click(object sender, RoutedEventArgs e)
		{
			var faces = PickedFaces;
			if (faces.Count > 0 && await AskNameAsync(Loc("MediaMind_PP_WhoTitle"), null, Loc("Save")) is string name)
				await FacesAreAsync(faces, "someone", name);
		}

		private async Task FacesAreAsync(IReadOnlyList<PersonFaceViewModel> faces, string say, string? name = null)
		{
			FacesGrid.SelectedItems.Clear();
			await ViewModel.AnswerAsync(faces, say, name);
		}

		private async void Recheck_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.RecheckAsync();

		// ---- the person as a whole ------------------------------------------------------------------------------

		private async void Pin_Click(object sender, RoutedEventArgs e)
			=> await ViewModel.TogglePinAsync();

		private async void SameAs_Click(object sender, RoutedEventArgs e)
		{
			if (await AskNameAsync(Counts.Format(Loc("MediaMind_PP_SameAsTitle"), ViewModel.ShownName), Loc("MediaMind_PP_SameAsAbout"), Loc("MediaMind_PeopleMerge")) is string name)
				await ViewModel.SameAsAsync(name);
		}

		private async void Remove_Click(object sender, RoutedEventArgs e)
		{
			if (await ConfirmAsync(Counts.Format(Loc("MediaMind_PP_RemoveTitle"), ViewModel.ShownName), [Loc("MediaMind_PeopleRemoveTip")], Loc("MediaMind_PeopleRemove")))
				await ViewModel.RemoveAsync();
		}

		private async Task<string?> AskNameAsync(string title, string? about, string yes)
		{
			var names = await ViewModel.NamesAsync();
			var box = new AutoSuggestBox { PlaceholderText = Loc("MediaMind_PersonNamePlaceholder"), MinWidth = 320 };
			var content = new StackPanel { Spacing = 12, MaxWidth = 420 };
			if (about is not null)
				content.Children.Add(new TextBlock { Text = about, TextWrapping = TextWrapping.Wrap });
			content.Children.Add(box);
			var dialog = new ContentDialog
			{
				XamlRoot = XamlRoot,
				Title = title,
				Content = content,
				PrimaryButtonText = yes,
				CloseButtonText = Loc("Cancel"),
				DefaultButton = ContentDialogButton.Primary,
				IsPrimaryButtonEnabled = false,
			};
			box.TextChanged += (_, args) =>
			{
				var typed = box.Text.Trim();
				dialog.IsPrimaryButtonEnabled = typed.Length > 0;
				if (args.Reason == AutoSuggestionBoxTextChangeReason.UserInput)
					box.ItemsSource = typed.Length == 0 ? null : names.Where(n => n.Contains(typed, StringComparison.CurrentCultureIgnoreCase)).Take(8).ToList();
			};
			return await dialog.ShowOrSkipAsync() == ContentDialogResult.Primary && box.Text.Trim() is { Length: > 0 } name ? name : null;
		}
	}
}
