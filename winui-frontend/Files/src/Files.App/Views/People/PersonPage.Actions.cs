// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Windows.System;

namespace Files.App.Views.People
{
	// Moving files, where they belong, and who a face is.
	public sealed partial class PersonPage
	{
		private IReadOnlyList<PersonFileViewModel> PickedFiles
			=> FilesGrid.SelectedItems.OfType<PersonFileViewModel>().ToList();

		private IReadOnlyList<PersonFaceViewModel> PickedFaces
			=> FacesGrid.SelectedItems.OfType<PersonFaceViewModel>().ToList();

		// ---- picking ---------------------------------------------------------------------

		private void FilesGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
		{
			var count = FilesGrid.SelectedItems.Count;
			FilesBar.Visibility = count > 0 ? Visibility.Visible : Visibility.Collapsed;
			FilesBarText.Text = Counts.Format(Loc("MediaMind_PeopleSelectedCount"), count);
			FilesHomeButton.IsEnabled = ViewModel.IsNamed;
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
			if (appInstance is not { } shell || await Utils.MediaMind.ViewerDelete.AskManyAsync(XamlRoot, paths) is not bool forGood)
				return;
			FilesGrid.SelectedItems.Clear();
			FacesGrid.SelectedItems.Clear();
			await ViewModel.DeleteAsync(paths, () => Utils.MediaMind.ViewerDelete.RunAsync(shell, paths, forGood));
		}

		private void FilesClear_Click(object sender, RoutedEventArgs e)
			=> FilesGrid.SelectedItems.Clear();

		private void FacesClear_Click(object sender, RoutedEventArgs e)
			=> FacesGrid.SelectedItems.Clear();

		private void FolderSelect_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is not PersonFolderGroup group)
				return;
			var picked = FilesGrid.SelectedItems.ToHashSet();
			// Pressed again with all of them picked, it lets go of them.
			var all = group.All(picked.Contains);
			foreach (var file in group)
				if (all)
					FilesGrid.SelectedItems.Remove(file);
				else if (!picked.Contains(file))
					FilesGrid.SelectedItems.Add(file);
		}

		private void FilesGrid_ContextRequested(UIElement sender, ContextRequestedEventArgs e)
		{
			// A right-click lands inside the tile, the menu key on the item around it.
			var at = e.OriginalSource as FrameworkElement;
			var file = at?.DataContext as PersonFileViewModel ?? (at as GridViewItem)?.Content as PersonFileViewModel;
			if (file is null)
				return;
			if (!FilesGrid.SelectedItems.Contains(file))
			{
				FilesGrid.SelectedItems.Clear();
				FilesGrid.SelectedItems.Add(file);
			}
			e.Handled = true;
			var menu = (MenuFlyout)Resources["FileMenu"];
			if (e.TryGetPosition(FilesGrid, out var point))
				menu.ShowAt(FilesGrid, new Microsoft.UI.Xaml.Controls.Primitives.FlyoutShowOptions { Position = point });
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
			if (TagOf(sender) is PersonGroupViewModel { WhereFolder: string folder } group)
				await MoveAsync(group.ToMove, folder);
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
			FilesGrid.SelectedItems.Clear();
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

		// ---- where pictures of a set of people go ---------------------------------------------------

		private void GroupRule_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is not PersonGroupViewModel group)
				return;
			var menu = new MenuFlyout();
			var listed = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
			void Add(string text, string to)
			{
				if (!listed.Add(to))
					return;
				var item = new RadioMenuFlyoutItem { Text = text, GroupName = "Where", IsChecked = group.Where == to };
				if (to != "stay")
					ToolTipService.SetToolTip(item, to);
				item.Click += async (_, _) => await ViewModel.SetWhereAsync(group, to, group.EveryTime);
				menu.Items.Add(item);
			}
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

			foreach (var shared in group.Group.Shared ?? [])
				Add(Counts.Format(Loc("MediaMind_PP_SharedIn"), PersonGroupViewModel.FolderName(shared.Path), shared.Group), shared.Path);
			foreach (var folder in group.Group.Folders)
				Add(Counts.Format(Loc("MediaMind_PP_FolderOf"), folder.Name), folder.Path);
			if (group.Group.Suggested is string suggested)
				Add(Counts.Format(Loc("MediaMind_PP_RuleTogether"), PersonGroupViewModel.FolderName(suggested)), suggested);
			if (group.WhereFolder is string now)
				Add(PersonGroupViewModel.FolderName(now), now);
			Choose(Loc("MediaMind_PP_RuleOther"), group.WhereFolder ?? group.Group.GroupDir ?? ViewModel.Home,
				folder => ViewModel.SetWhereAsync(group, folder, group.EveryTime));
			if (group.Group.GroupDir is string dir)
				Choose(Counts.Format(Loc("MediaMind_PP_AddShared"), PersonGroupViewModel.FolderName(dir)), dir,
					folder => ViewModel.AddSharedAsync(group, folder));
			menu.Items.Add(new MenuFlyoutSeparator());
			Add(Loc("MediaMind_PP_RuleStay"), "stay");
			menu.ShowAt((FrameworkElement)sender);
		}

		private async void GroupAsk_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PersonGroupViewModel { EveryTime: true } group)
				await ViewModel.SetWhereAsync(group, group.WhereFolder, false);
		}

		private async void GroupEvery_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PersonGroupViewModel { AskEachTime: true } group)
				await ViewModel.SetWhereAsync(group, group.Where, true);
		}

		private void GroupSee_Click(object sender, RoutedEventArgs e)
		{
			if (TagOf(sender) is PersonGroupViewModel { File1: PersonFileViewModel first } group)
				ViewModel.View(group.Files, first);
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
