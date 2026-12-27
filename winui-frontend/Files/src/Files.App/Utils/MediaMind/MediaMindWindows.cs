// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Views.MediaMind;
using Microsoft.UI;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.Graphics;

namespace Files.App.Utils.MediaMind
{
	// MediaMind's own windows, reachable while the main window waits in the tray (WATCHDOG_PLAN
	// D11, D12): the Suggestions window the tray icon opens (the same page as in a tab), and the "Copy found" window a
	// copy notification's Review opens. Also brings the main window back for them.
	internal static class MediaMindWindows
	{
		private static WindowEx? suggestionsWindow;
		private static readonly Dictionary<long, WindowEx> copyWindows = [];
		private static readonly List<WindowEx> mediaWindows = [];

		public static async Task ShowMainWindowAsync()
		{
			var window = MainWindow.Instance;
			if (Program.Pool is not null || !window.AppWindow.IsVisible)
			{
				await window.InitializeApplicationAsync(null);
			}
			else
			{
				var presenter = window.AppWindow.Presenter as OverlappedPresenter;
				if (presenter is not null && presenter.State == OverlappedPresenterState.Minimized)
					presenter.Restore();
				window.Activate();
				Win32Helper.BringToForegroundEx(new(window.WindowHandle));
			}
		}

		// The arrived file's folder in the main window, with the file selected.
		public static Task ShowFileInFolderAsync(string filePath)
		{
			var folder = SystemIO.Path.GetDirectoryName(filePath);
			return string.IsNullOrEmpty(folder)
				? Task.CompletedTask
				: MainWindow.Instance.ShowFolderAsync(folder, SystemIO.Path.GetFileName(filePath));
		}

		// What the automation channel can see besides the main window.
		public static IEnumerable<UIElement> OpenViews
			=> mediaWindows.Select(w => w.Content).OfType<UIElement>();

		public static void ShowSuggestions()
		{
			if (suggestionsWindow is not null)
			{
				BringToFront(suggestionsWindow);
				return;
			}

			var content = new Grid();
			content.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
			content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

			content.Children.Add(new SuggestionsView());

			var openButton = new Button
			{
				Content = Strings.MediaMindWatchTrayOpen.GetLocalizedResource(),
				HorizontalAlignment = HorizontalAlignment.Right,
			};
			var footer = new Border
			{
				Padding = new Thickness(16, 12, 16, 12),
				BorderThickness = new Thickness(0, 1, 0, 0),
				BorderBrush = (Microsoft.UI.Xaml.Media.Brush)Application.Current.Resources["DividerStrokeColorDefaultBrush"],
				Child = openButton,
			};
			Grid.SetRow(footer, 1);
			content.Children.Add(footer);

			var window = CreateWindow(
				content,
				Strings.MediaMindWatchTrayTooltip.GetLocalizedResource(),
				Strings.MediaMindWatchSuggestionsWindowTitle.GetLocalizedResource(),
				1100, 720, 480, 420);
			openButton.Click += (_, _) =>
			{
				window.Close();
				_ = SuggestionsNavigation.OpenPageAsync();
			};
			window.Closed += (_, _) => suggestionsWindow = null;
			suggestionsWindow = window;

			Place(window, nearTray: true);
			window.AppWindow.Show();
			window.Activate();

			_ = Ioc.Default.GetRequiredService<SuggestionsViewModel>().RefreshAsync();
		}

		// A copy window closed: pages that list copies read them again (the Duplicates page).
		public static event EventHandler<long>? CopyClosed;

		public static async Task ShowCopyAsync(long copyId)
		{
			if (copyWindows.TryGetValue(copyId, out var open))
			{
				BringToFront(open);
				return;
			}

			var view = new CopyFoundView();
			var title = Strings.MediaMindWatchCopyWindowTitle.GetLocalizedResource();
			var window = CreateWindow(view, title, title, 760, 460, 560, 360);
			view.CloseRequested += (_, _) => SafetyExtensions.IgnoreExceptions(window.Close);
			window.Closed += (_, _) =>
			{
				copyWindows.Remove(copyId);
				CopyClosed?.Invoke(null, copyId);
			};
			copyWindows[copyId] = window;

			Place(window, nearTray: false);
			window.AppWindow.Show();
			window.Activate();
			Win32Helper.BringToForegroundEx(new(window.WindowHandle));

			await view.LoadAsync(copyId);
		}

