// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Sentry;
using System.Drawing;
using System.Runtime.InteropServices;
using Windows.ApplicationModel;
using Windows.Foundation;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.UI.Shell;
using Windows.Win32.UI.WindowsAndMessaging;

namespace Files.App.Utils.Taskbar
{
	/// <summary>
	/// Represents a tray icon of Notification Area so-called System Tray.
	/// </summary>
	public sealed partial class SystemTrayIcon : IDisposable
	{
		// Constants

		private const uint WM_FILES_UNIQUE_MESSAGE = 2048u;
		private const uint WM_FILES_CONTEXTMENU_OPEN = 1u;
		private const uint WM_FILES_CONTEXTMENU_RESTART = 2u;
		private const uint WM_FILES_CONTEXTMENU_QUIT = 3u;
		private const uint WM_FILES_CONTEXTMENU_SUGGESTIONS = 4u;

		// Fields

		private readonly static Guid _trayIconGuid = AppLifecycleHelper.AppEnvironment switch
		{
			AppEnvironment.Dev => new Guid("684F2832-AC2B-4630-98C2-73D6AEBD4001"),
			AppEnvironment.SideloadPreview => new Guid("684F2832-AC2B-4630-98C2-73D6AEBD4002"),
			AppEnvironment.StorePreview => new Guid("684F2832-AC2B-4630-98C2-73D6AEBD4003"),
			AppEnvironment.SideloadStable => new Guid("684F2832-AC2B-4630-98C2-73D6AEBD4004"),
			AppEnvironment.StoreStable => new Guid("684F2832-AC2B-4630-98C2-73D6AEBD4005"),
			_ => new Guid("684F2832-AC2B-4630-98C2-73D6AEBD4001")
		};


		private readonly SystemTrayIconWindow _IconWindow;

		private readonly uint _taskbarRestartMessageId;

		private bool _notifyIconCreated;

		private DateTime _lastLaunchDate;

		private readonly SuggestionsViewModel? _suggestions;

		// Properties

		public Guid Id { get; private set; }

		private bool _IsVisible;
		public bool IsVisible
		{
			get
			{
				return _IsVisible;
			}
			private set
			{
				if (_IsVisible != value)
				{
					_IsVisible = value;

					if (!value)
						DeleteNotifyIcon();
					else
						CreateOrModifyNotifyIcon();
				}
			}
		}

		private string _Tooltip;
		public string Tooltip
		{
			get
			{
				return _Tooltip;
			}
			set
			{
				if (_Tooltip != value)
				{
					_Tooltip = value;

					CreateOrModifyNotifyIcon();
				}
			}
		}

		private Icon _Icon;
		public Icon Icon
		{
			get
			{
				return _Icon;
			}
			set
			{
				if (_Icon != value)
				{
					_Icon = value;

					CreateOrModifyNotifyIcon();
				}
			}
		}

		private Rect Position
		{
			get
			{
				if (!IsVisible)
					return default;

				NOTIFYICONIDENTIFIER identifier = default;
				identifier.cbSize = (uint)Marshal.SizeOf<NOTIFYICONIDENTIFIER>();
				identifier.hWnd = _IconWindow.WindowHandle;
				identifier.guidItem = Id;

				// Get RECT
				PInvoke.Shell_NotifyIconGetRect(in identifier, out RECT _IconLocation);

				return new Rect(
					_IconLocation.left,
					_IconLocation.top,
					_IconLocation.right - _IconLocation.left,
					_IconLocation.bottom - _IconLocation.top);
			}
		}

		// Constructor

