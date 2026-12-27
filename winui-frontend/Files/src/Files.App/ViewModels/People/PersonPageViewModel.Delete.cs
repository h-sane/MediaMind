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

		// `delete` removes the files behind the page. One that could not be is back where it was.
		internal async Task DeleteAsync(IReadOnlyList<string> paths, Func<Task<DeleteOutcome>> delete)
		{
			var gone = paths.ToHashSet(StringComparer.OrdinalIgnoreCase);
			leaving.UnionWith(gone);
			deletes++;
			// What it says about an earlier delete that failed is over once the next one is on its way.
			if (MessageSeverity == InfoBarSeverity.Error)
				IsMessageOpen = false;
			var putBack = Viewer.TakeOut(i => i.Path is string path && gone.Contains(path));
			TakeOut(gone);

			var outcome = await delete();
			deletes--;
			var left = outcome.Left.ToHashSet(StringComparer.OrdinalIgnoreCase);
			leaving.ExceptWith(left);
			deleted.UnionWith(gone.Except(left, StringComparer.OrdinalIgnoreCase));
			if (isLeft)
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
			if (mine == load && deletes == 0 && !isLeft)
				await LoadAsync();
		}

		private string? PathOf(PersonFaceViewModel face)
			=> fileById.GetValueOrDefault(face.Face.FileId)?.Path ?? face.Face.Path;

		// A question is settled by naming or removing the face it asks about, not only by Yes or No: it
		// leaves the viewer and the list at once.
		private Action SettleQuestions(IReadOnlyList<long> faceIds)
		{
			var ids = faceIds.ToHashSet();
			bool Asks(PersonFaceViewModel? face)
				=> face is { Section: PersonFaceViewModel.Question } && face.Ids.Any(ids.Contains);
			var putBack = Viewer.TakeOut(i => Asks(i.Face));
			if (faces.RemoveAll(Asks) > 0)
				BuildFaces(true);
			return () =>
			{
				if (lastFaces is not null)
					TakeFaces(lastFaces);
				putBack(_ => true);
				if (!Viewer.IsOpen)
					Say("MediaMind_PeopleActionFailed".GetLocalizedResource(), InfoBarSeverity.Error);
			};
		}

		private async void FaceCorrected(FaceCorrection correction)
		{
			var ids = correction.FaceIds.ToHashSet();
			var stillTheirs = correction.Name is not null && string.Equals(correction.Name, Name, StringComparison.CurrentCultureIgnoreCase);
			bool Settled(PersonFaceViewModel face)
				=> face.Ids.Any(ids.Contains) && (face.Section == PersonFaceViewModel.Question || !stillTheirs);
			Viewer.TakeOut(i => i.Face is { } face && Settled(face));
			if (faces.RemoveAll(Settled) > 0)
				BuildFaces(true);
			if (correction.Removed && !Viewer.IsOpen)
				Say("MediaMind_FaceRemoved".GetLocalizedResource());
			await LoadAsync();
		}
	}
}