		// A file the scan could not read, opened from the "Not scanned" list: its picture, or its video
		// playing with sound, in a window of its own, so Tag in the main window stays at hand while the
		// user looks. When Windows can't play it either, the window says so and offers another app.
		public static void ShowMedia(string path, bool isVideo)
		{
			var view = new Views.People.MediaZoomView();
			var failed = new StackPanel
			{
				MaxWidth = 420,
				Spacing = 12,
				HorizontalAlignment = HorizontalAlignment.Center,
				VerticalAlignment = VerticalAlignment.Center,
				Visibility = Visibility.Collapsed,
			};
			var failedText = new TextBlock
			{
				Text = Strings.MediaMind_ViewerCantPlay.GetLocalizedResource(),
				TextAlignment = TextAlignment.Center,
				TextWrapping = TextWrapping.Wrap,
			};
			failed.Children.Add(failedText);
			var otherApp = new Button { Content = Strings.ChooseAnotherApp.GetLocalizedResource(), HorizontalAlignment = HorizontalAlignment.Center };
			otherApp.Click += async (_, _) =>
			{
				try
				{
					var file = await MediaMindPaths.FileAsync(path);
					await Windows.System.Launcher.LaunchFileAsync(file, new Windows.System.LauncherOptions { DisplayApplicationPicker = true });
				}
				catch (Exception)
				{
					System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(System.IO.Path.Combine(Environment.SystemDirectory, "rundll32.exe"), $"shell32.dll,OpenAs_RunDLL {MediaMindPaths.OnMappedDrive(path)}"));
				}
			};
			failed.Children.Add(otherApp);

			var content = new Grid { Padding = new Thickness(8, 0, 8, 8) };
			content.Children.Add(view);
			content.Children.Add(failed);
			var delete = new Views.People.DeleteFileButton
			{
				Margin = new Thickness(16),
				HorizontalAlignment = HorizontalAlignment.Right,
				VerticalAlignment = VerticalAlignment.Top,
			};
			content.Children.Add(delete);

			var name = SystemIO.Path.GetFileName(path);
			var window = CreateWindow(content, name, name, 960, 640, 480, 360);
			void Failed()
			{
				view.Visibility = Visibility.Collapsed;
				failed.Visibility = Visibility.Visible;
			}

			Windows.Media.Playback.MediaPlayer? player = null;
			try
			{
				if (isVideo)
				{
					player = new Windows.Media.Playback.MediaPlayer { AutoPlay = true, IsLoopingEnabled = true };
					player.MediaFailed += (_, _) => window.DispatcherQueue.TryEnqueue(Failed);
					player.Source = Windows.Media.Core.MediaSource.CreateFromUri(MediaMindPaths.FileUri(path));
					view.ImageVisibility = Visibility.Collapsed;
					view.PlayerVisibility = Visibility.Visible;
					view.SetPlayer(player);
				}
				else
				{
					var picture = new Microsoft.UI.Xaml.Media.Imaging.BitmapImage();
					picture.ImageFailed += (_, _) => Failed();
					picture.UriSource = MediaMindPaths.FileUri(path);
					view.ImageSource = picture;
				}
			}
			catch (Exception)
			{
				Failed();
			}
			delete.Click += async (_, _) =>
			{
				if (Ioc.Default.GetRequiredService<IContentPageContext>().ShellPage is not { } shell)
					return;
				if (await ViewerDelete.AskAsync(content.XamlRoot, path) is not bool forGood)
					return;
				// A playing file cannot be deleted.
				view.SetPlayer(null);
				player?.Pause();
				(player?.Source as IDisposable)?.Dispose();
				// Out of the way at once; it is back, with the reason, if the file is still there.
				window.AppWindow.Hide();
				var outcome = await ViewerDelete.RunAsync(shell, [path], forGood);
				if (outcome.Left.Count == 0)
				{
					window.Close();
					return;
				}
				failedText.Text = ViewerDelete.Describe(outcome, [path]);
				Failed();
				window.AppWindow.Show();
			};
			mediaWindows.Add(window);
			window.Closed += (_, _) =>
			{
				mediaWindows.Remove(window);
				if (player is null)
					return;
				view.SetPlayer(null);
				player.Pause();
				(player.Source as IDisposable)?.Dispose();
				player.Dispose();
			};