		/// <summary>
		/// Initializes an instance of <see cref="SystemTrayIcon"/>.
		/// </summary>
		/// <remarks>
		/// Note that initializing an instance won't make the icon visible.
		/// </remarks>
		public SystemTrayIcon()
		{
			try
			{
				_Icon = new(AppLifecycleHelper.AppIconPath);
			}
			catch (Exception ex)
			{
				// The .ico isn't laid down beside the assembly in loose dev-registration (it ships embedded
				// as ApplicationIcon / via the MSIX package), so the Icon ctor can throw. This runs in a
				// DispatcherQueue callback where an escaping exception fail-fasts the process; a null Icon is
				// already handled by CreateOrModifyNotifyIcon.
				App.Logger?.LogWarning(ex, "Failed to load system tray icon from {Path}", AppLifecycleHelper.AppIconPath);
				_Icon = null!;
			}
			_Tooltip = Strings.MediaMindWatchTrayTooltip.GetLocalizedResource();
			_taskbarRestartMessageId = PInvoke.RegisterWindowMessage("TaskbarCreated");

			Id = _trayIconGuid;
			_IconWindow = new SystemTrayIconWindow(this);

			// The tooltip says how many suggestions wait (WATCHDOG_PLAN D12)
			_suggestions = Ioc.Default.GetService<SuggestionsViewModel>();
			if (_suggestions is not null)
			{
				_suggestions.PropertyChanged += Suggestions_PropertyChanged;
				UpdateTooltip();
			}

			CreateOrModifyNotifyIcon();
		}

		private void Suggestions_PropertyChanged(object? sender, System.ComponentModel.PropertyChangedEventArgs e)
		{
			if (e.PropertyName == nameof(SuggestionsViewModel.BadgeValue))
				SafetyExtensions.IgnoreExceptions(UpdateTooltip);
		}

		private void UpdateTooltip()
		{
			var waiting = _suggestions?.BadgeValue ?? 0;
			Tooltip = waiting > 0
				? string.Format(Strings.MediaMindWatchTrayTooltipWaiting.GetLocalizedResource(), waiting)
				: Strings.MediaMindWatchTrayTooltip.GetLocalizedResource();
		}

		// Public Methods

		/// <summary>
		/// Shows the tray icon.
		/// </summary>
		public SystemTrayIcon Show()
		{
			IsVisible = true;

			return this;
		}

		/// <summary>
		/// Hides the tray icon.
		/// </summary>
		public SystemTrayIcon Hide()
		{
			IsVisible = false;

			return this;
		}

		/// <summary>
		/// Re-adds the notify icon if the shell no longer has it, e.g. after a sibling instance
		/// sharing the same GUID deleted it on exit. No-op when hidden or still registered.
		/// </summary>
		public void EnsureCreated()
		{
			if (!IsVisible)
				return;

			NOTIFYICONIDENTIFIER identifier = default;
			identifier.cbSize = (uint)Marshal.SizeOf<NOTIFYICONIDENTIFIER>();
			identifier.guidItem = Id;

			// Icon is still registered with the shell
			if (PInvoke.Shell_NotifyIconGetRect(in identifier, out _).Succeeded)
				return;

			_notifyIconCreated = false;
			CreateOrModifyNotifyIcon();
		}

		// Private Methods

		private void CreateOrModifyNotifyIcon()
		{
			if (IsVisible)
			{
				NOTIFYICONDATAW lpData = default;

				lpData.cbSize = (uint)Marshal.SizeOf<NOTIFYICONDATAW>();
				lpData.hWnd = _IconWindow.WindowHandle;
				lpData.uCallbackMessage = WM_FILES_UNIQUE_MESSAGE;
				lpData.hIcon = (Icon != null) ? new HICON(Icon.Handle) : default;
				lpData.guidItem = Id;
				lpData.uFlags = NOTIFY_ICON_DATA_FLAGS.NIF_MESSAGE | NOTIFY_ICON_DATA_FLAGS.NIF_ICON | NOTIFY_ICON_DATA_FLAGS.NIF_TIP | NOTIFY_ICON_DATA_FLAGS.NIF_GUID | NOTIFY_ICON_DATA_FLAGS.NIF_SHOWTIP;
				lpData.szTip = _Tooltip ?? string.Empty;

				if (!_notifyIconCreated)
				{
					// Delete the existing icon
					PInvoke.Shell_NotifyIcon(NOTIFY_ICON_MESSAGE.NIM_DELETE, in lpData);

					_notifyIconCreated = true;

					// Add a new icon
					PInvoke.Shell_NotifyIcon(NOTIFY_ICON_MESSAGE.NIM_ADD, in lpData);

					lpData.Anonymous.uVersion = 4u;

					// Set the icon handler version
					// NOTE: Do not omit this code. If you remove, the icon won't be shown.
					PInvoke.Shell_NotifyIcon(NOTIFY_ICON_MESSAGE.NIM_SETVERSION, in lpData);
				}
				else
				{
					// Modify the existing icon
					PInvoke.Shell_NotifyIcon(NOTIFY_ICON_MESSAGE.NIM_MODIFY, in lpData);
				}
			}
		}

