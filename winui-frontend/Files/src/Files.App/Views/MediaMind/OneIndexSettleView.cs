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
	// What the move to one index could not decide. Every question is listed on the left; the
	// picture or video stands full height in the middle; the question, the faces it is about and
	// the answers are in a column on the right.
	public sealed partial class OneIndexSettleView : Grid
	{
		private readonly MediaMindApiClient api;
		private List<SettleItem> questions;
		private int index;

		private readonly MediaZoomView media = new();
		private readonly TextBlock unreachable;
		private readonly TextBlock left;
		private readonly ListView list = new() { SelectionMode = ListViewSelectionMode.Single };
		private readonly TextBlock position;
		private readonly TextBlock question;
		private readonly StackPanel body = new() { Spacing = 20 };
		private readonly InfoBar failure = new() { IsClosable = false, Severity = InfoBarSeverity.Error };
		private readonly Button previous;
		private readonly Button next;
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
			ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(260) });
			ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
			ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(340) });

			var listColumn = Rows(GridLength.Auto, new GridLength(1, GridUnitType.Star));
			left = Text(string.Empty);
			left.Style = (Style)Application.Current.Resources["BodyStrongTextBlockStyle"];
			list.SelectionChanged += (_, _) =>
			{
				if (list.SelectedIndex >= 0)
					Show(list.SelectedIndex);
			};
			Add(listColumn, left, 0);
			Add(listColumn, list, 1);
			Children.Add(listColumn);

			var middle = new Grid();
			unreachable = Text(Strings.MediaMind_OneIndexUnreachable.GetLocalizedResource());
			unreachable.HorizontalAlignment = HorizontalAlignment.Center;
			unreachable.VerticalAlignment = VerticalAlignment.Center;
			unreachable.Visibility = Visibility.Collapsed;
			middle.Children.Add(media);
			middle.Children.Add(unreachable);
			SetColumn(middle, 1);
			Children.Add(middle);

			var side = Rows(GridLength.Auto, new GridLength(1, GridUnitType.Star), GridLength.Auto);
			position = Text(string.Empty);
			position.Foreground = (Brush)Application.Current.Resources["TextFillColorSecondaryBrush"];
			question = Text(string.Empty);
			question.Style = (Style)Application.Current.Resources["SubtitleTextBlockStyle"];
			var head = new StackPanel { Spacing = 4, Children = { position, question, failure } };
			Add(side, head, 0);
			Add(side, new ScrollViewer { Content = body, Padding = new Thickness(0, 0, 12, 0) }, 1);

			previous = Wide(Strings.MediaMind_OneIndexPrevious.GetLocalizedResource());
			previous.Click += (_, _) => list.SelectedIndex = index - 1;
			next = Wide(Strings.MediaMind_OneIndexNext.GetLocalizedResource());
			next.Click += (_, _) => list.SelectedIndex = index + 1;
			fullScreen = Wide(Strings.MediaMind_OneIndexFullScreen.GetLocalizedResource());
			fullScreen.Click += (_, _) => SetFullScreen(!IsFullScreen);
			var steps = new Grid { ColumnSpacing = 8 };
			steps.ColumnDefinitions.Add(new ColumnDefinition());
			steps.ColumnDefinitions.Add(new ColumnDefinition());
			SetColumn(next, 1);
			steps.Children.Add(previous);
			steps.Children.Add(next);
			Add(side, new StackPanel { Spacing = 8, Children = { steps, fullScreen } }, 2);
			SetColumn(side, 2);
			Children.Add(side);

			KeyboardAccelerators.Add(Key(VirtualKey.Escape, () => SetFullScreen(false)));
			KeyboardAccelerators.Add(Key(VirtualKey.F11, () => SetFullScreen(!IsFullScreen)));
			KeyboardAcceleratorPlacementMode = KeyboardAcceleratorPlacementMode.Hidden;
			Loaded += (_, _) => Fill(0);
		}

		private void Fill(int select)
		{
			list.Items.Clear();
			for (var i = 0; i < questions.Count; i++)
			{
				var (title, about) = Summary(questions[i]);
				var name = new TextBlock { Text = $"{i + 1}.  {title}", TextTrimming = TextTrimming.CharacterEllipsis };
				var kind = new TextBlock { Text = about, TextTrimming = TextTrimming.CharacterEllipsis, Opacity = 0.7 };
				var row = new StackPanel { Padding = new Thickness(0, 6, 0, 6), Children = { name, kind } };
				AutomationProperties.SetName(row, $"{i + 1}. {title}, {about}");
				ToolTipService.SetToolTip(row, title);
				list.Items.Add(row);
			}
			left.Text = string.Format(Strings.MediaMind_OneIndexToSettle.GetLocalizedResource(), questions.Count);
			if (questions.Count > 0)
			{
				list.SelectedIndex = Math.Min(select, questions.Count - 1);
				list.ScrollIntoView(list.SelectedItem);
				return;
			}

			Stop();
			body.Children.Clear();
			position.Text = string.Empty;
			question.Text = Strings.MediaMind_OneIndexSettled.GetLocalizedResource();
			previous.IsEnabled = next.IsEnabled = fullScreen.IsEnabled = false;
			media.Visibility = Visibility.Collapsed;
		}

		private static (string Title, string About) Summary(SettleItem item)
		{
			var names = item.Persons.Select(x => x.Name).Distinct().ToList();
			var about = item.Kind switch
			{
				"split_name" => Strings.MediaMind_OneIndexListSplit,
				"name_against_no" => Strings.MediaMind_OneIndexListNo,
				_ => Strings.MediaMind_OneIndexListTwo,
			};
			return (names.Count > 0 ? string.Join(" / ", names) : item.Detail, about.GetLocalizedResource());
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

		private void Show(int at)
		{
			Stop();
			index = at;
			var item = questions[index];
			failure.IsOpen = false;
			body.Children.Clear();
			media.ImageSource = null;
			unreachable.Visibility = Visibility.Collapsed;
			position.Text = string.Format(Strings.MediaMind_OneIndexPosition.GetLocalizedResource(), index + 1, questions.Count);
			previous.IsEnabled = index > 0;
			next.IsEnabled = index < questions.Count - 1;

			var first = item.Persons.FirstOrDefault()?.Name ?? string.Empty;
			var names = string.Join(" / ", item.Persons.Select(x => x.Name));
			question.Text = item.Kind switch
			{
				"split_name" => string.Format(Strings.MediaMind_OneIndexAskSplit.GetLocalizedResource(), first),
				"two_names" or "face_named_two_ways" => string.Format(Strings.MediaMind_OneIndexAskWho.GetLocalizedResource(), names),
				"name_against_no" => string.Format(Strings.MediaMind_OneIndexAskNo.GetLocalizedResource(), first),
				_ => item.Detail,
			};

			var start = item.Picture;
			if (item.Picture is not null)
				body.Children.Add(Section(Strings.MediaMind_OneIndexThisFace.GetLocalizedResource(), [item.Picture], 144));

			// Each person's own faces, with the button that picks them directly underneath.
			for (var i = 0; i < item.Persons.Count; i++)
			{
				var person = item.Persons[i];
				var title = item.Kind == "split_name"
					? string.Format(Strings.MediaMind_OneIndexNthPerson.GetLocalizedResource(), person.Name, i + 1)
					: person.Name;
				var section = Section(title, person.Faces, 60);
				if (item.Answers.Contains("none"))
					section.Children.Add(Answer(item, string.Format(Strings.MediaMind_OneIndexItIs.GetLocalizedResource(), person.Name), person.Id.ToString()));
				body.Children.Add(section);
				start ??= person.Faces.FirstOrDefault();
			}

			if (item.Answers.Contains("same"))
			{
				body.Children.Add(Answer(item, Strings.MediaMind_OneIndexSame.GetLocalizedResource(), "same"));
				body.Children.Add(Answer(item, Strings.MediaMind_OneIndexDifferent.GetLocalizedResource(), "different"));
			}
			else if (item.Answers.Contains("none"))
				body.Children.Add(Answer(item, Strings.MediaMind_OneIndexNeither.GetLocalizedResource(), "none"));
			else
				body.Children.Add(Answer(item, Strings.MediaMind_OneIndexNoted.GetLocalizedResource(), "dismiss"));

			if (start is not null)
				_ = OpenAsync(start);
		}

		private Button Answer(SettleItem item, string label, string answer)
		{
			var button = Wide(label);
			button.Click += async (_, _) => await AnswerAsync(item, answer);
			return button;
		}

		private async Task AnswerAsync(SettleItem item, string answer)
		{
			body.IsHitTestVisible = false;
			failure.IsOpen = false;
			try
			{
				await api.PostAsync($"/v1/index/settle/{item.Id}", new SettleAnswer(answer),
					MediaMindJsonContext.Default.SettleAnswer, MediaMindJsonContext.Default.DictionaryStringBoolean, CancellationToken.None);
				// Asked again: one answer can change the people other questions are about.
				var at = index;
				questions = (await api.GetAsync("/v1/index/settle", MediaMindJsonContext.Default.SettleList, CancellationToken.None)).Items;
				Fill(at);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not record an answer");
				failure.Message = ex.Message;
				failure.IsOpen = true;
			}
			body.IsHitTestVisible = true;
		}

		private StackPanel Section(string title, List<SettlePicture> pictures, double size)
		{
			var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
			foreach (var picture in pictures)
			{
				var image = new Image { Width = size, Height = size, Stretch = Stretch.UniformToFill };
				var button = new Button { Content = image, Padding = new Thickness(2) };
				AutomationProperties.SetName(button, $"{title} {row.Children.Count + 1}");
				button.Click += async (_, _) => await OpenAsync(picture);
				row.Children.Add(button);
				_ = LoadFaceAsync(image, picture);
			}
			var name = new TextBlock { Text = title, TextTrimming = TextTrimming.CharacterEllipsis };
			ToolTipService.SetToolTip(name, title);
			return new StackPanel { Spacing = 8, Children = { name, row } };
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

		private static Grid Rows(params GridLength[] heights)
		{
			var grid = new Grid { RowSpacing = 12 };
			foreach (var height in heights)
				grid.RowDefinitions.Add(new RowDefinition { Height = height });
			return grid;
		}

		private static void Add(Grid grid, FrameworkElement child, int row)
		{
			SetRow(child, row);
			grid.Children.Add(child);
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
