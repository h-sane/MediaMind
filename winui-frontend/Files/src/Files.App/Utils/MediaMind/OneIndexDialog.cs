// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using System.Net.Http;
using System.Text.Json;
using Windows.Storage;

namespace Files.App.Utils.MediaMind
{
	// The one-time move from an index per folder to one for the app, and the questions that move
	// leaves for the user. Nothing changes until "Switch" is pressed.
	public static class OneIndexDialog
	{
		private const string AskedKey = "MediaMindOneIndexAsked";

		// Once, on the first start where the switch can be made.
		public static async Task OfferOnceAsync()
		{
			try
			{
				var settings = ApplicationData.Current.LocalSettings.Values;
				if (settings.ContainsKey(AskedKey))
					return;
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
					return;
				var state = await engine.Api.GetAsync("/v1/index", MediaMindJsonContext.Default.OneIndexState, CancellationToken.None);
				if (state.Switched || !state.SqliteOk || (await engine.Api.Libraries.ListAsync()).Count == 0)
					return;
				settings[AskedKey] = true;
				await ShowAsync();
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not offer the one index");
			}
		}

		public static async Task ShowAsync()
		{
			var body = new StackPanel { Spacing = 12, Width = 440 };
			var dialog = new ContentDialog
			{
				XamlRoot = MainWindow.Instance.Content.XamlRoot,
				Title = Strings.MediaMind_OneIndexTitle.GetLocalizedResource(),
				Content = new ScrollViewer { Content = body, MaxHeight = Math.Max(240, MainWindow.Instance.Content.XamlRoot.Size.Height - 240) },
				CloseButtonText = "Close".GetLocalizedResource(),
			};
			dialog.Resources["ContentDialogMaxWidth"] = 520d;

			var showing = dialog.ShowAsync();
			try
			{
				await FillAsync(dialog, body);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: the one index screen failed");
				body.Children.Add(Error(ex.Message));
			}
			await showing;
		}

		private static async Task FillAsync(ContentDialog dialog, StackPanel body)
		{
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			var waiting = Waiting(Strings.MediaMind_OneIndexChecking.GetLocalizedResource());
			body.Children.Add(waiting);
			if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
				throw new InvalidOperationException(Strings.MediaMind_OneIndexNoEngine.GetLocalizedResource());
			var api = engine.Api;
			var state = await api.GetAsync("/v1/index", MediaMindJsonContext.Default.OneIndexState, CancellationToken.None);

			if (state.Switched)
			{
				body.Children.Remove(waiting);
				await ListQuestionsAsync(api, body);
				return;
			}

			body.Children.Insert(0, Text(Strings.MediaMind_OneIndexWhat.GetLocalizedResource()));
			var preview = await LongPostAsync(api, "/v1/index/preview");
			body.Children.Remove(waiting);

			var counts = new StackPanel { Spacing = 4 };
			foreach (var line in preview.EnumerateObject())
				counts.Children.Add(Text($"{line.Name}: {line.Value}"));
			body.Children.Add(counts);

			if (!state.SqliteOk)
			{
				body.Children.Add(Error(string.Format(Strings.MediaMind_OneIndexOldSqlite.GetLocalizedResource(), state.Sqlite)));
				return;
			}

			body.Children.Add(new InfoBar
			{
				IsOpen = true,
				IsClosable = false,
				Severity = InfoBarSeverity.Warning,
				Message = Strings.MediaMind_OneIndexCloseOthers.GetLocalizedResource(),
			});
			dialog.PrimaryButtonText = Strings.MediaMind_OneIndexSwitch.GetLocalizedResource();
			dialog.CloseButtonText = Strings.MediaMind_OneIndexNotNow.GetLocalizedResource();
			dialog.PrimaryButtonClick += async (_, args) =>
			{
				// The dialog stays: it shows the work and then how it ended.
				args.Cancel = true;
				dialog.IsPrimaryButtonEnabled = false;
				dialog.CloseButtonText = string.Empty;
				body.Children.Clear();
				body.Children.Add(Waiting(Strings.MediaMind_OneIndexSwitching.GetLocalizedResource()));
				try
				{
					await LongPostAsync(api, "/v1/index/switch");
					body.Children.Clear();
					body.Children.Add(Text(Strings.MediaMind_OneIndexDone.GetLocalizedResource()));
					dialog.PrimaryButtonText = string.Empty;
				}
				catch (Exception ex)
				{
					App.Logger.LogWarning(ex, "MediaMind: the switch to one index failed");
					body.Children.Clear();
					body.Children.Add(Error(ex.Message));
					dialog.IsPrimaryButtonEnabled = true;
				}
				dialog.CloseButtonText = "Close".GetLocalizedResource();
			};
		}

		// Preview and switch read every index, far past the client's usual time limit.
		private static async Task<JsonElement> LongPostAsync(MediaMindApiClient api, string path)
		{
			using var http = new HttpClient { Timeout = Timeout.InfiniteTimeSpan };
			foreach (var header in api.DefaultHeaders)
				http.DefaultRequestHeaders.Add(header.Key, header.Value);
			using var response = await http.PostAsync(api.BuildUri(path), null);
			using var reply = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
			if (!response.IsSuccessStatusCode)
				throw new InvalidOperationException(reply.RootElement.TryGetProperty("detail", out var detail)
					? detail.ToString()
					: response.ReasonPhrase);
			return reply.RootElement.GetProperty("report").Clone();
		}

