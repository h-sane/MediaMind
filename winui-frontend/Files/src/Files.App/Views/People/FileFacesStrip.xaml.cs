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

		public event EventHandler<FileFaceViewModel>? FaceClicked;

		public FileFacesStrip()
			=> InitializeComponent();

		private void Face_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.DataContext is FileFaceViewModel face)
				FaceClicked?.Invoke(this, face);
		}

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
