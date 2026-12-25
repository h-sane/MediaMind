// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Automation.Peers;
using Microsoft.UI.Xaml.Automation.Provider;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using System.IO.Pipes;
using System.Text.Json.Nodes;
using Windows.Graphics.Imaging;
using Windows.Storage.Streams;

namespace Files.App.Services.MediaMind
{
	// The automation channel: an agent, or the `mediamind app` command, drives the app from outside
	// without touching the screen. One JSON object per line arrives on a named pipe of this Windows
	// user only, and runs on the UI thread against the app's own controls through their automation
	// peers. Nothing goes through Windows input: the window is never activated, focused or brought
	// to the front, so the person keeps working in other windows (or in another MediaMind).
	internal static class MediaMindAutomation
	{
		public const string PipePrefix = "MediaMind.Automation.";

		private const int MaxElements = 400;

		private static ILogger Logger => Ioc.Default.GetRequiredService<ILogger<App>>();

		public static void Start()
		{
			string name;
			try
			{
				name = PipePrefix + Windows.ApplicationModel.Package.Current.Id.Name;
			}
			catch (Exception)
			{
				name = PipePrefix + "Unpackaged";
			}
			_ = Task.Run(() => ListenAsync(name));
		}

		private static async Task ListenAsync(string name)
		{
			Logger.LogInformation("Automation channel: listening on pipe {Name}", name);
			while (true)
			{
				NamedPipeServerStream pipe;
				try
				{
					pipe = new NamedPipeServerStream(name, PipeDirection.InOut, NamedPipeServerStream.MaxAllowedServerInstances,
						PipeTransmissionMode.Byte, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
					await pipe.WaitForConnectionAsync();
				}
				catch (Exception ex)
				{
					Logger.LogError(ex, "Automation channel stopped");
					return;
				}
				_ = ServeAsync(pipe);
			}
		}

		private static async Task ServeAsync(NamedPipeServerStream pipe)
		{
			try
			{
				using (pipe)
				{
					var reader = new SystemIO.StreamReader(pipe);
					var writer = new SystemIO.StreamWriter(pipe) { AutoFlush = true };
					string? line;
					while ((line = await reader.ReadLineAsync()) is not null)
					{
						JsonObject reply;
						try
						{
							var request = JsonNode.Parse(line) as JsonObject ?? throw new InvalidOperationException("Send one JSON object per line.");
							var command = (string?)request["command"] ?? string.Empty;
							Logger.LogInformation("Automation: {Command}", command);
							reply = await OnUiThreadAsync(() => RunAsync(command, request));
							reply["ok"] = true;
						}
						catch (Exception ex)
						{
							Logger.LogWarning("Automation command failed: {Error}", ex.Message);
							reply = new JsonObject { ["ok"] = false, ["error"] = ex.Message };
						}
						await writer.WriteLineAsync(reply.ToJsonString());
					}
				}
			}
			// The caller went away mid-reply.
			catch (SystemIO.IOException)
			{
			}
		}

		private static Task<JsonObject> OnUiThreadAsync(Func<Task<JsonObject>> work)
		{
			var done = new TaskCompletionSource<JsonObject>();
			var queued = MainWindow.Instance.DispatcherQueue.TryEnqueue(async () =>
			{
				try
				{
					done.SetResult(await work());
				}
				catch (Exception ex)
				{
					done.SetException(ex);
				}
			});
			if (!queued)
				done.SetException(new InvalidOperationException("The app is closing."));
			return done.Task;
		}

		private static async Task<JsonObject> RunAsync(string command, JsonObject request)
		{
			switch (command)
			{
				case "tabs":
					return Tabs();
				case "open":
					var address = (string?)request["path"] ?? throw new InvalidOperationException("open needs a path or a MediaMind page address.");
					await NavigationHelpers.AddNewTabByParamAsync(typeof(ShellPanesPage), new PaneNavigationArguments { LeftPaneNavPathParam = address });
					return new JsonObject { ["tab"] = App.AppModel.TabStripSelectedIndex };
				case "select":
					App.AppModel.TabStripSelectedIndex = Index(request);
					return Tabs();
				case "close":
					var tab = MainPageViewModel.AppInstances[Index(request)];
					var bar = ((MainWindow.Instance.Content as Frame)?.Content as MainPage)?.ViewModel.MultitaskingControls.FirstOrDefault()
						?? throw new InvalidOperationException("The tab bar isn't ready.");
					bar.CloseTab(tab);
					return Tabs();
				case "find":
					return Find((string?)request["text"] ?? string.Empty);
				// A menu command by its code ("command:IgnoreFolder"), on what is selected: menus only open under the mouse.
				case "invoke" when ((string?)request["target"])?.StartsWith("command:", StringComparison.Ordinal) == true:
					var code = ((string?)request["target"])!["command:".Length..];
					var action = Ioc.Default.GetRequiredService<ICommandManager>()[code];
					if (action.Code == CommandCodes.None || !action.IsExecutable)
						throw new InvalidOperationException($"The command '{code}' can't run on what is selected now.");
					// Not awaited: it may open a window that the next commands answer.
					_ = action.ExecuteAsync();
					return new JsonObject { ["did"] = "started " + action.Code };
				case "invoke":
					return new JsonObject { ["did"] = Invoke(Target(request)) };
				// What a click on a tile does (it opens), where invoke only selects it.
				case "click":
					return new JsonObject { ["did"] = Click(Target(request)) };
				case "set":
					return new JsonObject { ["did"] = Set(Target(request, toSet: true), (string?)request["value"] ?? string.Empty) };
				case "shot":
					return await ShotAsync((string?)request["out"] ?? throw new InvalidOperationException("shot needs an out path."));
				default:
					throw new InvalidOperationException($"Unknown command '{command}'. Commands: tabs, open, select, close, find, invoke, click, set, shot.");
			}
		}

		private static int Index(JsonObject request)
		{
			var index = (int?)request["tab"] ?? throw new InvalidOperationException("Give the tab number (from tabs).");
			if (index < 0 || index >= MainPageViewModel.AppInstances.Count)
				throw new InvalidOperationException($"There is no tab {index}.");
			return index;
		}

		private static JsonObject Tabs()
		{
			var list = new JsonArray();
			for (var i = 0; i < MainPageViewModel.AppInstances.Count; i++)
			{
				var tab = MainPageViewModel.AppInstances[i];
				var parameter = tab.NavigationParameter?.NavigationParameter;
				var address = parameter as string;
				var panes = parameter as PaneNavigationArguments;
				if (panes is not null)
					address = panes.LeftPaneNavPathParam;
				list.Add(new JsonObject
				{
					["tab"] = i,
					["title"] = tab.Header,
					["address"] = address,
					["selected"] = i == App.AppModel.TabStripSelectedIndex,
				});
			}
			return new JsonObject { ["tabs"] = list };
		}

		// What is on screen now: the window's content and any open dialog or flyout.
		private static IEnumerable<UIElement> Roots()
		{
			foreach (var content in Files.App.Utils.MediaMind.MediaMindWindows.OpenViews.Prepend(MainWindow.Instance.Content).OfType<UIElement>())
			{
				yield return content;
				foreach (var popup in VisualTreeHelper.GetOpenPopupsForXamlRoot(content.XamlRoot))
					if (popup.Child is UIElement child)
						yield return child;
			}
		}

		// Shown elements only: a collapsed part of the page is not walked.
		private static IEnumerable<FrameworkElement> Shown(UIElement root)
		{
			var stack = new Stack<DependencyObject>();
			stack.Push(root);
			while (stack.Count > 0)
			{
				var node = stack.Pop();
				var ui = node as UIElement;
				if (ui is not null && ui.Visibility == Visibility.Collapsed)
					continue;
				var element = node as FrameworkElement;
				if (element is not null && element.ActualWidth > 0 && element.ActualHeight > 0)
					yield return element;
				var count = VisualTreeHelper.GetChildrenCount(node);
				for (var i = count - 1; i >= 0; i--)
					stack.Push(VisualTreeHelper.GetChild(node, i));
			}
		}

		private static string Id(FrameworkElement element)
		{
			var id = AutomationProperties.GetAutomationId(element);
			return string.IsNullOrEmpty(id) ? element.Name : id;
		}

		private static string Label(FrameworkElement element)
		{
			var name = AutomationProperties.GetName(element);
			if (!string.IsNullOrEmpty(name))
				return name;
			if (element is TextBlock text)
				return text.Text;
			if (element is Control)
				return FrameworkElementAutomationPeer.FromElement(element)?.GetName() ?? string.Empty;
			return string.Empty;
		}

		private static JsonObject Find(string filter)
		{
			var list = new JsonArray();
			foreach (var root in Roots())
			{
				foreach (var element in Shown(root))
				{
					if (!(element is Control || element is TextBlock || element is Image))
						continue;
					var id = Id(element);
					var label = Label(element);
					if (id.Length == 0 && label.Length == 0)
						continue;
					if (filter.Length > 0 && !id.Contains(filter, StringComparison.OrdinalIgnoreCase) && !label.Contains(filter, StringComparison.OrdinalIgnoreCase))
						continue;
					var origin = element.TransformToVisual(root).TransformPoint(new Windows.Foundation.Point(0, 0));
					list.Add(new JsonObject
					{
						["id"] = id,
						["label"] = label,
						["type"] = element.GetType().Name,
						["x"] = Math.Round(origin.X),
						["y"] = Math.Round(origin.Y),
						["width"] = Math.Round(element.ActualWidth),
						["height"] = Math.Round(element.ActualHeight),
						["enabled"] = IsEnabled(element),
					});
					if (list.Count >= MaxElements)
						return new JsonObject { ["elements"] = list, ["more"] = true };
				}
			}
			return new JsonObject { ["elements"] = list };
		}

		private static bool IsEnabled(FrameworkElement element)
		{
			var control = element as Control;
			return control is null || control.IsEnabled;
		}

		// The first shown control whose automation id, name or label is exactly this text.
		private static FrameworkElement Target(JsonObject request, bool toSet = false)
		{
			var target = (string?)request["target"] ?? throw new InvalidOperationException("Give a target: an id or a label from find.");
			FrameworkElement? first = null;
			foreach (var root in Roots())
				foreach (var element in Shown(root))
					if (element is Control && (Id(element) == target || Label(element) == target))
					{
						// A button (or, to set, what takes a value) wins over a sidebar row or list item of the same name.
						if (toSet ? element is TextBox or ComboBox : element is Microsoft.UI.Xaml.Controls.Primitives.ButtonBase)
							return element;
						first ??= element;
					}
			return first ?? throw new InvalidOperationException($"Nothing on screen is called '{target}'.");
		}

		private static AutomationPeer Peer(FrameworkElement element)
			=> FrameworkElementAutomationPeer.CreatePeerForElement(element)
				?? throw new InvalidOperationException($"'{Id(element)}' can't be driven.");

		private static string Invoke(FrameworkElement element)
		{
			if (!IsEnabled(element))
				throw new InvalidOperationException($"'{Id(element)}' is disabled.");
			var peer = Peer(element);
			if (peer.GetPattern(PatternInterface.Invoke) is IInvokeProvider invoke)
			{
				invoke.Invoke();
				return "invoked";
			}
			if (peer.GetPattern(PatternInterface.Toggle) is IToggleProvider toggle)
			{
				toggle.Toggle();
				return "toggled to " + toggle.ToggleState;
			}
			if (peer.GetPattern(PatternInterface.SelectionItem) is ISelectionItemProvider item)
			{
				item.Select();
				return "selected";
			}
			if (peer.GetPattern(PatternInterface.ExpandCollapse) is IExpandCollapseProvider expand)
			{
				expand.Expand();
				return "expanded";
			}
			// A list row's own peer has no selection pattern (its data item's has): select the row.
			if (element is Microsoft.UI.Xaml.Controls.Primitives.SelectorItem row)
			{
				row.IsSelected = true;
				return "selected";
			}
			throw new InvalidOperationException($"'{Id(element)}' can't be pressed.");
		}

		private static string Click(FrameworkElement element)
		{
			var list = (element as Microsoft.UI.Xaml.Controls.Primitives.SelectorItem is null ? null : ItemsControl.ItemsControlFromItemContainer(element)) as ListViewBase;
			if (list is null || !list.IsItemClickEnabled)
				return Invoke(element);
			var item = list.ItemFromContainer(element);
			ItemAutomationPeer peer;
			if (list is GridView)
				peer = new GridViewItemDataAutomationPeer(item, (GridViewAutomationPeer)Peer(list));
			else
				peer = new ListViewItemDataAutomationPeer(item, (ListViewBaseAutomationPeer)Peer(list));
			if (peer.GetPattern(PatternInterface.Invoke) is not IInvokeProvider invoke)
				throw new InvalidOperationException($"'{Label(element)}' can't be clicked.");
			invoke.Invoke();
			return "clicked";
		}

		private static string Set(FrameworkElement element, string value)
		{
			// A text box's own peer offers no value to set.
			if (element is TextBox box)
			{
				box.Text = value;
				return "text set";
			}
			// A list of texts to pick from, by the text.
			if (element is ComboBox combo)
			{
				var index = combo.Items.ToList().FindIndex(i => i is string text && text.Equals(value, StringComparison.CurrentCultureIgnoreCase));
				if (index < 0)
					throw new InvalidOperationException($"'{Id(element)}' has no choice '{value}'.");
				combo.SelectedIndex = index;
				return "picked " + combo.Items[index];
			}
			// Something that scrolls, by how far down it is.
			if ((element as ScrollViewer ?? (element is ListViewBase ? Shown(element).OfType<ScrollViewer>().FirstOrDefault() : null)) is ScrollViewer scroller
				&& double.TryParse(value, System.Globalization.CultureInfo.InvariantCulture, out var down))
			{
				scroller.ChangeView(null, down, null, true);
				return $"scrolled to {down} of {scroller.ScrollableHeight:0}";
			}
			var peer = Peer(element);
			if (peer.GetPattern(PatternInterface.RangeValue) is IRangeValueProvider range && double.TryParse(value, System.Globalization.CultureInfo.InvariantCulture, out var number))
			{
				range.SetValue(number);
				return "value " + range.Value;
			}
			if (peer.GetPattern(PatternInterface.Value) is IValueProvider text)
			{
				text.SetValue(value);
				return "text set";
			}
			throw new InvalidOperationException($"'{Id(element)}' takes no value.");
		}

		// The app's own drawing of its window, made by the app itself: no screen capture, so
		// other windows on top don't matter. A minimised window isn't drawn and fails.
		private static async Task<JsonObject> ShotAsync(string outPath)
		{
			// A window MediaMind opened on top of the main one is the one worth seeing.
			if ((Files.App.Utils.MediaMind.MediaMindWindows.OpenViews.LastOrDefault() ?? MainWindow.Instance.Content) is not UIElement root)
				throw new InvalidOperationException("The window has no content yet.");
			var bitmap = new RenderTargetBitmap();
			await bitmap.RenderAsync(root);
			var pixels = await bitmap.GetPixelsAsync();
			var data = new byte[pixels.Length];
			using (var reader = DataReader.FromBuffer(pixels))
				reader.ReadBytes(data);
			using var stream = new InMemoryRandomAccessStream();
			var dpi = (root.XamlRoot?.RasterizationScale ?? 1) * 96;
			var encoder = await BitmapEncoder.CreateAsync(BitmapEncoder.PngEncoderId, stream);
			// The window's see-through backdrop isn't part of the drawing: flatten it to solid.
			encoder.SetPixelData(BitmapPixelFormat.Bgra8, BitmapAlphaMode.Ignore, (uint)bitmap.PixelWidth, (uint)bitmap.PixelHeight, dpi, dpi, data);
			await encoder.FlushAsync();
			var png = new byte[stream.Size];
			using (var input = new DataReader(stream.GetInputStreamAt(0)))
			{
				await input.LoadAsync((uint)stream.Size);
				input.ReadBytes(png);
			}
			var folder = SystemIO.Path.GetDirectoryName(outPath);
			if (!string.IsNullOrEmpty(folder))
				SystemIO.Directory.CreateDirectory(folder);
			await SystemIO.File.WriteAllBytesAsync(outPath, png);
			return new JsonObject { ["out"] = outPath, ["width"] = bitmap.PixelWidth, ["height"] = bitmap.PixelHeight };
		}
	}
}
