// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.ViewModels.People
{
	// Deleting on Who's who: the files leave the list at once and the next one shows; `delete` removes
	// them behind the page (ViewerDelete.RunOrThrowAsync). Refreshes wait for it (BeginWrite), so none
	// brings a file back that is on its way out. What could not be deleted goes back where it was.
	public sealed partial class TeachPageViewModel
	{
		private async Task DeleteAsync(IReadOnlyList<string> paths, Func<Task> delete, Action takeOut, Action<Func<string, bool>> putBack)
		{
			var left = paths.ToHashSet(StringComparer.OrdinalIgnoreCase);
			if (await RunAsync(Strings.MediaMind_ActivityLoading.GetLocalizedResource(), async _ =>
			{
				try
				{
					await delete();
				}
				catch (FilesLeftException ex)
				{
					left = ex.Outcome.Left.ToHashSet(StringComparer.OrdinalIgnoreCase);
					throw;
				}
				ShowStatus(InfoBarSeverity.Success, paths.Count == 1
					? Counts.Format(Strings.MediaMind_NoFaceDeletedTitle.GetLocalizedResource(), SystemIO.Path.GetFileName(paths[0]))
					: Counts.Format(Strings.MediaMind_DeletedMany.GetLocalizedResource(), paths.Count), string.Empty);
			}, optimistic: takeOut))
				return;
			putBack(left.Contains);
		}

		// From the faces: every face of the files goes.
		public Task DeleteFilesAsync(IReadOnlyList<string> paths, Func<Task> delete)
		{
			var gone = paths.ToHashSet(StringComparer.OrdinalIgnoreCase);
			var taken = Taken(allFaces, f => gone.Contains(f.Face.AbsPath));
			return DeleteAsync(paths, delete, () => DropFacesOf(gone), back =>
			{
				PutBack(allFaces, taken, f => back(f.Face.AbsPath));
				ApplyFilter(keepOrder: true);
			});
		}

		public Task DeleteGroupAsync(TeachGroupItem item, Func<Task> delete)
		{
			var taken = Taken(Groups, g => g == item);
			return DeleteAsync([item.Question.AbsPath], delete, () => DropGroup(item), _ => PutBack(Groups, taken, _ => true));
		}

		public Task DeleteNoFacesAsync(List<TeachNoFaceItem> items, Func<Task> delete)
		{
			var gone = items.ToHashSet();
			var (all, shown) = (Taken(allNoFaces, gone.Contains), Taken(NoFaceFiles, gone.Contains));
			return DeleteAsync(items.Select(i => i.File.AbsPath).ToList(), delete, () => DropNoFaces(items), back =>
			{
				PutBack(allNoFaces, all, i => back(i.File.AbsPath));
				PutBack(NoFaceFiles, shown, i => back(i.File.AbsPath));
				CurrentNoFace ??= NoFaceFiles.FirstOrDefault();
				RaiseNoFaceSections();
				Filters.FirstOrDefault(f => f.Kind == TeachFilterKind.NoFaces)?.SetNoFaceCount(allNoFaces.Count);
			});
		}

		private void DropFacesOf(IReadOnlySet<string> absPaths)
		{
			allFaces.RemoveAll(f => absPaths.Contains(f.Face.AbsPath));
			reviewFilter?.SetCount(Review.Items.Count);
			ApplyFilter(keepOrder: true);
		}

		// Needs your check took the file's cards away by itself.
		private void OnFileDeleted(string absPath)
		{
			DropFacesOf(new HashSet<string>(StringComparer.OrdinalIgnoreCase) { absPath });
			_ = RefreshAsync();
		}

		private static List<(T Item, int At)> Taken<T>(IEnumerable<T> list, Func<T, bool> gone)
			=> list.Select((item, at) => (item, at)).Where(x => gone(x.item)).ToList();

		private static void PutBack<T>(IList<T> list, List<(T Item, int At)> taken, Func<T, bool> back)
		{
			foreach (var (item, at) in taken)
				if (back(item) && !list.Contains(item))
					list.Insert(Math.Min(at, list.Count), item);
		}
	}
}
