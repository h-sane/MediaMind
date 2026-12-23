// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.Views.MediaMind
{
	public sealed partial class FolderChoicesView : UserControl
	{
		private const double RowHeight = 48;

		private readonly bool watching;
		private readonly double maxListHeight;
		private string folderName = string.Empty;
		private List<FolderChoiceItem> all = [];
		private IReadOnlyList<FolderLevel> levels = [];

		// The "all" box is being brought up to date with the rows: not a choice of the user's.
		private bool isShowingAll;

		// `watching`: a folder can also be left out of the watch, and nothing else about it change.
		public FolderChoicesView(bool watching, double windowHeight)
		{
			InitializeComponent();
			this.watching = watching;
			maxListHeight = Math.Clamp(windowHeight - 520, 3 * RowHeight, 8 * RowHeight) + 8;
		}

		public void ShowWaiting(string text)
		{
			WaitingText.Text = text;
			WaitingPanel.Visibility = Visibility.Visible;
			ErrorBar.IsOpen = false;
			EnableChoices(false);
		}

		public void ShowError(string message)
		{
			WaitingPanel.Visibility = Visibility.Collapsed;
			ErrorBar.Message = message;
			ErrorBar.IsOpen = true;
			EnableChoices(true);
		}

		private void EnableChoices(bool on)
			=> SearchBox.IsEnabled = AllBox.IsEnabled = FolderList.IsEnabled = OnePanel.IsEnabled = on;

		// A single question or result, without a list.
		public void ShowText(string text)
		{
			WaitingPanel.Visibility = ChoicesPanel.Visibility = OnePanel.Visibility = Visibility.Collapsed;
			ErrorBar.IsOpen = false;
			IntroText.Text = text;
			IntroText.Visibility = text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
		}

		// One answer for the folders right-clicked. `duplicatesOnlyAbove`: the folder holding them is
		// kept for duplicates only, so no faces are looked for in them either.
		public void ShowOne(FolderLevel level, string? duplicatesOnlyAbove)
		{
			ShowText(string.Empty);
			if (duplicatesOnlyAbove is not null)
			{
				OneFull.IsEnabled = false;
				OneFullText.Text = string.Format(Strings.MediaMind_FolderLevelFullNotHere.GetLocalizedResource(), duplicatesOnlyAbove);
			}
			OnePanel.SelectedItem = level switch
			{
				FolderLevel.Full => OneFull,
				FolderLevel.DuplicatesOnly => OneDuplicates,
				_ => OneIgnore,
			};
			EnableChoices(true);
			OnePanel.Visibility = Visibility.Visible;
		}

		public FolderLevel One
			=> OnePanel.SelectedItem == OneFull ? FolderLevel.Full
				: OnePanel.SelectedItem == OneDuplicates ? FolderLevel.DuplicatesOnly
				: FolderLevel.Ignored;

		public void Fill(FolderChoices choices)
		{
			folderName = choices.Name;
			var intro = (watching ? Strings.MediaMind_FolderChoicesWatchIntro : Strings.MediaMind_FolderChoicesScanIntro).GetLocalizedResource();
			if (choices.DuplicatesOnlyBy is { } above)
				intro += " " + string.Format(Strings.MediaMind_FolderIsDuplicatesOnlyNote.GetLocalizedResource(), WatchedFolders.FolderName(above));
			else if (choices.Watched && !choices.WatchedForFaces && watching)
				intro += " " + string.Format(Strings.MediaMind_FolderChoicesFacesOff.GetLocalizedResource(), folderName);
			ShowText(intro);

			levels = new[] { FolderLevel.Full, FolderLevel.DuplicatesOnly, FolderLevel.NotWatched, FolderLevel.Ignored }
				.Where(l => (l != FolderLevel.Full || choices.DuplicatesOnlyBy is null) && (l != FolderLevel.NotWatched || watching)).ToList();
			var options = levels.Select(LevelText).ToList();
			AllBox.ItemsSource = options;
			all = choices.Folders.Select(f => new FolderChoiceItem(f, levels, options)).ToList();
			foreach (var item in all)
				item.PropertyChanged += (_, _) => UpdateTotals();
			SearchBox.Visibility = all.Count > 8 ? Visibility.Visible : Visibility.Collapsed;
			// Fixed, so searching doesn't make the window jump.
			FolderList.Height = Math.Min(all.Count * RowHeight + 8, maxListHeight);
			EnableChoices(true);
			ChoicesPanel.Visibility = Visibility.Visible;
			ShowMatching();
		}

		private static string LevelText(FolderLevel level)
			=> (level switch
			{
				FolderLevel.Full => Strings.MediaMind_FolderLevelFull,
				FolderLevel.DuplicatesOnly => Strings.MediaMind_FolderLevelDuplicates,
				FolderLevel.NotWatched => Strings.MediaMind_FolderLevelNotWatched,
				_ => Strings.MediaMind_FolderLevelIgnore,
			}).GetLocalizedResource();

		private List<FolderChoiceItem> Matching()
			=> all.Where(i => i.Name.Contains(SearchBox.Text.Trim(), StringComparison.CurrentCultureIgnoreCase)).ToList();

		private void ShowMatching()
		{
			var shown = Matching();
			FolderList.ItemsSource = new ObservableCollection<FolderChoiceItem>(shown);
			AllText.Text = shown.Count == all.Count
				? Strings.MediaMind_FolderChoicesAll.GetLocalizedResource()
				: Counts.Format(Strings.MediaMind_FolderChoicesFound.GetLocalizedResource(), shown.Count);
			UpdateTotals();
		}

		private void SearchBox_TextChanged(object sender, TextChangedEventArgs e)
			=> ShowMatching();

		// Sets what the search shows.
		private void AllBox_SelectionChanged(object sender, SelectionChangedEventArgs e)
		{
			if (isShowingAll || AllBox.SelectedIndex < 0)
				return;
			var picked = AllBox.SelectedIndex;
			foreach (var item in Matching())
				item.Selected = picked;
			UpdateTotals();
		}

		private void UpdateTotals()
		{
			var picked = Matching().Select(i => i.Selected).Distinct().Take(2).ToList();
			isShowingAll = true;
			AllBox.SelectedIndex = picked.Count == 1 ? picked[0] : -1;
			isShowingAll = false;

			var effects = new List<string>();
			foreach (var (level, text) in new[]
			{
				(FolderLevel.Full, Strings.MediaMind_FolderChoicesWillFull),
				(FolderLevel.DuplicatesOnly, Strings.MediaMind_FolderChoicesWillDuplicates),
				(FolderLevel.NotWatched, Strings.MediaMind_FolderChoicesWillUnwatch),
				(FolderLevel.Ignored, Strings.MediaMind_FolderChoicesWillIgnore),
			})
				if (all.Count(i => i.Level == level && i.Level != i.Was) is var n && n > 0)
					effects.Add(Counts.Format(text.GetLocalizedResource(), n));
			effects.Add(string.Format(Strings.MediaMind_FolderChoicesLoose.GetLocalizedResource(), folderName));
			EffectText.Text = string.Join(" ", effects);
		}

		public FolderChoicesBody Changes(string path)
		{
			var changed = all.Where(i => i.Level != i.Was).ToList();
			List<string> To(FolderLevel level) => changed.Where(i => i.Level == level).Select(i => i.Path).ToList();
			return new(path,
				Ignore: To(FolderLevel.Ignored),
				DuplicatesOnly: changed.Where(i => i.Level == FolderLevel.DuplicatesOnly && !i.Folder.DuplicatesOnly).Select(i => i.Path).ToList(),
				Restore: changed.Where(i => i.Level == FolderLevel.Full && i.Folder.DuplicatesOnly || i.Level is FolderLevel.Full or FolderLevel.NotWatched && i.Folder.Ignored).Select(i => i.Path).ToList(),
				Unwatch: To(FolderLevel.NotWatched),
				Watch: watching ? changed.Where(i => i.Level is FolderLevel.Full or FolderLevel.DuplicatesOnly).Select(i => i.Path).ToList() : []);
		}
	}

	public sealed partial class FolderChoiceItem : ObservableObject
	{
		private readonly IReadOnlyList<FolderLevel> levels;

		public SubfolderChoice Folder { get; }

		public string Path => Folder.Path;

		public string Name { get; }

		public string Detail { get; }

		// Without it the name sits in the middle of its row.
		public Visibility DetailVisibility => Detail.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public IReadOnlyList<string> Options { get; }

		// What it is now; the window opens on it.
		public FolderLevel Was { get; }

		public FolderLevel Level => levels[Selected];

		private int selected;
		public int Selected
		{
			get => selected;
			// -1: a row of the list being handed to another folder.
			set
			{
				if (value >= 0)
					SetProperty(ref selected, value);
			}
		}

		internal FolderChoiceItem(SubfolderChoice folder, IReadOnlyList<FolderLevel> levels, IReadOnlyList<string> options)
		{
			Folder = folder;
			this.levels = levels;
			Options = options;
			Name = folder.Name.Replace('/', '\\');
			var now = folder.Ignored ? FolderLevel.Ignored
				: !folder.Watched && levels.Contains(FolderLevel.NotWatched) ? FolderLevel.NotWatched
				: folder.DuplicatesOnly ? FolderLevel.DuplicatesOnly
				: FolderLevel.Full;
			selected = Math.Max(0, levels.ToList().IndexOf(now));
			Was = levels[selected];

			var files = folder.Ignored ? string.Empty
				: folder.Files is { } n ? Counts.Format(Strings.MediaMind_FolderChoicesFiles.GetLocalizedResource(), n)
				: Strings.MediaMind_FolderChoicesNotScanned.GetLocalizedResource();
			var owner = folder.Person is { Length: > 0 } person && !person.Equals(folder.Name, StringComparison.CurrentCultureIgnoreCase)
				? string.Format(Strings.MediaMind_FolderChoicesOwner.GetLocalizedResource(), person)
				: string.Empty;
			Detail = string.Join(", ", new[] { owner, files }.Where(t => t.Length > 0));
		}
	}
}
