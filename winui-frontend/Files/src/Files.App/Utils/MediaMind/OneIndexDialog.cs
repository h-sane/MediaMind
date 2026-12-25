// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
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

			var showing = dialog.ShowOrSkipAsync();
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
				var questions = (await api.GetAsync("/v1/index/settle", MediaMindJsonContext.Default.SettleList, CancellationToken.None)).Items;
				body.Children.Add(Text(questions.Count == 0
					? Strings.MediaMind_OneIndexSettled.GetLocalizedResource()
					: string.Format(Strings.MediaMind_OneIndexToSettle.GetLocalizedResource(), questions.Count)));
				if (questions.Count > 0)
				{
					dialog.PrimaryButtonText = Strings.MediaMind_OneIndexAnswer.GetLocalizedResource();
					dialog.DefaultButton = ContentDialogButton.Primary;
					dialog.PrimaryButtonClick += (_, _) => MediaMindWindows.ShowToSettle(api, questions);
				}
				return;
			}

			body.Children.Insert(0, Text(Strings.MediaMind_OneIndexWhat.GetLocalizedResource()));
			var preview = await LongPostAsync(api, "/v1/index/preview");
			body.Children.Remove(waiting);

			AddCounts(body, preview);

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

		// The engine's report is written for the command line; only its totals are shown here.
		private static void AddCounts(StackPanel body, JsonElement report)
		{
			var counts = new Grid { ColumnSpacing = 24, RowSpacing = 4 };
			counts.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
			counts.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
			void Row(string label, long value)
			{
				var row = counts.RowDefinitions.Count;
				counts.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
				var name = Text(label);
				var number = Text(value.ToString("N0"));
				number.HorizontalAlignment = HorizontalAlignment.Right;
				Grid.SetRow(name, row);
				Grid.SetRow(number, row);
				Grid.SetColumn(number, 1);
				counts.Children.Add(name);
				counts.Children.Add(number);
			}
			// "1200 rows -> 1100 files": the number after the arrow is what ends up in the one index.
			long Total(string key)
				=> long.Parse(report.GetProperty(key).GetString()!.Split("-> ")[1].Split(' ')[0]);

			Row(Strings.MediaMind_OneIndexFolders.GetLocalizedResource(), report.GetProperty("folders_with_an_index").GetInt64());
			Row(Strings.MediaMind_OneIndexFiles.GetLocalizedResource(), Total("files"));
			Row(Strings.MediaMind_OneIndexFaces.GetLocalizedResource(), Total("faces"));
			Row(Strings.MediaMind_OneIndexPeople.GetLocalizedResource(), Total("people"));
			body.Children.Add(counts);

			long questions = 0;
			foreach (var line in report.EnumerateObject())
				if (line.Name.StartsWith("to settle: ", StringComparison.Ordinal))
					questions += line.Value.GetInt64();
			if (questions > 0)
				body.Children.Add(Text(string.Format(Strings.MediaMind_OneIndexQuestions.GetLocalizedResource(), questions)));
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
