// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.Media.Playback;

namespace Files.App.Views.People
{
	public sealed partial class FileFacesStrip : UserControl
	{
		public static readonly DependencyProperty ModelProperty =
			DependencyProperty.Register(nameof(Model), typeof(FileFacesViewModel), typeof(FileFacesStrip), new(null));

		public FileFacesViewModel Model
		{
			get => (FileFacesViewModel)GetValue(ModelProperty);
			set => SetValue(ModelProperty, value);
		}

		// False where the screen already has its own name picker for the picked face.
		public bool CanName { get; set; }

		public event EventHandler<FileFaceViewModel>? FaceClicked;

		public FileFacesStrip()
			=> InitializeComponent();

		private void Face_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.DataContext is FileFaceViewModel face)
				FaceClicked?.Invoke(this, face);
		}

		private async void Remove_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.DataContext is FileFaceViewModel face)
				await Model.RemoveAsync(face);
		}

		private async void RemoveAll_Click(object sender, RoutedEventArgs e)
			=> await Model.RemoveAllUnnamedAsync();

		private async void NameBox_QuerySubmitted(AutoSuggestBox sender, AutoSuggestBoxQuerySubmittedEventArgs args)
		{
			var name = args.ChosenSuggestion as string ?? sender.Text;
			sender.Text = string.Empty;
			await Model.CorrectAsync(name);
		}

		private void NameBox_TextChanged(AutoSuggestBox sender, AutoSuggestBoxTextChangedEventArgs args)
		{
			if (args.Reason != AutoSuggestionBoxTextChangeReason.UserInput)
				return;
			var typed = sender.Text.Trim();
			sender.ItemsSource = typed.Length == 0 ? null
				: Model.Names.Where(n => n.Contains(typed, StringComparison.CurrentCultureIgnoreCase)).Distinct().Take(8).ToList();
		}

		private async void Closest_Picked(object? sender, TeachPickPerson person)
			=> await Model.CorrectAsync(person.Name);

		private async void QuestionYes_Click(object sender, RoutedEventArgs e)
			=> await Model.AnswerAsync(true);

		private async void QuestionNo_Click(object sender, RoutedEventArgs e)
			=> await Model.AnswerAsync(false);

		private async void NotThem_Click(object sender, RoutedEventArgs e)
			=> await Model.CorrectAsync(null);

		// Plays a video from just before the moment a face was seen (0 = start, 1 = end).
		public static void Seek(MediaPlayer player, double at)
		{
			void Go()
			{
				var length = player.PlaybackSession.NaturalDuration;
				var to = TimeSpan.FromTicks((long)(length.Ticks * at)) - TimeSpan.FromSeconds(0.5);
				player.PlaybackSession.Position = to > TimeSpan.Zero ? to : TimeSpan.Zero;
				player.Play();
			}

			if (player.PlaybackSession.NaturalDuration > TimeSpan.Zero)
				Go();
			else
				player.MediaOpened += (_, _) => Go();
		}
	}
}