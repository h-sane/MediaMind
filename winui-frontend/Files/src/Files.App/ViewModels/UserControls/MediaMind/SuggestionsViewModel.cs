// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using System.Collections.Specialized;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// The Suggestions page (docs/WATCHDOG_PLAN.md §5): the notifications that are still open. Each
	// entry is something that waits in a folder (files ready to move, to check, group pictures,
	// duplicates), counted again by the engine on every read from what Who's who and Duplicates
	// show (GET /v1/notices), so it leaves the list by itself once that page has nothing left.
	// Its one button opens that page in a new tab, on the person or section it is about. Nothing
	// is answered on this page. Shared by the page, the tray's window, the toolbar badge and the
	// tray icon's count.
	public sealed partial class SuggestionsViewModel : ObservableObject
	{
		// While the page shows, it reads again this often (a file moved or deleted in Explorer).
		private static readonly TimeSpan ShownRefresh = TimeSpan.FromSeconds(20);

		private readonly ILogger logger = Ioc.Default.GetRequiredService<ILogger<App>>();
		private readonly IMediaMindEngineService engine;

		private static DispatcherQueue? uiDispatcher;

		// The UI thread's queue, from the first view that shows Suggestions; the main window's before that.
		public static DispatcherQueue? UiDispatcher => uiDispatcher ?? MainWindow.Instance.DispatcherQueue;

		public static void UseDispatcher(DispatcherQueue? queue)
			=> uiDispatcher ??= queue;

		private static Task Ui(Action action)
			=> UiDispatcher.EnqueueOrInvokeAsync(action);

		public ObservableCollection<NoticeItem> Items { get; } = [];

		public bool HasAnyItem => Items.Count > 0;

		public int BadgeValue => Items.Count;

		private bool isLoading = true;
		public bool IsLoading
		{
			get => isLoading;
			private set
			{
				if (SetProperty(ref isLoading, value))
					RaiseStateChanged();
			}
		}

		private string loadError = string.Empty;
		public string LoadError
		{
			get => loadError;
			private set
			{
				if (SetProperty(ref loadError, value))
					RaiseStateChanged();
			}
		}

		// Folders the last read couldn't reach (a locked vault): said under the title.
		private int unreachable;
		public string UnreachableText => unreachable > 0 ? Utils.MediaMind.Counts.Format(Strings.MediaMindSugg_Unreachable.GetLocalizedResource(), unreachable) : string.Empty;

		public Visibility UnreachableVisibility => unreachable > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility LoadingVisibility => IsLoading && Items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility LoadErrorVisibility => LoadError.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility EmptyVisibility => !IsLoading && Items.Count == 0 && LoadError.Length == 0 ? Visibility.Visible : Visibility.Collapsed;

		public Visibility ContentVisibility => Items.Count > 0 ? Visibility.Visible : Visibility.Collapsed;

		public SuggestionsViewModel(IMediaMindEngineService engine)
		{
			uiDispatcher ??= DispatcherQueue.GetForCurrentThread();
			this.engine = engine;
			Items.CollectionChanged += Items_CollectionChanged;
			engine.JobUpdated += Engine_JobUpdated;
			Utils.MediaMind.WatchedFolders.Changed += (_, _) => _ = RefreshAsync();
		}

		private void Items_CollectionChanged(object? sender, NotifyCollectionChangedEventArgs e)
		{
			string? previous = null;
			foreach (var item in Items)
			{
				item.ShowFolderHeader = item.Data.LibraryId != previous;
				previous = item.Data.LibraryId;
			}

			OnPropertyChanged(nameof(HasAnyItem));
			OnPropertyChanged(nameof(BadgeValue));
			RaiseStateChanged();
		}

		private void RaiseStateChanged()
		{
			OnPropertyChanged(nameof(LoadingVisibility));
			OnPropertyChanged(nameof(LoadErrorVisibility));
			OnPropertyChanged(nameof(EmptyVisibility));
			OnPropertyChanged(nameof(ContentVisibility));
		}

		// Any job that ends may have added work (a scan, new arrivals) or finished it (a move, an
		// answer, duplicates sent to the Recycle Bin): read again. The engine reads only the
		// folders that changed, so this costs little.
		private void Engine_JobUpdated(object? _, JobSnapshot job)
		{
			if (job.State is "succeeded" or "failed" or "cancelled")
				_ = RefreshAsync();
		}

		// ---- While the page shows ----

		private int shownCount;
		private CancellationTokenSource? shownLoop;

		// A view showing Suggestions appeared: read now, and again every ShownRefresh until it goes.
		public void Shown()
		{
			if (++shownCount == 1)
			{
				shownLoop = new CancellationTokenSource();
				_ = KeepFreshAsync(shownLoop.Token);
			}
			_ = RefreshAsync();
		}

		public void Hidden()
		{
			if (shownCount > 0 && --shownCount == 0)
			{
				shownLoop?.Cancel();
				shownLoop = null;
			}
		}

		private async Task KeepFreshAsync(CancellationToken ct)
		{
			try
			{
				while (!ct.IsCancellationRequested)
				{
					await Task.Delay(ShownRefresh, ct);
					await RefreshAsync();
				}
			}
			catch (OperationCanceledException)
			{
			}
		}

		// ---- Reading ----

		private int refreshing;
		private bool refreshAgain;
		private int followUps;
		private int followUpWaiting;

		public async Task RefreshAsync()
		{
			// A refresh asked for while one runs is folded into one more pass after it.
			if (Interlocked.Exchange(ref refreshing, 1) == 1)
			{
				Volatile.Write(ref refreshAgain, true);
				return;
			}

			while (true)
			{
				try
				{
					do
					{
						Volatile.Write(ref refreshAgain, false);
						await RefreshOnceAsync();
					}
					while (Volatile.Read(ref refreshAgain));
				}
				finally
				{
					Interlocked.Exchange(ref refreshing, 0);
				}

				if (!Volatile.Read(ref refreshAgain) || Interlocked.Exchange(ref refreshing, 1) == 1)
					return;
			}
		}

		private async Task RefreshOnceAsync()
		{
			if (!await engine.EnsureStartedAsync(CancellationToken.None) || engine.Api is not { } api)
			{
				await Ui(() =>
				{
					LoadError = "MediaMind_EngineUnavailable".GetLocalizedResource();
					IsLoading = false;
				});
				return;
			}

			NoticesData data;
			try
			{
				data = await api.Inbox.NoticesAsync();
			}
			catch (Exception ex)
			{
				logger.LogWarning(ex, "Could not read Suggestions.");
				await Ui(() =>
				{
					LoadError = Utils.MediaMind.Counts.Format("MediaMindInbox_LoadFailed".GetLocalizedResource(), ex.Message);
					IsLoading = false;
				});
				return;
			}

			// A folder still being read (a vault over the network, or any folder just after a start)
			// was shown from its last read: ask again until it is done, soon at first.
			followUps = data.StillReading > 0 ? followUps + 1 : 0;
			if (data.StillReading > 0 && Interlocked.Exchange(ref followUpWaiting, 1) == 0)
				_ = FollowUpAsync(followUps <= 3 ? TimeSpan.FromSeconds(4) : ShownRefresh);

			await Ui(() =>
			{
				unreachable = data.Unreachable;
				OnPropertyChanged(nameof(UnreachableText));
				OnPropertyChanged(nameof(UnreachableVisibility));
				Merge(data.Entries);
				LoadError = string.Empty;
				IsLoading = data.StillReading > 0;
			});
		}

		private async Task FollowUpAsync(TimeSpan delay)
		{
			await Task.Delay(delay);
			Interlocked.Exchange(ref followUpWaiting, 0);
			await RefreshAsync();
		}

		// Entries are kept by key, so their pictures stay loaded; the engine's order is kept.
		private void Merge(IReadOnlyList<Notice> entries)
		{
			var keep = Items.ToDictionary(i => i.Key);
			var fresh = new List<NoticeItem>();
			foreach (var notice in entries)
			{
				if (keep.Remove(notice.Key, out var item))
					item.Update(notice);
				else
					item = new NoticeItem(notice);
				fresh.Add(item);
			}

			foreach (var gone in keep.Values)
				Items.Remove(gone);
			for (var i = 0; i < fresh.Count; i++)
			{
				var at = Items.IndexOf(fresh[i]);
				if (at == i)
					continue;
				if (at >= 0)
					Items.Move(at, i);
				else
					Items.Insert(i, fresh[i]);
			}
		}

		// ---- The one button ----

		// Opens the entry's page in a new tab: Duplicates of that folder, or its Who's who on the
		// person (and their tab) or section the entry is about.
		public Task OpenAsync(NoticeItem item)
		{
			var lib = item.Data.LibraryId;
			if (item.IsDuplicates)
				return Utils.MediaMind.SuggestionsNavigation.OpenAsync($"duplicates:{lib}::");
			if (item.IsMisplaced)
				return Utils.MediaMind.SuggestionsNavigation.OpenAsync(item.Data.Folder ?? item.Data.Path);

			var address = $"teach:{lib}:";
			Utils.MediaMind.WhosWhoFocus.Set(address, new(item.FilterKey, item.Data.Name ?? string.Empty, item.Section));
			return Utils.MediaMind.SuggestionsNavigation.OpenAsync(address);
		}
	}
}