			Place(window, nearTray: false);
			window.AppWindow.Show();
			window.Activate();
		}

		// What the move to one index left for the user, in a window of its own, maximized: the
		// pictures need the room.
		public static void ShowToSettle(MediaMindApiClient api, List<SettleItem> questions)
		{
			var view = new OneIndexSettleView(api, questions);
			var title = Strings.MediaMind_OneIndexTitle.GetLocalizedResource();
			var window = CreateWindow(view, title, title, 1200, 800, 1000, 560);
			mediaWindows.Add(window);
			window.Closed += (_, _) =>
			{
				mediaWindows.Remove(window);
				view.Stop();
			};
			Place(window, nearTray: false);
			window.AppWindow.Show();
			(window.AppWindow.Presenter as OverlappedPresenter)?.Maximize();
			window.Activate();
		}

		// Quit: nothing of MediaMind may keep the process alive without its tray icon.
		public static void CloseAll()
		{
			var windows = copyWindows.Values.Concat(mediaWindows).ToList();
			if (suggestionsWindow is not null)
				windows.Add(suggestionsWindow);
			foreach (var window in windows)
				SafetyExtensions.IgnoreExceptions(window.Close);
		}

		// A window in the app's theme and backdrop, its own title in the drag strip at the top.
		private static WindowEx CreateWindow(FrameworkElement content, string caption, string title, int width, int height, int minWidth, int minHeight)
		{
			var titleBar = new Grid { Height = 32, Background = new Microsoft.UI.Xaml.Media.SolidColorBrush(Colors.Transparent) };
			titleBar.Children.Add(new TextBlock
			{
				Margin = new Thickness(16, 0, 0, 0),
				VerticalAlignment = VerticalAlignment.Center,
				Style = (Style)Application.Current.Resources["CaptionTextBlockStyle"],
				Text = caption,
			});

			var root = new Grid { RequestedTheme = Ioc.Default.GetRequiredService<IAppThemeModeService>().AppThemeMode };
			root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
			root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
			root.Children.Add(titleBar);
			Grid.SetRow(content, 1);
			root.Children.Add(content);

			var window = new WindowEx(minWidth, minHeight)
			{
				Content = root,
				SystemBackdrop = new AppSystemBackdrop(true),
				ExtendsContentIntoTitleBar = true,
			};
			window.SetTitleBar(titleBar);

			var appWindow = window.AppWindow;
			appWindow.Title = title;
			appWindow.TitleBar.ButtonBackgroundColor = Colors.Transparent;
			appWindow.TitleBar.ButtonInactiveBackgroundColor = Colors.Transparent;
			SafetyExtensions.IgnoreExceptions(() => appWindow.SetIcon(AppLifecycleHelper.AppIconPath));

			var scale = App.AppModel.AppWindowDPI > 0 ? App.AppModel.AppWindowDPI : 1f;
			appWindow.Resize(new SizeInt32(Convert.ToInt32(width * scale), Convert.ToInt32(height * scale)));
			return window;
		}

		// Near the tray (bottom right of the screen with the cursor) or centred on it.
		private static void Place(WindowEx window, bool nearTray)
		{
			Windows.Win32.PInvoke.GetCursorPos(out var cursor);
			var display = DisplayArea.GetFromPoint(new PointInt32(cursor.X, cursor.Y), DisplayAreaFallback.Nearest);
			if (display is null)
				return;

			var area = display.WorkArea;
			var size = window.AppWindow.Size;
			var margin = Convert.ToInt32(12 * (App.AppModel.AppWindowDPI > 0 ? App.AppModel.AppWindowDPI : 1f));
			var x = nearTray ? area.X + area.Width - size.Width - margin : area.X + (area.Width - size.Width) / 2;
			var y = nearTray ? area.Y + area.Height - size.Height - margin : area.Y + (area.Height - size.Height) / 2;
			window.AppWindow.Move(new PointInt32(Math.Max(area.X, x), Math.Max(area.Y, y)));
		}

		private static void BringToFront(WindowEx window)
		{
			var presenter = window.AppWindow.Presenter as OverlappedPresenter;
			if (presenter is not null && presenter.State == OverlappedPresenterState.Minimized)
				presenter.Restore();
			window.Activate();
			Win32Helper.BringToForegroundEx(new(window.WindowHandle));
		}
	}
}
