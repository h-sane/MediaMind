// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Files.App.ViewModels.UserControls.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using System.Collections.Specialized;
using System.ComponentModel;

namespace Files.App.Views.MediaMind
{
	// The Suggestions page: rows on the left, the selected row's pictures in the middle (click to
	// pick, the corner button or a double-click opens one full height), and the answers for the
	// whole row, or for the pictures picked, on the right. The viewer is in SuggestionsView.Viewer.cs.
	public sealed partial class SuggestionsView : UserControl
	{
		private const string RemoveAskKey = "MediaMind.Suggestions.Remove.DontAsk";

		public SuggestionsViewModel ViewModel { get; }

		private SuggestionGroup? shownGroup;

		public SuggestionsView()
		{
			ViewModel = Ioc.Default.GetRequiredService<SuggestionsViewModel>();
			SuggestionsViewModel.UseDispatcher(DispatcherQueue);
			InitializeComponent();
			ViewerFaces.Model = fileFaces;
			fileFaces.Corrected += FileFace_Corrected;
			ViewModel.PropertyChanged += ViewModel_PropertyChanged;
			Loaded += (_, _) =>
			{
				ShowGroup(ViewModel.SelectedGroup);
				_ = ViewModel.RefreshAsync();
			};
			Unloaded += (_, _) => CloseViewer();
		}

		private void ViewModel_PropertyChanged(object? sender, PropertyChangedEventArgs e)
		{
			if (e.PropertyName == nameof(SuggestionsViewModel.SelectedGroup) && ViewModel.SelectedGroup != shownGroup)
				ShowGroup(ViewModel.SelectedGroup);
		}

		private void GroupList_SelectionChanged(object sender, SelectionChangedEventArgs e)
		{
			// A click on the selected row in a narrow window goes back to its pictures too.
			if (narrow && ViewModel.SelectedGroup is not null)
				ShowNarrowDetail(true);
		}

		private void GroupList_ContainerContentChanging(ListViewBase sender, ContainerContentChangingEventArgs args)
		{
			if (!args.InRecycleQueue && args.Item is SuggestionGroup group && group.Cover is { } cover)
				_ = cover.LoadThumbsAsync();
		}

		private void EntryGrid_ContainerContentChanging(ListViewBase sender, ContainerContentChangingEventArgs args)
		{
			if (!args.InRecycleQueue && args.Item is SuggestionEntry entry)
				_ = entry.LoadThumbsAsync();
		}

		// ---- The selected row ----

		private void ShowGroup(SuggestionGroup? group)
		{
			if (shownGroup is not null)
			{
				shownGroup.Entries.CollectionChanged -= Entries_CollectionChanged;
				shownGroup.PropertyChanged -= Group_PropertyChanged;
			}
			shownGroup = group;
			CloseViewer();
			if (group is null)
			{
				EntryGrid.ItemsSource = null;
				return;
			}
			group.Entries.CollectionChanged += Entries_CollectionChanged;
			group.PropertyChanged += Group_PropertyChanged;
			EntryGrid.ItemsSource = group.Entries;
			GroupTitleText.Text = group.Title;
			ToolTipService.SetToolTip(GroupTitleText, group.Title);

			var kind = group.Kind;
			CopyAnswers.Visibility = Show(kind == SuggestionKind.Copy);
			DupAnswers.Visibility = Show(kind == SuggestionKind.Duplicate);
			QuestionAnswers.Visibility = Show(kind == SuggestionKind.Question);
			UnknownAnswers.Visibility = Show(kind == SuggestionKind.Unknown);
			SameAnswers.Visibility = Show(kind == SuggestionKind.SamePerson);
			FiledAnswers.Visibility = Show(kind == SuggestionKind.Filed);
			GroupsAnswers.Visibility = Show(kind == SuggestionKind.GroupPictures);
			HomeAnswers.Visibility = Show(kind == SuggestionKind.NeedsHome);
			CheckAnswers.Visibility = Show(kind == SuggestionKind.Consistency);
			WrongAnswers.Visibility = Show(kind == SuggestionKind.WrongFolder);
			ReadyAnswers.Visibility = Show(kind == SuggestionKind.ReadyToMove);
			ToDoAnswers.Visibility = Show(kind == SuggestionKind.FolderToDo);
			DeletePicturesButton.Visibility = Show(CanDeletePictures(kind));
			OpenFiledFolderButton.Visibility = Show(group.Folder.Length > 0);
			PutBackButton.Visibility = Show(group.CanUndo);

			var hasPictures = kind is not (SuggestionKind.GroupPictures or SuggestionKind.NeedsHome or SuggestionKind.ReadyToMove
				or SuggestionKind.FolderToDo);
			EntryGrid.Visibility = Show(hasPictures);
			SelectionBar.Visibility = Show(hasPictures);
			NoPicturesPanel.Visibility = Show(!hasPictures);
			FullScreenButton.Visibility = Show(hasPictures);
			NoPicturesPerson.Visibility = Show(kind == SuggestionKind.NeedsHome);
			NoPicturesText.Text = kind switch
			{
				SuggestionKind.GroupPictures => F(Strings.MediaMindInbox_GroupText, group.Count, group.Folder),
				SuggestionKind.ReadyToMove => ReadyText(group),
				SuggestionKind.FolderToDo => ToDoText(group),
				_ => F(Strings.MediaMindInbox_HomeText, group.Count, group.PersonName),
			};

			AnswersPerson.Visibility = Show(kind == SuggestionKind.Question);
			AnswersPerson.ProfilePicture = null;
			AnswersPerson.DisplayName = group.PersonName;
			NoPicturesPerson.ProfilePicture = null;
			NoPicturesPerson.DisplayName = group.PersonName;
			if (kind is SuggestionKind.Question or SuggestionKind.NeedsHome)
				_ = LoadPersonAsync(group);

			UnknownNameBox.Text = string.Empty;
			closestFor = null;
			ShowRowClosest();
			UpdateLabels();
		}

