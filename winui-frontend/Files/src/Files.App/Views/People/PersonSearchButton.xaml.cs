// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Windows.System;

namespace Files.App.Views.People
{
	// "It's someone else": type to find anyone, or add the typed name as someone new.
	public sealed partial class PersonSearchButton : UserControl
	{
		private List<TeachPickGroup> groups = [];

		// The list for what has been typed (the page knows who to leave out).
		public Func<string, List<TeachPickGroup>>? Groups { get; set; }

		public event EventHandler<TeachPickPerson>? Picked;

		public event EventHandler<string>? NewName;

		public bool IsOpen => Flyout.IsOpen;

		public PersonSearchButton()
			=> InitializeComponent();

		private void Flyout_Opening(object sender, object e)
		{
			SearchBox.Text = string.Empty;
			Fill();
		}

		private void Flyout_Opened(object sender, object e)
			=> SearchBox.Focus(FocusState.Programmatic);

		private void Search_TextChanged(object sender, TextChangedEventArgs e)
			=> Fill();

		private void Fill()
		{
			var text = SearchBox.Text.Trim();
			groups = Groups?.Invoke(text) ?? [];
			List.ItemsSource = new Microsoft.UI.Xaml.Data.CollectionViewSource { Source = groups, IsSourceGrouped = true }.View;
			var any = groups.Count > 0;
			List.Visibility = any ? Visibility.Visible : Visibility.Collapsed;
			EmptyText.Visibility = any ? Visibility.Collapsed : Visibility.Visible;
			EmptyText.Text = text.Length > 0
				? Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewElseNoMatch.GetLocalizedResource(), text)
				: Strings.MediaMind_ReviewElseNobody.GetLocalizedResource();
			var exact = groups.SelectMany(g => g).Any(p => p.Name.Equals(text, StringComparison.CurrentCultureIgnoreCase));
			NewButton.Visibility = text.Length > 0 && !exact ? Visibility.Visible : Visibility.Collapsed;
			NewText.Text = Utils.MediaMind.Counts.Format(Strings.MediaMind_ReviewElseNew.GetLocalizedResource(), text);
		}

		// Enter picks the name typed, or the only name left; with no name left it adds someone new.
		// Down moves into the list.
		private void Search_KeyDown(object sender, KeyRoutedEventArgs e)
		{
			var text = SearchBox.Text.Trim();
			var people = groups.SelectMany(g => g).ToList();
			if (e.Key == VirtualKey.Down && people.Count > 0)
			{
				e.Handled = true;
				(List.ContainerFromItem(people[0]) as Control)?.Focus(FocusState.Keyboard);
				return;
			}
			if (e.Key != VirtualKey.Enter || text.Length == 0)
				return;
			e.Handled = true;
			var pick = people.FirstOrDefault(p => p.Name.Equals(text, StringComparison.CurrentCultureIgnoreCase))
				?? (people.Count == 1 ? people[0] : null);
			if (pick is not null)
				Pick(pick);
			else if (people.Count == 0)
				Add(text);
		}

		private void List_ItemClick(object sender, ItemClickEventArgs e)
		{
			if (e.ClickedItem is TeachPickPerson person)
				Pick(person);
		}

		private void New_Click(object sender, RoutedEventArgs e)
		{
			if (SearchBox.Text.Trim() is { Length: > 0 } text)
				Add(text);
		}

		private void Pick(TeachPickPerson person)
		{
			Flyout.Hide();
			Picked?.Invoke(this, person);
		}

		private void Add(string name)
		{
			Flyout.Hide();
			NewName?.Invoke(this, name);
		}
	}
}