		private void DeleteNotifyIcon()
		{
			if (_notifyIconCreated)
			{
				_notifyIconCreated = false;

				NOTIFYICONDATAW lpData = default;

				lpData.cbSize = (uint)Marshal.SizeOf<NOTIFYICONDATAW>();
				lpData.hWnd = _IconWindow.WindowHandle;
				lpData.guidItem = Id;
				lpData.uFlags = NOTIFY_ICON_DATA_FLAGS.NIF_MESSAGE | NOTIFY_ICON_DATA_FLAGS.NIF_ICON | NOTIFY_ICON_DATA_FLAGS.NIF_TIP | NOTIFY_ICON_DATA_FLAGS.NIF_GUID | NOTIFY_ICON_DATA_FLAGS.NIF_SHOWTIP;

				// Delete the existing icon
				PInvoke.Shell_NotifyIcon(NOTIFY_ICON_MESSAGE.NIM_DELETE, in lpData);
			}
		}

		private void ShowContextMenu()
		{
			PInvoke.GetCursorPos(out var lpPoint);

			DestroyMenuSafeHandle hMenu = PInvoke.CreatePopupMenu_SafeHandle();

			// Generate the classic context menu
			PInvoke.AppendMenu(hMenu, MENU_ITEM_FLAGS.MF_BYCOMMAND, WM_FILES_CONTEXTMENU_OPEN, Strings.MediaMindWatchTrayOpen.GetLocalizedResource());
			PInvoke.AppendMenu(hMenu, MENU_ITEM_FLAGS.MF_BYCOMMAND, WM_FILES_CONTEXTMENU_SUGGESTIONS, Strings.MediaMind_Suggestions.GetLocalizedResource());
			PInvoke.AppendMenu(hMenu, MENU_ITEM_FLAGS.MF_SEPARATOR, 0u, string.Empty);
			//PInvoke.AppendMenu(hMenu, MENU_ITEM_FLAGS.MF_BYCOMMAND, WM_FILES_CONTEXTMENU_RESTART, "Restart".GetLocalizedResource());
			PInvoke.AppendMenu(hMenu, MENU_ITEM_FLAGS.MF_BYCOMMAND, WM_FILES_CONTEXTMENU_QUIT, Strings.Quit.GetLocalizedResource());
			PInvoke.SetForegroundWindow(_IconWindow.WindowHandle);

			TRACK_POPUP_MENU_FLAGS tRACK_POPUP_MENU_FLAGS =
				TRACK_POPUP_MENU_FLAGS.TPM_RETURNCMD |
				(PInvoke.GetSystemMetricsForDpi(SYSTEM_METRICS_INDEX.SM_MENUDROPALIGNMENT, PInvoke.GetDpiForWindow(_IconWindow.WindowHandle)) != 0
					? TRACK_POPUP_MENU_FLAGS.TPM_RIGHTALIGN
					: TRACK_POPUP_MENU_FLAGS.TPM_LEFTBUTTON);

			switch (PInvoke.TrackPopupMenuEx(hMenu, (uint)tRACK_POPUP_MENU_FLAGS, lpPoint.X, lpPoint.Y, _IconWindow.WindowHandle, null).Value)
			{
				case 1:
					OnOpenClicked();
					break;
				case 2:
					OnRestartClicked();
					break;
				case 3:
					OnQuitClicked();
					break;
				case 4:
					OnSuggestionsClicked();
					break;
			}
		}