		private async Task LoadPersonAsync(SuggestionGroup group)
		{
			var picture = await PersonPictureAsync(group);
			if (picture is null || shownGroup != group)
				return;
			AnswersPerson.ProfilePicture = picture;
			NoPicturesPerson.ProfilePicture = picture;
		}

		// The person's own face, from whichever folder has one (a person is one set across folders).
		private static async Task<Microsoft.UI.Xaml.Media.ImageSource?> PersonPictureAsync(SuggestionGroup group)
		{
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (engine.Api is null)
					return null;
				return await (await engine.Api.PeopleView.PersonThumbnailAsync(group.LibraryId, group.PersonId, 192)).ToBitmapAsync();
			}
			catch (Exception)
			{
				return null;
			}
		}

		private void Entries_CollectionChanged(object? sender, NotifyCollectionChangedEventArgs e)
			=> DispatcherQueue.TryEnqueue(() =>
			{
				ShowRowClosest();
				UpdateLabels();
				if (IsViewerOpen)
					ShowEntry(viewerIndex);
			});

		private void Group_PropertyChanged(object? sender, PropertyChangedEventArgs e)
		{
			if (e.PropertyName is nameof(SuggestionGroup.Detail) or nameof(SuggestionGroup.CanAct))
				DispatcherQueue.TryEnqueue(UpdateLabels);
		}

		private void EntryGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
		{
			ShowRowClosest();
			UpdateLabels();
		}

		private void SelectAll_Click(object sender, RoutedEventArgs e)
			=> EntryGrid.SelectAll();

		private void ClearSelection_Click(object sender, RoutedEventArgs e)
			=> EntryGrid.SelectedItems.Clear();

		// The pictures an answer is for: the ones picked, else the whole row.
		private IReadOnlyList<SuggestionEntry> Picked()
		{
			var picked = EntryGrid.SelectedItems.OfType<SuggestionEntry>().ToList();
			return picked.Count > 0 ? picked : shownGroup?.Entries.ToList() ?? [];
		}

