// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Utils.MediaMind;

namespace Files.App.ViewModels.People
{
	public sealed partial class PersonPageViewModel
	{
		public PersonViewerViewModel Viewer { get; } = new();

		// Walks the files on screen, in their order.
		public void View(PersonFileViewModel file)
			=> View((Tab == GroupsTab ? GroupFolders : FileGroups).SelectMany(g => g).ToList(), file);

		private void View(IReadOnlyList<PersonFileViewModel> some, PersonFileViewModel file)
			=> Viewer.Open(some.Select(ItemOf).ToList(), Math.Max(some.ToList().IndexOf(file), 0));

		public void View(PersonFaceViewModel face)
		{
			var shown = FaceGroups.FirstOrDefault(g => g.Contains(face))?.ToList() ?? [face];
			var examples = ExamplesById();
			Viewer.Open(shown.Select(f => ItemOf(f, examples)).ToList(), Math.Max(shown.IndexOf(face), 0));
		}

		// After an example was taken away, the faces in the viewer are compared with what is left.
		public void RelinkViewer()
		{
			var examples = ExamplesById();
			Viewer.Relink(shown => faces.FirstOrDefault(f => f.FaceKey == shown.FaceKey)?.Face.Near is long id ? examples.GetValueOrDefault(id) : null);
		}

		private Dictionary<long, PersonFaceViewModel> ExamplesById()
			=> faces.Where(f => f.Section == PersonFaceViewModel.Learns).ToDictionary(f => f.Face.FaceId);

		private PersonViewerItem ItemOf(PersonFileViewModel file)
			=> new(file.FileName, file.Path, file.IsVideo, file, null, null, FolderText(file.Path), WhyText(file.Why));

		private PersonViewerItem ItemOf(PersonFaceViewModel face, IReadOnlyDictionary<long, PersonFaceViewModel> examples)
		{
			// A face that is only asked about is in a file that is not theirs (yet): the engine says where.
			var file = fileById.GetValueOrDefault(face.Face.FileId);
			var near = face.Face.Near is long id ? examples.GetValueOrDefault(id) : null;
			var path = file?.Path ?? face.Face.Path;
			return new(face.Face.Name, path, face.Face.Kind == "video", file, face, near, path is null ? string.Empty : FolderText(path), face.Caption);
		}

		private static string FolderText(string path)
			=> MediaMindPaths.OnMappedDrive(System.IO.Path.GetDirectoryName(path) ?? string.Empty);
	}
}
