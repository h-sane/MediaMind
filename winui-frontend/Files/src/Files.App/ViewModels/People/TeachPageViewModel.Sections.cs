// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;

namespace Files.App.ViewModels.People
{
	// A person's page lists files, one tile each. When the sort holds some of them back, the files
	// fall in three groups: in an inbox, only this person first (Ready), so the ones to move can be
	// skimmed; in a people folder, all of their files first (Their files). Then another face the
	// sort doubts (Check) and another face nobody has looked at (Other faces).
	// Backend: api/routes/folder_inbox.py.
	public sealed partial class TeachPageViewModel
	{
		private int section;
		private int readyCount;
		private int checkCount;
		private int otherCount;

		public int Section
		{
			get => section;
			set
			{
				if (SetProperty(ref section, value))
				{
					OnPropertyChanged(nameof(CanMoveFiles));
					ApplyFilter();
				}
			}
		}

		private bool SectionsActive => SelectedInboxPerson is { } p && p.Check.Count + p.Other.Count > 0;

		public Visibility SectionsVisibility => SectionsActive && FacesAreaVisibility == Visibility.Visible ? Visibility.Visible : Visibility.Collapsed;

		public string ReadyLabel => Utils.MediaMind.Counts.Format(
			(IsInbox ? Strings.MediaMind_TeachSectionReady : Strings.MediaMind_TeachSectionTheirs).GetLocalizedResource(), readyCount);

		public string CheckLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachSectionCheck.GetLocalizedResource(), checkCount);

		public string OtherLabel => Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachSectionOther.GetLocalizedResource(), otherCount);

		private void ResetSection()
		{
			section = 0;
			OnPropertyChanged(nameof(Section));
		}

		// A person's tile stands for the file, so an answer about them goes to every face of theirs in it.
		private List<long> FaceIdsOf(IEnumerable<TeachFaceTileViewModel> tiles)
		{
			var ids = new List<long>();
			foreach (var tile in tiles)
			{
				if (SelectedFilter?.Kind == TeachFilterKind.Person && tile.Face.PersonId is long person)
					ids.AddRange(allFaces.Where(f => f.Face.FileId == tile.Face.FileId && f.Face.PersonId == person).Select(f => f.Face.FaceId));
				else
					ids.Add(tile.Face.FaceId);
			}
			return ids.Distinct().ToList();
		}

		private static string Posix(string path) => path.Replace('\\', '/');

		// One tile per file for the person; in an inbox, the group the Section tab asks for.
		private IEnumerable<TeachFaceTileViewModel> PersonFiles(TeachFilterItem filter, IEnumerable<TeachFaceTileViewModel> inFolder)
		{
			static IEnumerable<TeachFaceTileViewModel> OnePerFile(IEnumerable<TeachFaceTileViewModel> faces)
				=> faces.GroupBy(f => f.Face.FileId).Select(g => g.OrderByDescending(f => f.IsExample).ThenByDescending(f => f.Face.Width).First());

			foreach (var f in allFaces)
			{
				f.Removable = false;
				f.Hint = null;
			}
			var mine = inFolder.Where(f => f.Face.PersonId == filter.PersonId && !AlreadyHome(f.Face.Path)).ToList();
			if (SelectedInboxPerson is not { } person)
				return OnePerFile(mine);

			var byFace = allFaces.ToDictionary(f => f.Face.FaceId);
			List<TeachFaceTileViewModel> Held(IReadOnlyList<InboxHeldFile> held)
			{
				var list = new List<TeachFaceTileViewModel>();
				foreach (var h in held)
				{
					if (!byFace.TryGetValue(h.FaceId, out var tile) || !string.IsNullOrEmpty(tile.Face.PersonName) || !InFolder(tile.Face.Path))
						continue;
					tile.Removable = true;
					tile.Hint = h.Suggestion is null ? null
						: h.Suggestion.Length == 0 ? Strings.MediaMind_TeachNotSureWho.GetLocalizedResource()
						: Utils.MediaMind.Counts.Format(Strings.MediaMind_TeachMaybe.GetLocalizedResource(), h.Suggestion);
					list.Add(tile);
				}
				return list;
			}

			var check = Held(person.Check);
			var other = Held(person.Other);
			var held = person.Check.Concat(person.Other).Select(h => Posix(h.Path)).ToHashSet(StringComparer.OrdinalIgnoreCase);
			// Someone else is named in the file: it waits in Groups, not here.
			var grouped = allFaces.Where(f => !string.IsNullOrEmpty(f.Face.PersonName)
				&& !string.Equals(f.Face.PersonName, filter.Name, StringComparison.CurrentCultureIgnoreCase)).Select(f => f.Face.FileId).ToHashSet();
			// A people folder is their home already: its first tab shows all of their files there.
			var ready = IsInbox
				? OnePerFile(mine.Where(f => !held.Contains(Posix(f.Face.Path)) && !grouped.Contains(f.Face.FileId))).ToList()
				: OnePerFile(mine).ToList();

			readyCount = ready.Count;
			checkCount = check.Count;
			otherCount = other.Count;
			OnPropertyChanged(nameof(ReadyLabel));
			OnPropertyChanged(nameof(CheckLabel));
			OnPropertyChanged(nameof(OtherLabel));
			OnPropertyChanged(nameof(SectionsVisibility));
			return section switch { 1 => check, 2 => other, _ => ready };
		}
	}
}
