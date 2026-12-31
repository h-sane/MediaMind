// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.Extensions.Logging;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.ViewModels.People
{
	// No faces found, in two lists: the files the scan never got through, and those it looked at and
	// found nobody in. Either list, or just the files picked in it, can be scanned again here.
	public sealed partial class TeachPageViewModel
	{
		// Both lists; NoFaceFiles is the one on screen.
		private List<TeachNoFaceItem> allNoFaces = [];

		private int NotScannedCount => allNoFaces.Count(f => !f.File.Scanned);

		// 0: not scanned, 1: no face found. The first list with files in it opens, until the user picks.
		private int noFaceSection = 1;
		private bool noFaceSectionPicked;

		public int NoFaceSection
		{
			get => noFaceSection;
			set
			{
				if (noFaceSection == value)
					return;
				noFaceSection = value;
				noFaceSectionPicked = true;
				CurrentNoFace = null;
				NoFaceFiles.SyncTo(allNoFaces.Where(f => f.File.Scanned != ShowingNotScanned).ToList(), f => f.File.FileId);
				CurrentNoFace = NoFaceFiles.FirstOrDefault();
				RaiseNoFaceSections();
			}
		}

		private bool ShowingNotScanned => noFaceSection == 0;

		// A list that ran empty (all scanned, all answered) hands over to the other one.
		private void PickNoFaceSection()
		{
			var missed = NotScannedCount;
			if (!noFaceSectionPicked)
				noFaceSection = missed > 0 ? 0 : 1;
			else if (ShowingNotScanned && missed == 0)
				noFaceSection = 1;
			else if (!ShowingNotScanned && missed == allNoFaces.Count && missed > 0)
				noFaceSection = 0;
		}

		public string NotScannedLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceNotScannedTab.GetLocalizedResource(), NotScannedCount);

		public string ScannedNoFaceLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceScannedTab.GetLocalizedResource(), allNoFaces.Count - NotScannedCount);

		public string NoFacesIntro => (ShowingNotScanned ? Strings.MediaMind_NoFaceNotScannedIntro : Strings.MediaMind_NoFacesIntro).GetLocalizedResource();

		public string ScanAllAgainLabel => ScanOfWholeList is { } scan
			? ScanText(scan.Running)
			: Utils.MediaMind.Counts.Format((ShowingNotScanned ? Strings.MediaMind_NoFaceScanAll : Strings.MediaMind_NoFaceScanAllAgain).GetLocalizedResource(), NoFaceFiles.Count);

		public bool CanScanAllNoFaces => ScanOfWholeList is null && NoFaceFiles.Count > 0;

		public bool CanScanPickedNoFaces => selectedNoFaces.Any(i => i.ScanState.Length == 0);

		private void RaiseNoFaceSections()
		{
			OnPropertyChanged(nameof(NoFaceSection));
			OnPropertyChanged(nameof(NotScannedLabel));
			OnPropertyChanged(nameof(ScannedNoFaceLabel));
			OnPropertyChanged(nameof(NoFacesIntro));
			RaiseNoFaceScans();
		}

		// --- The files picked in the list: every button in the column answers for all of them ---------

		private IReadOnlyList<TeachNoFaceItem> selectedNoFaces = [];

		public IReadOnlyList<TeachNoFaceItem> SelectedNoFaces
		{
			get => selectedNoFaces;
			set
			{
				selectedNoFaces = value.Count > 0 ? value : CurrentNoFace is { } item ? [item] : [];
				RaiseNoFaceSelection();
			}
		}

		public string NoFaceTitle => selectedNoFaces.Count > 1
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceSelected.GetLocalizedResource(), selectedNoFaces.Count)
			: NoFaceFileName;

		public string NoFaceDetail => selectedNoFaces.Count > 1
			? selectedNoFaces.Sum(i => i.File.Size).ToSizeString()
			: CurrentNoFace?.Detail ?? string.Empty;

		public string NoFaceReason => selectedNoFaces.Count > 1 ? string.Empty : CurrentNoFace?.Reason ?? string.Empty;

		public Visibility NoFaceReasonVisibility => NoFaceReason.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		public string ScanPickedLabel
		{
			get
			{
				var free = selectedNoFaces.Count(i => i.ScanState.Length == 0);
				if (free == 0 && selectedNoFaces.Count > 0)
					return ScanText(selectedNoFaces.Any(i => noFaceScans.Any(s => s.Running && s.Paths.Contains(i.File.Path))));
				return free > 1
					? Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceScanPicked.GetLocalizedResource(), free)
					: Strings.MediaMind_NoFaceScanOne.GetLocalizedResource();
			}
		}

		private void RaiseNoFaceSelection()
		{
			OnPropertyChanged(nameof(NoFaceFileName));
			OnPropertyChanged(nameof(NoFaceTitle));
			OnPropertyChanged(nameof(NoFaceDetail));
			OnPropertyChanged(nameof(NoFaceReason));
			OnPropertyChanged(nameof(NoFaceReasonVisibility));
			OnPropertyChanged(nameof(ScanPickedLabel));
			OnPropertyChanged(nameof(CanScanPickedNoFaces));
		}

		// --- Scan again -------------------------------------------------------------------------------

		// Scans asked for and not yet over. The engine runs them one after another; each file says
		// where its own stands, and only a scan of the whole list holds that list's button.
		private sealed class NoFaceScan(HashSet<string> paths, bool all)
		{
			public HashSet<string> Paths { get; } = paths;
			public bool All { get; } = all;
			public bool Running { get; set; }
		}

		private readonly List<NoFaceScan> noFaceScans = [];

		private NoFaceScan? ScanOfWholeList
			=> noFaceScans.LastOrDefault(s => s.All && NoFaceFiles.Any(f => s.Paths.Contains(f.File.Path)));

		private static string ScanText(bool running)
			=> (running ? Strings.MediaMind_NoFaceScanning : Strings.MediaMind_NoFaceScanWaiting).GetLocalizedResource();

		private void RaiseNoFaceScans()
		{
			foreach (var item in allNoFaces)
			{
				var mine = noFaceScans.Where(s => s.Paths.Contains(item.File.Path)).ToList();
				item.ScanState = mine.Count == 0 ? string.Empty : ScanText(mine.Any(s => s.Running));
			}
			OnPropertyChanged(nameof(ScanAllAgainLabel));
			OnPropertyChanged(nameof(CanScanAllNoFaces));
			OnPropertyChanged(nameof(ScanPickedLabel));
			OnPropertyChanged(nameof(CanScanPickedNoFaces));
		}

		// The activity bar shows the scan as it runs; this list follows when it ends. The page stays in
		// use meanwhile, so it is not a write other refreshes wait for (RunAsync).
		public async Task ScanNoFacesAsync(bool all)
		{
			// The whole list takes in the files already waiting on their own.
			var items = (all ? NoFaceFiles : selectedNoFaces.Where(i => i.ScanState.Length == 0)).ToList();
			if (items.Count == 0 || all && ScanOfWholeList is not null)
				return;
			var scan = new NoFaceScan(items.Select(i => i.File.Path).ToHashSet(), all);
			noFaceScans.Add(scan);
			RaiseNoFaceScans();
			try
			{
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_TeachEngineDown.GetLocalizedResource());
				var job = await api.Scans.RescanFilesAsync(LibraryId, items.Select(i => i.File.Path).ToList());
				while (job.State is not ("succeeded" or "failed" or "cancelled"))
				{
					await Task.Delay(700);
					job = await api.Scans.GetAsync(LibraryId, job.Id);
					var running = job.State == "running" && job.Phase != "waiting";
					if (running != scan.Running)
					{
						scan.Running = running;
						RaiseNoFaceScans();
					}
				}
				if (job.State == "failed")
					throw new InvalidOperationException(job.Error ?? string.Empty);
				int Count(string key) => job.Result is not null && job.Result.TryGetValue(key, out var v) && v is System.Text.Json.JsonElement e && e.TryGetInt32(out var n) ? n : 0;
				if (job.State == "succeeded")
					ShowStatus(InfoBarSeverity.Success,
						Count("found") == 0
							? Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceScanNone.GetLocalizedResource(), items.Count)
							: Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceScanDone.GetLocalizedResource(), Count("found"), items.Count),
						Count("unreadable") > 0
							? Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceScanLeft.GetLocalizedResource(), Count("unreadable"))
							: Count("restored") > 0
								? Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceScanRestored.GetLocalizedResource(), Count("restored"))
								: string.Empty);
			}
			catch (Exception ex)
			{
				App.Logger.LogWarning(ex, "MediaMind: could not scan files again");
				ShowStatus(InfoBarSeverity.Error, Strings.MediaMind_NoFaceScanFailed.GetLocalizedResource(), ex.Message);
			}
			finally
			{
				noFaceScans.Remove(scan);
				RaiseNoFaceScans();
				_ = RefreshAsync();
			}
		}
	}
}