		private static async Task ListQuestionsAsync(MediaMindApiClient api, StackPanel body)
		{
			var questions = (await api.GetAsync("/v1/index/settle", MediaMindJsonContext.Default.SettleList, CancellationToken.None)).Items;
			var left = Text(string.Empty);
			body.Children.Add(left);
			void Count()
				=> left.Text = questions.Count == 0
					? Strings.MediaMind_OneIndexSettled.GetLocalizedResource()
					: string.Format(Strings.MediaMind_OneIndexToSettle.GetLocalizedResource(), questions.Count);
			Count();

			// A long list is answered from the top; the rest appear as it shrinks.
			var shown = 0;
			void ShowMore()
			{
				while (shown < Math.Min(10, questions.Count))
				{
					body.Children.Add(Question(api, questions[shown], body, row =>
					{
						questions.Remove(row);
						shown--;
						Count();
						ShowMore();
					}));
					shown++;
				}
			}
			ShowMore();
		}

		private static FrameworkElement Question(MediaMindApiClient api, SettleItem item, StackPanel body, Action<SettleItem> answered)
		{
			var panel = new StackPanel { Spacing = 8 };
			var faces = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
			var pictures = item.Picture is not null
				? [item.Picture]
				: item.Persons.Select(p => p.Picture).Where(p => p is not null).Take(4).ToList();
			foreach (var face in pictures)
			{
				var image = new Image { Width = 72, Height = 72, Stretch = Stretch.UniformToFill };
				faces.Children.Add(image);
				_ = LoadAsync(image, face!);
			}
			panel.Children.Add(faces);

			var first = item.Persons.FirstOrDefault()?.Name ?? string.Empty;
			panel.Children.Add(Text(item.Kind switch
			{
				"split_name" => string.Format(Strings.MediaMind_OneIndexAskSplit.GetLocalizedResource(), first),
				"two_names" or "face_named_two_ways" => Strings.MediaMind_OneIndexAskWho.GetLocalizedResource(),
				"name_against_no" => string.Format(Strings.MediaMind_OneIndexAskNo.GetLocalizedResource(), first),
				_ => item.Detail,
			}));

			var answers = new List<(string Label, string Answer)>();
			if (item.Answers.Contains("same"))
			{
				answers.Add((Strings.MediaMind_OneIndexSame.GetLocalizedResource(), "same"));
				answers.Add((Strings.MediaMind_OneIndexDifferent.GetLocalizedResource(), "different"));
			}
			else if (item.Answers.Contains("none"))
			{
				answers.AddRange(item.Persons.Select(p => (p.Name, p.Id.ToString())));
				answers.Add((Strings.MediaMind_OneIndexNeither.GetLocalizedResource(), "none"));
			}
			else
				answers.Add((Strings.MediaMind_OneIndexNoted.GetLocalizedResource(), "dismiss"));

			// One button a line: names can be long, and a row of them would be cut off.
			var buttons = new StackPanel { Spacing = 4 };
			panel.Children.Add(buttons);
			var failure = Error(string.Empty);
			failure.IsOpen = false;
			panel.Children.Add(failure);
			var row = new Border { Child = panel, Padding = new Thickness(0, 12, 0, 0) };
			foreach (var (label, answer) in answers)
			{
				var button = new Button
				{
					Content = new TextBlock { Text = label, TextTrimming = TextTrimming.CharacterEllipsis },
					HorizontalAlignment = HorizontalAlignment.Stretch,
				};
				button.Click += async (_, _) =>
				{
					buttons.IsHitTestVisible = false;
					failure.IsOpen = false;
					try
					{
						await api.PostAsync($"/v1/index/settle/{item.Id}", new SettleAnswer(answer),
							MediaMindJsonContext.Default.SettleAnswer, MediaMindJsonContext.Default.DictionaryStringBoolean, CancellationToken.None);
						body.Children.Remove(row);
						answered(item);
					}
					catch (Exception ex)
					{
						App.Logger.LogWarning(ex, "MediaMind: could not record an answer");
						failure.Message = ex.Message;
						failure.IsOpen = true;
						buttons.IsHitTestVisible = true;
					}
				};
				buttons.Children.Add(button);
			}
			return row;

			async Task LoadAsync(Image image, SettlePicture face)
			{
				try
				{
					image.Source = await (await api.GetBytesAsync(
						$"/v1/libraries/{face.LibraryId}/faces/{face.FaceId}/thumbnail?size=160", CancellationToken.None)).ToBitmapAsync();
				}
				catch (Exception ex)
				{
					App.Logger.LogWarning(ex, "MediaMind: no picture for a face");
				}
			}
		}

		private static TextBlock Text(string text)
			=> new() { Text = text, TextWrapping = TextWrapping.Wrap };

		private static StackPanel Waiting(string text)
			=> new()
			{
				Orientation = Orientation.Horizontal,
				Spacing = 12,
				Children = { new ProgressRing { IsActive = true, Width = 20, Height = 20 }, Text(text) },
			};

		private static InfoBar Error(string message)
			=> new() { IsOpen = true, IsClosable = false, Severity = InfoBarSeverity.Error, Message = message };
	}
}