		// The icon opens the compact Suggestions window, not the explorer (WATCHDOG_PLAN D12)
		private void OnLeftClicked()
		{
			// Prevents duplicate launch
			if (DateTime.Now - _lastLaunchDate < TimeSpan.FromSeconds(1))
				return;

			_lastLaunchDate = DateTime.Now;
			OnSuggestionsClicked();
		}

		// Queued: a XAML window must not be created inside this native message callback
		private void OnOpenClicked()
		{
			MainWindow.Instance.DispatcherQueue.TryEnqueue(() => _ = MediaMindWindows.ShowMainWindowAsync(false));
		}

		private void OnSuggestionsClicked()
		{
			MainWindow.Instance.DispatcherQueue.TryEnqueue(MediaMindWindows.ShowSuggestions);
		}

		private void OnRestartClicked()
		{
			Microsoft.Windows.AppLifecycle.AppInstance.Restart("");

			var pool = new Semaphore(0, 1, $"Files-{AppLifecycleHelper.AppEnvironment}-Instance", out var isNew);
			if (!isNew)
				pool.Release();

			Environment.Exit(0);
		}

		private void OnQuitClicked()
		{
			try
			{
				Hide();

				App.AppModel.ForceProcessTermination = true;

				// In the tray nothing waits on the pool: close the hidden window for real, which saves
				// nothing, waits for file operations and ends the process (and with it the engine)
				if (Program.Pool is not null)
				{
					MainWindow.Instance.DispatcherQueue.TryEnqueue(() => MainWindow.Instance.Close());
					return;
				}

				var pool = new Semaphore(0, 1, $"Files-{AppLifecycleHelper.AppEnvironment}-Instance", out var isNew);
				if (!isNew)
					pool.Release();
				else
					App.Current.Exit();
			}
			catch (Exception ex)
			{
				SentrySdk.CaptureException(ex, scope =>
				{
					scope.Level = SentryLevel.Fatal;
					scope.SetTag("location", "SystemTrayIcon.OnQuitClicked");
					scope.SetExtra("AppModelIsNull", App.AppModel is null);
					scope.SetExtra("AppCurrentIsNull", App.Current is null);
					scope.SetExtra("ProgramPoolIsNull", Program.Pool is null);
				});

				// The user requested quit; force termination as a last resort
				Environment.Exit(0);
			}
		}

		internal LRESULT WindowProc(HWND hWnd, uint uMsg, WPARAM wParam, LPARAM lParam)
		{
			try
			{
				switch (uMsg)
				{
					case WM_FILES_UNIQUE_MESSAGE:
						{
							switch ((uint)(lParam.Value & 0xFFFF))
							{
								case PInvoke.WM_LBUTTONUP:
									{
										PInvoke.SetForegroundWindow(hWnd);
										OnLeftClicked();

										break;
									}
								case PInvoke.WM_RBUTTONUP:
									{
										ShowContextMenu();

										break;
									}
							}

							break;
						}
					case PInvoke.WM_DESTROY:
						{
							DeleteNotifyIcon();

							break;
						}
					default:
						{
							if (uMsg == _taskbarRestartMessageId)
							{
								DeleteNotifyIcon();
								CreateOrModifyNotifyIcon();
							}

							return PInvoke.DefWindowProc(hWnd, uMsg, wParam, lParam);
						}
				}
			}
			catch (Exception ex)
			{
				// A managed exception escaping this native message-pump callback would crash the process.
				App.Logger?.LogWarning(ex, "Unhandled exception in the system tray WindowProc.");
			}

			return default;
		}

		public void Dispose()
		{
			if (_suggestions is not null)
				_suggestions.PropertyChanged -= Suggestions_PropertyChanged;
			_IconWindow.Dispose();
		}
	}
}
