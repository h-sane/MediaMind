// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Files.App.Views.People;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Windows.Media.Playback;
using Windows.System;
using WinRT;

namespace Files.App.Views.MediaMind
{
	// What the move to one index could not decide, one question at a time: the picture or video
	// full height on the left with the faces to look at under it, the answers in a column on the
	// right.
	public sealed partial class OneIndexSettleView : Grid
	{
		private readonly MediaMindApiClient api;
		private readonly List<SettleItem> questions;
		private int index;

		private readonly MediaZoomView media = new();
		private readonly TextBlock unreachable;
		private readonly StackPanel faces = new() { Orientation = Orientation.Horizontal, Spacing = 24 };
		private readonly TextBlock question;
		private readonly StackPanel answers = new() { Spacing = 8 };
		private readonly InfoBar failure = new() { IsClosable = false, Severity = InfoBarSeverity.Error };
		private readonly TextBlock position;
		private readonly Button skip;
		private readonly Button fullScreen;
		private MediaPlayer? player;
		private int shown;

		[DynamicWindowsRuntimeCast(typeof(Style))]
		[DynamicWindowsRuntimeCast(typeof(Brush))]
		public OneIndexSettleView(MediaMindApiClient api, List<SettleItem> questions)
		{
			this.api = api;
			this.questions = questions;
			Padding = new Thickness(16, 8, 16, 16);
			ColumnSpacing = 24;
			ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
			ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(300) });

			var left = new Grid { RowSpacing = 12 };
			left.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
			left.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
			unreachable = Text(Strings.MediaMind_OneIndexUnreachable.GetLocalizedResource());
			unreachable.HorizontalAlignment = HorizontalAlignment.Center;
			unreachable.VerticalAlignment = VerticalAlignment.Center;
			unreachable.Visibility = Visibility.Collapsed;
			left.Children.Add(media);
			left.Children.Add(unreachable);
			var strip = new ScrollViewer
			{
				Content = faces,
				HorizontalScrollBarVisibility = ScrollBarVisibility.Auto,
				HorizontalScrollMode = ScrollMode.Enabled,
				VerticalScrollMode = ScrollMode.Disabled,
			};
			SetRow(strip, 1);
			left.Children.Add(strip);
			Children.Add(left);

			var side = new StackPanel { Spacing = 16 };
			question = Text(string.Empty);
			question.Style = (Style)Application.Current.Resources["SubtitleTextBlockStyle"];
			position = Text(string.Empty);
			position.Style = (Style)Application.Current.Resources["CaptionTextBlockStyle"];
			position.Foreground = (Brush)Application.Current.Resources["TextFillColorSecondaryBrush"];
			skip = Wide(Strings.MediaMind_OneIndexSkip.GetLocalizedResource());
			skip.Click += (_, _) => Show(index + 1);
			fullScreen = Wide(Strings.MediaMind_OneIndexFullScreen.GetLocalizedResource());
			fullScreen.Click += (_, _) => SetFullScreen(!IsFullScreen);
			side.Children.Add(question);
			side.Children.Add(answers);
			side.Children.Add(failure);
			side.Children.Add(skip);
			side.Children.Add(fullScreen);
			side.Children.Add(position);
			var column = new ScrollViewer { Content = side };
			SetColumn(column, 1);
			Children.Add(column);

