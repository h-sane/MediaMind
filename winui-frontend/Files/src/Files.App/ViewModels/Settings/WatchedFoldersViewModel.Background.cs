// Copyright (c) Files Community
// Licensed under the MIT License.

using Windows.ApplicationModel;

namespace Files.App.ViewModels.Settings
{
	// "In the background" (WATCHDOG_PLAN D10, D11): start at Windows sign-in, keep running in the
	// tray when the window is closed, and the two kinds of arrival notifications.
	public sealed partial class WatchedFoldersViewModel
	{
		private readonly IGeneralSettingsService generalSettings = Ioc.Default.GetRequiredService<IGeneralSettingsService>();

		private bool startAtSignIn;
		public bool StartAtSignIn
		{
			get => startAtSignIn;
			set
			{
				if (SetProperty(ref startAtSignIn, value))
					_ = ApplyStartAtSignInAsync(value);
			}
		}

		// Off when Task Manager or a policy decides; the note then says where to change it.
		private bool canChangeStartAtSignIn;
		public bool CanChangeStartAtSignIn
		{
			get => canChangeStartAtSignIn;
			private set => SetProperty(ref canChangeStartAtSignIn, value);
		}

		private string startAtSignInNote = string.Empty;
		public string StartAtSignInNote
		{
			get => startAtSignInNote;
			private set
			{
				if (SetProperty(ref startAtSignInNote, value))
					OnPropertyChanged(nameof(HasStartAtSignInNote));
			}
		}

		public bool HasStartAtSignInNote => StartAtSignInNote.Length > 0;

		public bool KeepRunning
		{
			get => generalSettings.LeaveAppRunning;
			set
			{
				if (value != generalSettings.LeaveAppRunning)
				{
					generalSettings.LeaveAppRunning = value;
					OnPropertyChanged();
				}
			}
		}

		public bool NotifyCopies
		{
			get => generalSettings.MediaMindNotifyCopies;
			set
			{
				if (value != generalSettings.MediaMindNotifyCopies)
				{
					generalSettings.MediaMindNotifyCopies = value;
					OnPropertyChanged();
				}
			}
		}

		public bool NotifyArrivals
		{
			get => generalSettings.MediaMindNotifyArrivals;
			set
			{
				if (value != generalSettings.MediaMindNotifyArrivals)
				{
					generalSettings.MediaMindNotifyArrivals = value;
					OnPropertyChanged();
				}
			}
		}

		private async Task LoadStartAtSignInAsync()
			=> ShowStartupState(await MediaMindStartup.ReadStateAsync());

		private async Task ApplyStartAtSignInAsync(bool enabled)
			=> ShowStartupState(await MediaMindStartup.SetAsync(enabled));

		private void ShowStartupState(StartupTaskState state)
		{
			startAtSignIn = state == StartupTaskState.Enabled || state == StartupTaskState.EnabledByPolicy;
			OnPropertyChanged(nameof(StartAtSignIn));
			CanChangeStartAtSignIn = state == StartupTaskState.Enabled || state == StartupTaskState.Disabled;
			StartAtSignInNote = state switch
			{
				StartupTaskState.DisabledByUser => Strings.MediaMindWatchStartupOffInTaskManager.GetLocalizedResource(),
				StartupTaskState.DisabledByPolicy => Strings.MediaMindWatchStartupOffByPolicy.GetLocalizedResource(),
				StartupTaskState.EnabledByPolicy => Strings.MediaMindWatchStartupOnByPolicy.GetLocalizedResource(),
				_ => string.Empty,
			};
		}
	}
}