		// Every button says how many pictures it is about, so nothing is answered by surprise.
		private void UpdateLabels()
		{
			if (shownGroup is not { } group)
				return;
			GroupDetailText.Text = group.Detail;
			var picked = EntryGrid.SelectedItems.Count;
			var n = picked > 0 ? picked : group.Entries.Count;
			var all = picked == 0 || picked == group.Entries.Count;
			ClearSelectionButton.Visibility = Show(picked > 0);
			SelectAllButton.Visibility = Show(picked < group.Entries.Count);

			AnswersTitle.Text = group.Kind switch
			{
				SuggestionKind.Copy => F(Strings.MediaMindSugg_CopyQuestion, group.Folder),
				SuggestionKind.Duplicate => T(Strings.MediaMindSugg_DuplicateQuestion),
				SuggestionKind.Question => group.Title,
				SuggestionKind.Unknown => T(Strings.MediaMindSugg_UnknownQuestion),
				SuggestionKind.SamePerson => T(Strings.MediaMindSugg_SameQuestion),
				SuggestionKind.Filed => group.Title,
				SuggestionKind.GroupPictures => T(Strings.MediaMindSugg_GroupQuestion),
				SuggestionKind.NeedsHome => F(Strings.MediaMindInbox_HomeTitle, group.PersonName),
				SuggestionKind.WrongFolder => F(Strings.MediaMindSugg_WrongQuestion, group.PersonName),
				SuggestionKind.ReadyToMove => F(Strings.MediaMindSugg_ReadyQuestion, group.PersonName),
				SuggestionKind.FolderToDo => F(Strings.MediaMindSugg_ToDoQuestion, group.Title),
				_ => F(Strings.MediaMindSugg_CheckQuestion, group.PersonName),
			};
			AnswersScope.Text = group.Entries.Count == 0 ? string.Empty
				: group.Entries.Count == 1 ? T(Strings.MediaMindSugg_ScopeOne)
				: all ? F(Strings.MediaMindSugg_ScopeAll, group.Entries.Count)
				: F(Strings.MediaMindSugg_ScopePicked, picked, group.Entries.Count);

			RemoveNewButton.Content = F(all ? Strings.MediaMindSugg_RemoveNewAll : Strings.MediaMindSugg_RemoveNewPicked, n);
			RemoveThereButton.Content = F(Strings.MediaMindSugg_RemoveThereN, n);
			DeleteBothButton.Content = F(Strings.MediaMindSugg_DeleteBothN, n);
			DeleteBothFlagsButton.Content = F(Strings.MediaMindSugg_DeleteBothN, n);
			DupRemoveNewButton.Content = RemoveNewButton.Content;
			DupRemoveThereButton.Content = RemoveThereButton.Content;
			KeepCopiesButton.Content = F(Strings.MediaMindSugg_KeepBoth, n);
			NotDuplicatesButton.Content = F(Strings.MediaMindSugg_NotDuplicates, n);
			YesButton.Content = F(Strings.MediaMindSugg_YesAll, n, group.PersonName);
			NoButton.Content = F(Strings.MediaMindSugg_NoAll, n, group.PersonName);
			NotThisOneButton.Content = F(Strings.MediaMindSugg_NotThisOne, picked);
			NotThisOneButton.IsEnabled = picked > 0 && group.CanAct;
			PutBackButton.Content = F(Strings.MediaMindSugg_PutBackButton, n);
			MoveOutButton.Content = F(Strings.MediaMindSugg_MoveOutN, n);
			KeepHereButton.Content = F(Strings.MediaMindSugg_KeepHereN, n);
			MoveRightButton.Content = MoveRightLabel(Picked());
			BelongsHereButton.Content = F(Strings.MediaMindSugg_WrongBelongsN, n);
			MoveEverywhereButton.Content = group.ReadyFolders.Count > 1
				? F(Strings.MediaMindSugg_ReadyMoveAll, group.Count, group.ReadyFolders.Count, WatchedFolders.FolderName(group.Folder))
				: F(Strings.MediaMindSugg_ReadyMoveOne, group.Count, WatchedFolders.FolderName(group.Folder));
			OpenReadyFolderButton.Content = F(Strings.MediaMindSugg_ReadyOpen, group.PersonName);
			DeletePicturesButton.Content = F(Strings.MediaMindSugg_DeletePicturesN, n);
			FullScreenButton.IsEnabled = group.Entries.Count > 0;
			LabelStudio();
			LabelClosest();
			if (group.Kind == SuggestionKind.ReadyToMove)
				NoPicturesText.Text = ReadyText(group);
			if (group.Kind == SuggestionKind.FolderToDo)
			{
				NoPicturesText.Text = ToDoText(group);
				OpenToDoTeachButton.Content = F(Strings.MediaMindSugg_ToDoOpenTeach, group.Title);
				OpenToDoTeachButton.Visibility = Show(group.ToMove + group.ToCheck > 0);
				OpenToDoDuplicatesButton.Content = F(Strings.MediaMindSugg_ToDoOpenDuplicates, group.Title);
				OpenToDoDuplicatesButton.Visibility = Show(group.Duplicates > 0);
			}
		}

		// "Still waiting in PRISM: 12 files to move, 3 files to check." and how the row ends.
		private static string ToDoText(SuggestionGroup group)
			=> F(Strings.MediaMindSugg_ToDoText, group.Title, group.ToDoSummary);

