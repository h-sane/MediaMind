// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Files.App.Utils.MediaMind;

namespace Files.App.ViewModels.UserControls.MediaMind
{
	// From the engine's answer (GET /v1/notices) to the folders, tiles and rows of the page. The number
	// on a tile is the engine's: a picture can wait under two people, so its rows need not add up to it.
	internal static class SuggestionsBuilder
	{
		public static List<SuggestionFolderViewModel> Build(NoticesData data)
		{
			var entries = data.Entries.ToLookup(e => e.LibraryId);
			return (data.Folders ?? [])
				.Select(f => new SuggestionFolderViewModel(f.LibraryId, f.LibraryName, MediaMindPaths.OnMappedDrive(f.Path), Tiles(f, entries[f.LibraryId].ToList())))
				.Where(f => f.Tiles.Count > 0)
				.ToList();
		}

		private static string Text(string key, params object[] args)
			=> Counts.Format(key.GetLocalizedResource(), args);

		private static string Leaf(string? folder)
			=> SystemIO.Path.GetFileName((folder ?? string.Empty).TrimEnd('\\'));

		private static List<SuggestionTileViewModel> Tiles(NoticeFolder folder, List<Notice> entries)
		{
			var tiles = new List<SuggestionTileViewModel>();
			void Add(string kind, int count, string summary, string hint, List<SuggestionRowViewModel> rows)
			{
				if (rows.Count > 0)
					tiles.Add(new SuggestionTileViewModel(kind, folder.LibraryId, folder.LibraryName, count, summary, hint, rows));
			}

			var teach = $"teach:{folder.LibraryId}:";
			var people = entries.Where(e => e.Kind == "person").ToList();

			var ready = people.Where(e => e.Ready > 0).OrderBy(e => e.Leaving).ThenByDescending(e => e.Ready).Select(e => new SuggestionRowViewModel(
				e.Key, e.Name ?? string.Empty,
				Text(e.Leaving ? Strings.MediaMindSuggest_ReadyLeaving : Strings.MediaMindSuggest_ReadyDetail, e.Ready, Leaf(e.Folder)),
				e.Ready, Person(teach, e, 0), folder: e.Folder, leaving: e.Leaving) { PersonName = e.Name }).ToList();
			var readyPeople = ready.Count;
			if (folder.GroupsReady > 0)
				ready.Add(new SuggestionRowViewModel("groupsready", Strings.MediaMindSuggest_GroupsReady.GetLocalizedResource(),
					Text(Strings.MediaMindSuggest_Pictures, folder.GroupsReady), folder.GroupsReady,
					new SuggestionTarget(teach, "groupsready"), folder.GroupsReadySample));
			Add(SuggestionTileViewModel.Ready, folder.ReadyFiles,
				readyPeople > 0 ? Text(Strings.MediaMindSuggest_ReadySummary, folder.ReadyFiles, readyPeople) : Text(Strings.MediaMindSuggest_Pictures, folder.ReadyFiles),
				Strings.MediaMindSuggest_ReadyHint.GetLocalizedResource(), ready);

			var faces = entries.Where(e => e.Kind == "review").Select(e => new SuggestionRowViewModel(
				e.Key, Strings.MediaMind_ReviewTab.GetLocalizedResource(), Text(Strings.MediaMindSuggest_ReviewDetail, e.Count),
				e.Count, new SuggestionTarget(teach, "review"), e.SamplePaths)).ToList();
			faces.AddRange(people.Where(e => e.Check + e.Other + e.Confirm > 0).OrderByDescending(e => e.Check + e.Other + e.Confirm).Select(e => new SuggestionRowViewModel(
				e.Key, e.Name ?? string.Empty, string.Join(", ", FaceParts(e)), e.Check + e.Other + e.Confirm,
				Person(teach, e, e.Check > 0 ? 1 : e.Other > 0 ? 2 : 3)) { PersonName = e.Name }));
			Add(SuggestionTileViewModel.Faces, folder.FaceFiles, Text(Strings.MediaMindSuggest_FacesSummary, folder.FaceFiles),
				Strings.MediaMindSuggest_FacesHint.GetLocalizedResource(), faces);

			var groups = entries.FirstOrDefault(e => e.Kind == "groups");
			if (groups is not null)
				Add(SuggestionTileViewModel.Groups, groups.Count, Text(Strings.MediaMindSuggest_GroupsSummary, groups.Count),
					Strings.MediaMindSuggest_GroupsHint.GetLocalizedResource(),
					(groups.Sets ?? []).Select(s => new SuggestionRowViewModel("groups:" + string.Join('|', s.Names), string.Join(", ", s.Names),
						Text(Strings.MediaMindSuggest_Pictures, s.Count), s.Count, new SuggestionTarget(teach, "groups"), s.SamplePaths)).ToList());

			var copies = entries.FirstOrDefault(e => e.Kind == "duplicates");
			if (copies is not null)
			{
				// The page starts on the set named in its address, and on the list that set is in.
				var rows = new List<SuggestionRowViewModel>();
				if (copies.Exact is not null)
					rows.Add(new SuggestionRowViewModel("exact", Strings.MediaMindSuggest_Exact.GetLocalizedResource(),
						Text(Strings.MediaMindSuggest_ExactDetail, copies.Exact.Sets, copies.Exact.Bytes.ToSizeString()), copies.Exact.Sets,
						new SuggestionTarget($"duplicates:{folder.LibraryId}:{copies.Exact.First}:"), copies.Exact.SamplePaths));
				if (copies.Lookalike is not null)
					rows.Add(new SuggestionRowViewModel("lookalike", Strings.MediaMindSuggest_LookAlike.GetLocalizedResource(),
						Text(Strings.MediaMindSuggest_LookAlikeDetail, copies.Lookalike.Sets), copies.Lookalike.Sets,
						new SuggestionTarget($"duplicates:{folder.LibraryId}:{copies.Lookalike.First}:"), copies.Lookalike.SamplePaths));
				var sets = rows.Sum(r => r.Count);
				Add(SuggestionTileViewModel.Duplicates, sets, Text(Strings.MediaMindSuggest_DuplicatesSummary, sets),
					copies.Elsewhere > 0 ? Text(Strings.MediaMindSuggest_DuplicatesElsewhere, copies.Elsewhere) : Strings.MediaMindSuggest_DuplicatesHint.GetLocalizedResource(), rows);
			}

			var wrong = entries.Where(e => e.Kind == "misplaced").ToList();
			Add(SuggestionTileViewModel.Misplaced, wrong.Sum(e => e.Count), Text(Strings.MediaMindSuggest_MisplacedSummary, wrong.Sum(e => e.Count)),
				Strings.MediaMindSuggest_MisplacedHint.GetLocalizedResource(),
				wrong.Select(e => new SuggestionRowViewModel(e.Key, e.Name ?? string.Empty, Text(Strings.MediaMindSuggest_MisplacedDetail, e.Count, Leaf(e.Folder)),
					e.Count, new SuggestionTarget(MediaMindPaths.OnMappedDrive(e.Folder ?? e.Path)), e.SamplePaths) { PersonName = e.Name }).ToList());
			return tiles;
		}

		private static SuggestionTarget Person(string address, Notice e, int section)
			=> new(address, e.PersonId is long id ? $"p{id}" : $"n{e.Name}", e.Name ?? string.Empty, section);

		private static IEnumerable<string> FaceParts(Notice e)
		{
			if (e.Check > 0)
				yield return Text(Strings.MediaMindNotice_Check, e.Check);
			if (e.Other > 0)
				yield return Text(Strings.MediaMindNotice_Other, e.Other);
			if (e.Confirm > 0)
				yield return Text(Strings.MediaMindNotice_Confirm, e.Confirm);
		}
	}
}
