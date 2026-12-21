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

		public string ScanAllAgainLabel => noFaceScanning
			? Strings.MediaMind_NoFaceScanning.GetLocalizedResource()
			: Utils.MediaMind.Counts.Format((ShowingNotScanned ? Strings.MediaMind_NoFaceScanAll : Strings.MediaMind_NoFaceScanAllAgain).GetLocalizedResource(), NoFaceFiles.Count);

		public bool CanScanNoFaces => !noFaceScanning && NoFaceFiles.Count > 0;

		private void RaiseNoFaceSections()
		{
			OnPropertyChanged(nameof(NoFaceSection));
			OnPropertyChanged(nameof(NotScannedLabel));
			OnPropertyChanged(nameof(ScannedNoFaceLabel));
			OnPropertyChanged(nameof(NoFacesIntro));
			OnPropertyChanged(nameof(ScanAllAgainLabel));
			OnPropertyChanged(nameof(CanScanNoFaces));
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

		public string ScanPickedLabel => selectedNoFaces.Count > 1
			? Utils.MediaMind.Counts.Format(Strings.MediaMind_NoFaceScanPicked.GetLocalizedResource(), selectedNoFaces.Count)
			: Strings.MediaMind_NoFaceScanOne.GetLocalizedResource();

		private void RaiseNoFaceSelection()
		{
			OnPropertyChanged(nameof(NoFaceFileName));
			OnPropertyChanged(nameof(NoFaceTitle));
			OnPropertyChanged(nameof(NoFaceDetail));
			OnPropertyChanged(nameof(NoFaceReason));
			OnPropertyChanged(nameof(NoFaceReasonVisibility));
			OnPropertyChanged(nameof(ScanPickedLabel));
		}

		// --- Scan again -------------------------------------------------------------------------------

		private bool noFaceScanning;

		// The activity bar shows the scan as it runs; this list follows when it ends. The page stays in
		// use meanwhile, so it is not a write other refreshes wait for (RunAsync).
		public async Task ScanNoFacesAsync(bool all)
		{
			var items = (all ? NoFaceFiles : selectedNoFaces).ToList();
			if (items.Count == 0 || noFaceScanning)
				return;
			noFaceScanning = true;
			RaiseNoFaceSections();
			try
			{
				var api = await ApiAsync() ?? throw new InvalidOperationException(Strings.MediaMind_TeachEngineDown.GetLocalizedResource());
				var job = await api.Scans.RescanFilesAsync(LibraryId, items.Select(i => i.File.Path).ToList());
				while (job.State is not ("succeeded" or "failed" or "cancelled"))
				{
					await Task.Delay(700);
					job = await api.Scans.GetAsync(LibraryId, job.Id);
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
				noFaceScanning = false;
				RaiseNoFaceSections();
				_ = RefreshAsync();
			}
		}
	}
}
