// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.Shared.Helpers;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media.Imaging;

namespace Files.App.Views.MediaMind
{
	// "Copy found" (WATCHDOG_PLAN D11): a file that arrived in a watched folder is already kept
	// elsewhere. Both pictures side by side, Remove this copy (asks first, Recycle Bin), Keep both,
	// Open folder, each showing its pending, done and failed state in the window.
	public sealed partial class CopyFoundView : UserControl
	{
		private const string DeleteWithoutAskingKey = "MediaMind.CopyFound.DeleteWithoutAsking";
		private static readonly TimeSpan CloseAfterDone = TimeSpan.FromSeconds(2.5);

		private readonly IMediaMindEngineService engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
		private InboxCopy? copy;

		public event EventHandler? CloseRequested;

		public CopyFoundView()
		{
			InitializeComponent();
			BusyText.Text = Strings.MediaMindWatchCopyLoading.GetLocalizedResource();
		}

		public async Task LoadAsync(long copyId)
		{
			try
			{
				if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is null)
				{
					ShowError(Strings.MediaMindWatchCopyEngineDown.GetLocalizedResource());
					return;
				}

				var inbox = await engine.Api.Inbox.GetAsync();
				copy = inbox.Copies.FirstOrDefault(c => c.Id == copyId);
				if (copy is null)
				{
					BusyPanel.Visibility = Visibility.Collapsed;
					HeadlineText.Text = Strings.MediaMindWatchCopyGone.GetLocalizedResource();
					return;
				}

				var isVideo = FileExtensionHelpers.IsVideoFile(SystemIO.Path.GetExtension(copy.Path));
				HeadlineText.Text = string.Format((isVideo ? Strings.MediaMindWatchCopyHeadlineVideo : Strings.MediaMindWatchCopyHeadline).GetLocalizedResource(), copy.OtherFolder);
				NewFolderText.Text = string.Format(Strings.MediaMindWatchCopyNewIn.GetLocalizedResource(), FolderName(copy.Path));
				NewFileText.Text = Describe(copy.Path);
				OtherFolderText.Text = string.Format(Strings.MediaMindWatchCopyAlreadyIn.GetLocalizedResource(), copy.OtherFolder);
				OtherFileText.Text = Describe(copy.OtherPath);
				NewVideoBadge.Visibility = isVideo ? Visibility.Visible : Visibility.Collapsed;
				OtherVideoBadge.Visibility = FileExtensionHelpers.IsVideoFile(SystemIO.Path.GetExtension(copy.OtherPath)) ? Visibility.Visible : Visibility.Collapsed;

				SetButtonsEnabled(true);
				BusyPanel.Visibility = Visibility.Collapsed;

				await Task.WhenAll(
					LoadPictureAsync(engine.Api, copy.Path, NewImage, NewPlaceholder),
					LoadPictureAsync(engine.Api, copy.OtherPath, OtherImage, OtherPlaceholder));
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "The copy could not be loaded.");
				ShowError(ex.Message);
			}
		}

		private async void RemoveButton_Click(object sender, RoutedEventArgs e)
		{
			if (copy is null || engine.Api is null)
				return;

			var toBin = DeleteConfirmation.IsSkipped(DeleteWithoutAskingKey)
				|| await Ioc.Default.GetRequiredService<IStorageTrashBinService>().CanGoTrashBin(copy.Path);
			if (!await DeleteConfirmation.ConfirmAsync(XamlRoot, [copy.Path], toBin, DeleteWithoutAskingKey))
				return;

			var api = engine.Api;
			var id = copy.Id;
			await RunAsync(
				Strings.MediaMindWatchCopyRemoving.GetLocalizedResource(),
				() => api.Inbox.RemoveCopyAsync(id),
				string.Format(Strings.MediaMindWatchCopyRemoved.GetLocalizedResource(), copy.OtherFolder));
		}

		private async void KeepButton_Click(object sender, RoutedEventArgs e)
		{
			if (copy is null || engine.Api is null)
				return;

			var api = engine.Api;
			var id = copy.Id;
			await RunAsync(
				Strings.MediaMindWatchCopyKeeping.GetLocalizedResource(),
				() => api.Inbox.KeepCopyAsync(id),
				Strings.MediaMindWatchCopyKept.GetLocalizedResource());
		}

		private async void OpenFolderButton_Click(object sender, RoutedEventArgs e)
		{
			if (copy is null)
				return;

			try
			{
				await MediaMindWindows.ShowFileInFolderAsync(copy.Path);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "The copy's folder could not be opened.");
				ShowError(ex.Message);
			}
		}

		private void Escape_Invoked(KeyboardAccelerator sender, KeyboardAcceleratorInvokedEventArgs args)
		{
			args.Handled = true;
			CloseRequested?.Invoke(this, EventArgs.Empty);
		}

		private async Task RunAsync(string pending, Func<Task<InboxActionResult>> action, string done)
		{
			SetButtonsEnabled(false);
			ErrorText.Visibility = Visibility.Collapsed;
			BusyText.Text = pending;
			BusyPanel.Visibility = Visibility.Visible;
			try
			{
				var result = await action();
				if (result.Status is "error" or "failed")
				{
					ShowError(string.IsNullOrEmpty(result.Detail) ? result.Status : result.Detail);
					SetButtonsEnabled(true);
					return;
				}

				BusyPanel.Visibility = Visibility.Collapsed;
				DoneText.Text = done;
				DoneText.Visibility = Visibility.Visible;
				_ = Ioc.Default.GetRequiredService<SuggestionsViewModel>().RefreshAsync();

				await Task.Delay(CloseAfterDone);
				CloseRequested?.Invoke(this, EventArgs.Empty);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "The copy action failed.");
				ShowError(ex.Message);
				SetButtonsEnabled(true);
			}
		}

		private void ShowError(string message)
		{
			BusyPanel.Visibility = Visibility.Collapsed;
			ErrorText.Text = string.Format(Strings.MediaMindWatchCopyError.GetLocalizedResource(), message);
			ErrorText.Visibility = Visibility.Visible;
		}

		private void SetButtonsEnabled(bool enabled)
		{
			RemoveButton.IsEnabled = enabled;
			KeepButton.IsEnabled = enabled;
			OpenFolderButton.IsEnabled = enabled;
		}

		private static async Task LoadPictureAsync(MediaMindApiClient api, string path, Image image, FrameworkElement placeholder)
		{
			BitmapImage? bitmap = null;
			try
			{
				bitmap = await (await FileThumbnails.GetAsync(api, path, 1024, CancellationToken.None)).ToBitmapAsync();
			}
			catch (Exception ex)
			{
				App.Logger.LogDebug(ex, "A copy's picture could not be loaded.");
			}

			if (bitmap is null)
				placeholder.Visibility = Visibility.Visible;
			else
				image.Source = bitmap;
		}

		private static string FolderName(string path)
		{
			var folder = SystemIO.Path.GetDirectoryName(path);
			return string.IsNullOrEmpty(folder) ? path : SystemIO.Path.GetFileName(folder.TrimEnd('\\'));
		}

		// "IMG_2041.jpg, 2.4 MB"; a file that is gone says so.
		private static string Describe(string path)
		{
			var name = SystemIO.Path.GetFileName(path);
			try
			{
				var info = new SystemIO.FileInfo(path);
				return info.Exists
					? string.Format(Strings.MediaMindWatchCopyFileAndSize.GetLocalizedResource(), name, info.Length.ToSizeString())
					: string.Format(Strings.MediaMindWatchCopyFileMissing.GetLocalizedResource(), name);
			}
			catch (Exception)
			{
				return name;
			}
		}
	}
}
