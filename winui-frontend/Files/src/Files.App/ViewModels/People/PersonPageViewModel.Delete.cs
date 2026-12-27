// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.ViewModels.People
{
	// What the user deleted, or settled in the viewer, leaves the page at once; the engine follows.
	public sealed partial class PersonPageViewModel
	{
		// Being deleted, or deleted since the last read began: a read from before that still has them.
		private readonly HashSet<string> leaving = new(StringComparer.OrdinalIgnoreCase);
		private readonly HashSet<string> deleted = new(StringComparer.OrdinalIgnoreCase);

		// The same files by their number, for faces that come without a path.
		private readonly HashSet<long> leavingIds = [];

		private PersonPageResult? lastPage;
		private PersonFacesResult? lastFaces;
		private int deletes;
		private bool closed;

		// `delete` removes the files behind the page. One that could not be is back where it was.
		internal async Task DeleteAsync(IReadOnlyList<string> paths, Func<Task<DeleteOutcome>> delete)
		{
			var gone = paths.ToHashSet(StringComparer.OrdinalIgnoreCase);
			leaving.UnionWith(gone);
			deletes++;
			var putBack = Viewer.TakeOut(i => i.Path is string path && gone.Contains(path));
			var facesGone = faces.RemoveAll(f => PathOf(f) is string path && gone.Contains(path));
			DropFiles(f => gone.Contains(f.Path));
			if (facesGone > 0)
				BuildFaces(true);

			var outcome = await delete();
			deletes--;
			var left = outcome.Left.ToHashSet(StringComparer.OrdinalIgnoreCase);
			leaving.ExceptWith(left);
			deleted.UnionWith(gone.Except(left, StringComparer.OrdinalIgnoreCase));
			if (closed)
				return;
			if (left.Count > 0)
			{
				if (lastPage is not null)
					TakeFiles(lastPage);
				if (lastFaces is not null)
					TakeFaces(lastFaces);
				putBack(i => i.Path is string path && left.Contains(path));
				Say(ViewerDelete.Describe(outcome, paths), InfoBarSeverity.Error);
			}
			else if (paths.Count > 1)
				Say(ViewerDelete.Describe(outcome, paths));
			await LoadOnceQuietAsync();
		}

		// One read after the last of several deletes, not one after each.
		private async Task LoadOnceQuietAsync()
		{
			var mine = load;
			await Task.Delay(1500);
			if (mine == load && deletes == 0 && !closed)
				await LoadAsync();
		}

		private string? PathOf(PersonFaceViewModel face)
			=> fileById.GetValueOrDefault(face.Face.FileId)?.Path ?? face.Face.Path;

		private void DropFiles(Func<PersonFileViewModel, bool> gone)
		{
			foreach (var group in FileGroups.ToList())
			{
				var some = group.Where(gone).ToList();
				if (some.Count == 0)
					continue;
				foreach (var file in some)
					group.Remove(file);
				if (group.Count == 0)
					FileGroups.Remove(group);
				else
					group.Describe();
			}
			foreach (var file in files.Where(gone).ToList())
			{
				files.Remove(file);
				fileById.Remove(file.Id);
				dirOf.Remove(file.Id);
			}
			BuildFileChips();
			BuildPlaces();
			FilesChanged();
		}

		// A face of the file on screen was named, refused or removed. A question about it is settled by
		// any of these, not only by Yes or No, so it leaves the viewer and the list at once.
		private async void FaceCorrected(FaceCorrection correction)
		{
			var ids = correction.FaceIds.ToHashSet();
			var stillTheirs = correction.Name is not null && string.Equals(correction.Name, Name, StringComparison.CurrentCultureIgnoreCase);
			bool Settled(PersonFaceViewModel face)
				=> face.Ids.Any(ids.Contains) && (face.Section == PersonFaceViewModel.Question || !stillTheirs);
			Viewer.TakeOut(i => i.Face is { } face && Settled(face));
			if (faces.RemoveAll(Settled) > 0)
			{
				BuildFaces(true);
				if (correction.Removed)
					Say("MediaMind_FaceRemoved".GetLocalizedResource());
			}
			await LoadAsync();
		}
	}
}