			KeyboardAccelerators.Add(Key(VirtualKey.Escape, () => SetFullScreen(false)));
			KeyboardAccelerators.Add(Key(VirtualKey.F11, () => SetFullScreen(!IsFullScreen)));
			KeyboardAcceleratorPlacementMode = KeyboardAcceleratorPlacementMode.Hidden;
			Loaded += (_, _) => Show(0);
		}

		// The window this view is in is gone: nothing may keep playing.
		public void Stop()
		{
			shown++;
			if (player is null)
				return;
			media.SetPlayer(null);
			player.Pause();
			(player.Source as IDisposable)?.Dispose();
			player.Dispose();
			player = null;
		}

		private void Show(int next)
		{
			Stop();
			failure.IsOpen = false;
			answers.Children.Clear();
			faces.Children.Clear();
			media.ImageSource = null;
			unreachable.Visibility = Visibility.Collapsed;
			if (questions.Count == 0)
			{
				question.Text = Strings.MediaMind_OneIndexSettled.GetLocalizedResource();
				position.Text = string.Empty;
				skip.Visibility = fullScreen.Visibility = media.Visibility = Visibility.Collapsed;
				return;
			}

			index = next % questions.Count;
			var item = questions[index];
			position.Text = string.Format(Strings.MediaMind_OneIndexPosition.GetLocalizedResource(), index + 1, questions.Count);
			skip.IsEnabled = questions.Count > 1;

			var first = item.Persons.FirstOrDefault()?.Name ?? string.Empty;
			question.Text = item.Kind switch
			{
				"split_name" => string.Format(Strings.MediaMind_OneIndexAskSplit.GetLocalizedResource(), first),
				"two_names" or "face_named_two_ways" => Strings.MediaMind_OneIndexAskWho.GetLocalizedResource(),
				"name_against_no" => string.Format(Strings.MediaMind_OneIndexAskNo.GetLocalizedResource(), first),
				_ => item.Detail,
			};

			// The face asked about stands first; then each person's own pictures, to compare with.
			SettlePicture? start = item.Picture;
			if (item.Picture is not null)
				faces.Children.Add(Group(Strings.MediaMind_OneIndexThisFace.GetLocalizedResource(), [item.Picture]));
			for (var i = 0; i < item.Persons.Count; i++)
			{
				var person = item.Persons[i];
				var title = item.Kind == "split_name"
					? string.Format(Strings.MediaMind_OneIndexNthPerson.GetLocalizedResource(), person.Name, i + 1)
					: person.Name;
				faces.Children.Add(Group(title, person.Faces));
				start ??= person.Faces.FirstOrDefault();
			}
			if (start is not null)
				_ = OpenAsync(start);

			if (item.Answers.Contains("same"))
			{
				Add(Strings.MediaMind_OneIndexSame.GetLocalizedResource(), "same");
				Add(Strings.MediaMind_OneIndexDifferent.GetLocalizedResource(), "different");
			}
			else if (item.Answers.Contains("none"))
			{
				foreach (var person in item.Persons)
					Add(person.Name, person.Id.ToString());
				Add(Strings.MediaMind_OneIndexNeither.GetLocalizedResource(), "none");
			}
			else
				Add(Strings.MediaMind_OneIndexNoted.GetLocalizedResource(), "dismiss");

			void Add(string label, string answer)
			{
				// One button a line: names can be long, and a row of them would be cut off.
				var button = Wide(label);
				button.Click += async (_, _) => await AnswerAsync(item, answer);
				answers.Children.Add(button);
			}
		}

		private async Task AnswerAsync(SettleItem item, string answer)
		{
			answers.IsHitTestVisible = false;
			failure.IsOpen = false;
			try
			{
				await api.PostAsync($"/v1/index/settle/{item.Id}", new SettleAnswer(answer),
					MediaMindJsonContext.Default.SettleAnswer, MediaMindJsonContext.Default.DictionaryStringBoolean, CancellationToken.None);
				questions.Remove(item);
				Show(index);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not record an answer");
				failure.Message = ex.Message;
				failure.IsOpen = true;
			}
			answers.IsHitTestVisible = true;
		}

		private StackPanel Group(string title, List<SettlePicture> pictures)
		{
			var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
			foreach (var picture in pictures)
			{
				var image = new Image { Width = 96, Height = 96, Stretch = Stretch.UniformToFill };
				var button = new Button { Content = image, Padding = new Thickness(2) };
				AutomationProperties.SetName(button, $"{title} {row.Children.Count + 1}");
				button.Click += async (_, _) => await OpenAsync(picture);
				row.Children.Add(button);
				_ = LoadFaceAsync(image, picture);
			}
			var name = new TextBlock { Text = title, MaxWidth = 420, TextTrimming = TextTrimming.CharacterEllipsis };
			ToolTipService.SetToolTip(name, title);
			return new StackPanel { Spacing = 4, Children = { name, row } };
		}

		private async Task LoadFaceAsync(Image image, SettlePicture face)
		{
			try
			{
				image.Source = await (await api.GetBytesAsync(
					$"/v1/libraries/{face.LibraryId}/faces/{face.FaceId}/thumbnail?size=192", CancellationToken.None)).ToBitmapAsync();
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: no picture for a face");
			}
		}

		// A video plays from the moment the face was seen; a picture is shown whole, the face outlined.
		private async Task OpenAsync(SettlePicture picture)
		{
			Stop();
			var mine = shown;
			unreachable.Visibility = Visibility.Collapsed;
			media.Visibility = Visibility.Visible;
			media.ResetZoom(true);
			try
			{
				if (picture.Video)
				{
					media.ImageSource = null;
					media.ImageVisibility = Visibility.Collapsed;
					media.PlayerVisibility = Visibility.Visible;
					player = new MediaPlayer { AutoPlay = true, IsLoopingEnabled = true };
					player.MediaFailed += (_, _) => DispatcherQueue.TryEnqueue(() => Unreachable(mine));
					player.Source = Windows.Media.Core.MediaSource.CreateFromUri(MediaMindPaths.FileUri(picture.Path));
					media.SetPlayer(player);
					if (picture.At is double at)
						FileFacesStrip.Seek(player, at);
				}
				else
				{
					media.PlayerVisibility = Visibility.Collapsed;
					media.ImageVisibility = Visibility.Visible;
					var bitmap = await (await api.Teach.FrameAsync(picture.LibraryId, picture.FaceId)).ToBitmapAsync();
					if (mine == shown)
						media.ImageSource = bitmap;
				}
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not show a file to settle");
				Unreachable(mine);
			}
		}

		private void Unreachable(int mine)
		{
			if (mine != shown)
				return;
			media.Visibility = Visibility.Collapsed;
			unreachable.Visibility = Visibility.Visible;
		}

		private AppWindow? OwnWindow
			=> XamlRoot?.ContentIslandEnvironment?.AppWindowId is { } id ? AppWindow.GetFromWindowId(id) : null;

		private bool IsFullScreen
			=> OwnWindow?.Presenter.Kind == AppWindowPresenterKind.FullScreen;

		private void SetFullScreen(bool on)
			=> OwnWindow?.SetPresenter(on ? AppWindowPresenterKind.FullScreen : AppWindowPresenterKind.Overlapped);

		private static KeyboardAccelerator Key(VirtualKey key, Action act)
		{
			var accelerator = new KeyboardAccelerator { Key = key };
			accelerator.Invoked += (_, args) =>
			{
				args.Handled = true;
				act();
			};
			return accelerator;
		}

		private static TextBlock Text(string text)
			=> new() { Text = text, TextWrapping = TextWrapping.Wrap };

		private static Button Wide(string label)
			=> new()
			{
				Content = new TextBlock { Text = label, TextWrapping = TextWrapping.Wrap },
				HorizontalAlignment = HorizontalAlignment.Stretch,
			};
	}
}
