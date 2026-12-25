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
			=> View(FileGroups.SelectMany(g => g).ToList(), file);

		public void View(IReadOnlyList<PersonFileViewModel> some, PersonFileViewModel file)
			=> Viewer.Open(some.Select(ItemOf).ToList(), Math.Max(some.ToList().IndexOf(file), 0));

		public void View(PersonFaceViewModel face)
		{
			var shown = FaceGroups.FirstOrDefault(g => g.Contains(face))?.ToList() ?? [face];
			var examples = faces.Where(f => f.Section == PersonFaceViewModel.Learns).ToDictionary(f => f.Face.FaceId, f => f.FaceKey);
			Viewer.Open(shown.Select(f => ItemOf(f, examples)).ToList(), Math.Max(shown.IndexOf(face), 0));
		}

		private PersonViewerItem ItemOf(PersonFileViewModel file)
			=> new(file.FileName, file.Path, file.IsVideo, file, null, null, FolderText(file.Path), WhyText(file.Why));

		private PersonViewerItem ItemOf(PersonFaceViewModel face, IReadOnlyDictionary<long, string> examples)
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
