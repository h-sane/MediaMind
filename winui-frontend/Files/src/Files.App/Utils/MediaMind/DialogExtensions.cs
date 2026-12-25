// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml.Controls;
using System.Runtime.InteropServices;

namespace Files.App.Utils.MediaMind
{
	internal static class DialogExtensions
	{
		// A window shows one dialog at a time, and asking for a second one throws. From a click handler
		// that closes the app, so the second one counts as cancelled. The dialog keeps its own window.
		public static async Task<ContentDialogResult> ShowOrSkipAsync(this ContentDialog dialog)
		{
			try
			{
				return await dialog.ShowAsync();
			}
			catch (COMException ex)
			{
				App.Logger?.LogWarning(ex, "MediaMind: a dialog was not shown, another one is open");
				return ContentDialogResult.None;
			}
		}
	}
}
