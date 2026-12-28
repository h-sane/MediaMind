// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Files.App.Data.Contracts;
using Files.App.Services.MediaMind;
using Files.App.ViewModels.UserControls.MediaMind;

namespace Files.App.Actions
{
	// MediaMind: watch the current folder and its subfolders, so new pictures and videos are
	// checked as they arrive (docs/WATCHDOG_PLAN.md D1). Lit while the folder is watched, itself
	// or as part of a watched folder above it. The result shows on the activity strip.
	[GeneratedRichCommand]
	sealed partial class WatchFolderAction : ObservableObject, IToggleAction
	{
		private readonly IContentPageContext _context;
		private readonly IMediaMindEngineService _engine;
		private WatchStatus? _status;
		private int _version;
		private string? _target;

		public string Label
			=> Strings.MediaMind_WatchCommand.GetLocalizedResource();

		public string Description
			=> Strings.MediaMind_WatchCommandDescription.GetLocalizedResource();

		public bool IsOn
			=> _status != null && (_status.Watched || _status.CoveredBy != null);

		public bool IsExecutable
			=> _status != null;

		// Who's who, Duplicates and the Studio load no folder: their address names it.
		private string? Target
		{
			get
			{
				var address = Utils.MediaMind.MediaMindPages.CurrentAddress(_context.ShellPage);
				return Utils.MediaMind.MediaMindPages.IsAboutFolder(address) ? address : _context.Folder?.ItemPath;
			}
		}

		public WatchFolderAction()
		{
			_context = Ioc.Default.GetRequiredService<IContentPageContext>();
			_engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();

			_context.PropertyChanged += Context_PropertyChanged;
			Utils.MediaMind.WatchedFolders.Changed += (_, _) => MainWindow.Instance.DispatcherQueue.TryEnqueue(() => _ = RefreshAsync());
		}

		public async Task ExecuteAsync(object? parameter = null)
		{
			var status = _status;
			if (status == null)
				return;
			var strip = Ioc.Default.GetRequiredService<ScanActivityViewModel>();
			if (status.CoveredBy != null && !status.Watched)
			{
				strip.ShowCovered(status);
				OnPropertyChanged(nameof(IsOn));
				return;
			}
			// Turning it on asks what to look for and which folders inside to watch; Cancel leaves the button as it was.
			if (status.Watched)
				await strip.SetWatchAsync(status.Path, false);
			else if (await Utils.MediaMind.FolderChoicesDialog.ShowAsync(status.Path, Utils.MediaMind.FolderChoicesFor.Watch) is { } chosen)
				await strip.SetWatchAsync(status.Path, true, faces: chosen.Faces, check: true);
			OnPropertyChanged(nameof(IsOn));
		}

		private async Task RefreshAsync()
		{
			var version = ++_version;
			var target = _target = Target;
			var folderPath = Utils.MediaMind.MediaMindPages.IsAboutFolder(target)
				? await Utils.MediaMind.MediaMindPages.BaseFolderAsync(target!)
				: target;
			WatchStatus? status = null;
			if (!string.IsNullOrWhiteSpace(folderPath) && await _engine.EnsureStartedAsync(CancellationToken.None) && _engine.Api != null)
			{
				try
				{
					status = await _engine.Api.Libraries.WatchStatusAsync(Utils.MediaMind.MediaMindPaths.Canonical(folderPath));
				}
				// Engine busy or gone: the button stays disabled until the next folder change.
				catch (Exception ex)
				{
					Ioc.Default.GetRequiredService<ILogger<App>>().LogWarning(ex, "MediaMind: watch status check failed");
				}
			}
			if (version != _version)
				return;
			_status = status;
			OnPropertyChanged(nameof(IsOn));
			OnPropertyChanged(nameof(IsExecutable));
		}

		private void Context_PropertyChanged(object? sender, PropertyChangedEventArgs e)
		{
			if (e.PropertyName == nameof(IContentPageContext.Folder) || Target != _target)
				_ = RefreshAsync();
		}
	}
}
