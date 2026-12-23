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
		private const double RowHeight = 36;

		private readonly bool watching;
		private readonly double maxListHeight;
		private string folderName = string.Empty;
		private List<FolderChoiceItem> all = [];

		// `watching`: an unticked folder is only left out of the watch; otherwise it is ignored.
		public FolderChoicesView(bool watching, double windowHeight)
		{
			InitializeComponent();
			this.watching = watching;
			maxListHeight = Math.Clamp(windowHeight - 480, 3 * RowHeight, 9 * RowHeight) + 8;
		}

		public void ShowWaiting(string text)
		{
			WaitingText.Text = text;
			WaitingPanel.Visibility = Visibility.Visible;
			ErrorBar.IsOpen = false;
			SearchBox.IsEnabled = AllBox.IsEnabled = FolderList.IsEnabled = false;
		}

		public void ShowError(string message)
		{
			WaitingPanel.Visibility = Visibility.Collapsed;
			ErrorBar.Message = message;
			ErrorBar.IsOpen = true;
			SearchBox.IsEnabled = AllBox.IsEnabled = FolderList.IsEnabled = true;
		}

		// A single question or result, without a list.
		public void ShowText(string text)
		{
			WaitingPanel.Visibility = ChoicesPanel.Visibility = Visibility.Collapsed;
			ErrorBar.IsOpen = false;
			IntroText.Text = text;
		}

		public void Fill(FolderChoices choices)
		{
			folderName = choices.Name;
			ShowText((watching ? Strings.MediaMind_FolderChoicesWatchIntro : Strings.MediaMind_FolderChoicesScanIntro).GetLocalizedResource());
			all = choices.Folders.Select(f => new FolderChoiceItem(f, watching)).ToList();
			foreach (var item in all)
				item.PropertyChanged += (_, _) => UpdateTotals();
			SearchBox.Visibility = all.Count > 9 ? Visibility.Visible : Visibility.Collapsed;
			// Fixed, so searching doesn't make the window jump.
			FolderList.Height = Math.Min(all.Count * RowHeight + 8, maxListHeight);
			SearchBox.IsEnabled = AllBox.IsEnabled = FolderList.IsEnabled = true;
			ChoicesPanel.Visibility = Visibility.Visible;
			ShowMatching();
		}

		private IEnumerable<FolderChoiceItem> Matching()
			=> all.Where(i => i.Name.Contains(SearchBox.Text.Trim(), StringComparison.CurrentCultureIgnoreCase));

		private void ShowMatching()
		{
			FolderList.ItemsSource = new ObservableCollection<FolderChoiceItem>(Matching());
			UpdateTotals();
		}

		private void SearchBox_TextChanged(object sender, TextChangedEventArgs e)
			=> ShowMatching();

		// Ticks or clears what the search shows.
		private void AllBox_Click(object sender, RoutedEventArgs e)
		{
			var open = Matching().Where(i => i.CanChange).ToList();
			var tick = open.Any(i => !i.IsTicked);
			foreach (var item in open)
				item.IsTicked = tick;
			UpdateTotals();
		}

		private void UpdateTotals()
		{
			var open = Matching().Where(i => i.CanChange).ToList();
			var ticked = open.Count(i => i.IsTicked);
			AllBox.IsChecked = ticked == 0 ? false : ticked == open.Count ? true : null;
			CountText.Text = string.Format(Strings.MediaMind_FolderChoicesCount.GetLocalizedResource(), all.Count(i => i.IsTicked), all.Count);

			var left = all.Count(i => i.WasTicked && !i.IsTicked);
			var back = all.Count(i => !i.WasTicked && i.IsTicked);
			var effects = new List<string>();
			if (left > 0)
				effects.Add(Counts.Format((watching ? Strings.MediaMind_FolderChoicesWillUnwatch : Strings.MediaMind_FolderChoicesWillIgnore).GetLocalizedResource(), left));
			if (back > 0)
				effects.Add(Counts.Format((watching ? Strings.MediaMind_FolderChoicesWillWatch : Strings.MediaMind_FolderChoicesWillReturn).GetLocalizedResource(), back));
			effects.Add(string.Format(Strings.MediaMind_FolderChoicesLoose.GetLocalizedResource(), folderName));
			EffectText.Text = string.Join(" ", effects);
		}

		public FolderChoicesBody Changes(string path)
		{
			var off = all.Where(i => i.WasTicked && !i.IsTicked).Select(i => i.Path).ToList();
			var on = all.Where(i => !i.WasTicked && i.IsTicked).Select(i => i.Path).ToList();
			return watching ? new(path, [], [], off, on) : new(path, off, on, [], []);
		}
	}

	public sealed partial class FolderChoiceItem : ObservableObject
	{
		public string Path { get; }

		public string Name { get; }

		public string Detail { get; }

		public bool WasTicked { get; }

		// An ignored folder can't be watched; it is brought back where folders are ignored.
		public bool CanChange { get; }

		private bool isTicked;
		public bool IsTicked
		{
			get => isTicked;
			set => SetProperty(ref isTicked, value);
		}

		public FolderChoiceItem(SubfolderChoice folder, bool watching)
		{
			Path = folder.Path;
			Name = folder.Name.Replace('/', '\\');
			WasTicked = isTicked = !folder.Ignored && (!watching || folder.Watched);
			CanChange = !watching || !folder.Ignored;

			var files = folder.Files is { } n
				? Counts.Format(Strings.MediaMind_FolderChoicesFiles.GetLocalizedResource(), n)
				: Strings.MediaMind_FolderChoicesNotScanned.GetLocalizedResource();
			var owner = folder.Person is { Length: > 0 } person && !person.Equals(folder.Name, StringComparison.CurrentCultureIgnoreCase)
				? string.Format(Strings.MediaMind_FolderChoicesOwner.GetLocalizedResource(), person) + ", "
				: string.Empty;
			Detail = folder.Ignored ? Strings.MediaMind_FolderChoicesIgnored.GetLocalizedResource() : owner + files;
		}
	}
}