		// Each opens the folder's own page in a new tab, where every control already is; the row
		// stays here until the engine finds nothing left in the folder.
		private void OpenToDoTeach_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { Kind: SuggestionKind.FolderToDo } group)
				_ = SuggestionsNavigation.OpenAsync($"teach:{group.LibraryId}:{group.Under}");
		}

		private void OpenToDoDuplicates_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { Kind: SuggestionKind.FolderToDo } group)
				_ = SuggestionsNavigation.OpenAsync($"duplicates:{group.LibraryId}::{group.Under}");
		}

		// "12 pictures of Kestrel are ready to move into their folder:" and one line per folder.
		private static string ReadyText(SuggestionGroup group)
			=> F(Strings.MediaMindSugg_ReadyText, group.Count, group.PersonName, WatchedFolders.FolderName(group.Folder))
				+ "\n" + string.Join("\n", group.ReadyFolders.Select(f => F(Strings.MediaMindSugg_ReadyFolderLine, f.LibraryName, f.Ready)));

		// One click for every folder: the button says how many pictures and folders, so nothing
		// moves by surprise; each folder's move can be undone like any other.
		private void MoveEverywhere_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { Kind: SuggestionKind.ReadyToMove } group)
				_ = ViewModel.MoveEverywhereAsync(group);
		}

		// "Move 3 to Willow's folder" when they all go to one folder, else "Move 3 to their people's folders".
		private static string MoveRightLabel(IReadOnlyList<SuggestionEntry> entries)
		{
			var targets = entries.Where(e => e.MoveTo.Length > 0).Select(e => e.MoveTo).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
			return targets.Count == 1
				? F(Strings.MediaMindSugg_WrongMoveTo, entries.Count, WatchedFolders.FolderName(targets[0]))
				: F(Strings.MediaMindSugg_WrongMoveMany, entries.Count);
		}

		private void MoveRight_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.MoveMisplacedAsync(group, Picked());
		}

		private void BelongsHere_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.KeepMisplacedAsync(group, Picked());
		}

		// ---- Answers for the row or the picked pictures ----

		private void RemoveNew_Click(object sender, RoutedEventArgs e)
			=> _ = RemoveCopiesAsync(Picked(), "new");

		private void RemoveThere_Click(object sender, RoutedEventArgs e)
			=> _ = RemoveCopiesAsync(Picked(), "there");

		private void DeleteBoth_Click(object sender, RoutedEventArgs e)
			=> _ = RemoveCopiesAsync(Picked(), "both");

		// Asks first, naming every file that goes: the new copies, the ones already there, or both.
		// Duplicates the same way: "new" is the file found to look like one already there.
		private async Task RemoveCopiesAsync(IReadOnlyList<SuggestionEntry> entries, string side)
		{
			if (shownGroup is not { } group || entries.Count == 0)
				return;
			var paths = side switch
			{
				"there" => entries.Select(x => x.OtherPath).ToList(),
				"both" => entries.SelectMany(x => new[] { x.Path, x.OtherPath }).ToList(),
				_ => entries.Select(x => x.Path).ToList(),
			};
			if (await DeleteConfirmation.ConfirmRemoveManyAsync(XamlRoot, paths, RemoveAskKey) is not { } permanent)
				return;
			if (group.Kind == SuggestionKind.Duplicate)
				await ViewModel.RemoveFlagsAsync(group, entries, side, permanent);
			else
				await ViewModel.RemoveCopiesAsync(group, entries, side, permanent);
		}

		private void DeleteBothFlags_Click(object sender, RoutedEventArgs e)
			=> _ = RemoveCopiesAsync(Picked(), "both");

		private void KeepCopies_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.KeepCopiesAsync(group, Picked());
		}

		private async void OpenThere_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup?.Entries.FirstOrDefault() is { } entry)
				await MediaMindWindows.ShowFileInFolderAsync(entry.OtherPath);
		}

		private void NotDuplicates_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.NotDuplicatesAsync(group, Picked());
		}

		private void Yes_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.AnswerQuestionsAsync(group, Picked(), true);
		}

		private void No_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.AnswerQuestionsAsync(group, Picked(), false);
		}

		private void ElseBox_QuerySubmitted(AutoSuggestBox sender, AutoSuggestBoxQuerySubmittedEventArgs args)
		{
			var name = (args.ChosenSuggestion as string ?? sender.Text).Trim();
			ElseFlyout.Hide();
			sender.Text = string.Empty;
			if (name.Length > 0 && shownGroup is { } group)
				_ = ViewModel.AnswerQuestionsAsync(group, Picked(), false, name);
		}

		// Names from every folder that contain what was typed.
		private void NameBox_TextChanged(AutoSuggestBox sender, AutoSuggestBoxTextChangedEventArgs args)
		{
			if (args.Reason != AutoSuggestionBoxTextChangeReason.UserInput)
				return;
			var text = sender.Text.Trim();
			sender.ItemsSource = text.Length == 0
				? null
				: ViewModel.PersonNames.Where(n => n.Contains(text, StringComparison.CurrentCultureIgnoreCase)).Take(12).ToList();
		}

		private void UnknownNameBox_QuerySubmitted(AutoSuggestBox sender, AutoSuggestBoxQuerySubmittedEventArgs args)
		{
			var name = (args.ChosenSuggestion as string ?? sender.Text).Trim();
			if (name.Length == 0 || shownGroup is not { } group)
				return;
			sender.Text = string.Empty;
			_ = ViewModel.NameUnknownAsync(group, name);
		}

		private void NotThisOne_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group && EntryGrid.SelectedItems.Count > 0)
				_ = ViewModel.NotThisOneAsync(group, EntryGrid.SelectedItems.OfType<SuggestionEntry>().ToList());
		}

		private void NotToFollow_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.NotSomeoneToFollowAsync(group);
		}

		private void PutBack_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is not { } group)
				return;
			if (EntryGrid.SelectedItems.Count == 0 || EntryGrid.SelectedItems.Count == group.Entries.Count)
				_ = ViewModel.UndoFiledAsync(group);
			else
				_ = ViewModel.PutBackAsync(group, Picked());
		}

		private void OpenFiledFolder_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { Folder.Length: > 0 } group)
				_ = SuggestionsNavigation.OpenAsync(group.Folder);
		}

		private void DoneFiled_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.DoneFiledAsync(group);
		}

		private void OpenGroups_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = SuggestionsNavigation.OpenAsync($"teach:{group.LibraryId}:");
		}

		private void ChooseHome_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group && FolderPicker.Pick(out var folder))
				_ = ViewModel.SetHomeFolderAsync(group, folder);
		}

		private void NotNowHome_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.NotNowHomeAsync(group);
		}

		private void MoveOut_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				_ = ViewModel.MoveOutAsync(group, Picked());
		}

		private void KeepHere_Click(object sender, RoutedEventArgs e)
		{
			if (shownGroup is { } group)
				ViewModel.KeepHere(group, Picked());
		}

		private void Retry_Click(object sender, RoutedEventArgs e)
			=> _ = ViewModel.RefreshAsync();

		private void WatchFolder_Click(object sender, RoutedEventArgs e)
			=> _ = ViewModel.WatchFolderAsync();

		// ---- Narrow window: the rows and a row's pictures take turns ----

		private const double NarrowWidth = 900;
		private bool narrow;

		private void Root_SizeChanged(object sender, SizeChangedEventArgs e)
		{
			var width = e.NewSize.Width;
			answersWidth = width < 1200 ? 260 : 300;
			ViewerAnswersColumn.Width = new GridLength(answersWidth);
			if (fullScreen)
				return;
			narrow = width < NarrowWidth;
			ShowNarrowDetail(narrow && ViewModel.SelectedGroup is not null && !showingList);
		}

		private bool showingList;
		private double answersWidth = 300;

		private void BackToList_Click(object sender, RoutedEventArgs e)
		{
			showingList = true;
			CloseViewer();
			ShowNarrowDetail(false);
		}

		// Narrow: the row's pictures and answers (detail) or the rows. Wide: all three columns.
		private void ShowNarrowDetail(bool detail)
		{
			if (!narrow)
			{
				ListColumn.Width = new GridLength(300);
				MiddleColumn.Width = new GridLength(1, GridUnitType.Star);
				AnswersColumn.Width = new GridLength(answersWidth);
				GroupList.Visibility = Visibility.Visible;
				MiddlePanel.Visibility = Visibility.Visible;
				AnswersScroller.Visibility = Visibility.Visible;
				BackToListButton.Visibility = Visibility.Collapsed;
				return;
			}
			showingList = !detail;
			ListColumn.Width = detail ? new GridLength(0) : new GridLength(1, GridUnitType.Star);
			GroupList.Visibility = Show(!detail);
			MiddlePanel.Visibility = Show(detail);
			AnswersScroller.Visibility = Show(detail);
			BackToListButton.Visibility = Show(detail);
			MiddleColumn.Width = detail ? new GridLength(1, GridUnitType.Star) : new GridLength(0);
			AnswersColumn.Width = new GridLength(detail ? answersWidth : 0);
		}

		private static Visibility Show(bool visible)
			=> visible ? Visibility.Visible : Visibility.Collapsed;

		private static string T(string key)
			=> key.GetLocalizedResource();

		private static string F(string key, params object?[] args)
			=> Counts.Format(key.GetLocalizedResource(), args);
	}
}
