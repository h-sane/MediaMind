// Copyright (c) Files Community
// Licensed under the MIT License.

using Microsoft.Extensions.Logging;
using Files.App.Views.People;
using Files.App.Views.Studio;
using System.Collections.Concurrent;

namespace Files.App.Utils.MediaMind
{
	// MediaMind's own pages are opened by an address, not a folder: "teach:{library}:{under}"
	// (Who's who), "duplicates:{library}:{group}:{under}", "studio:{library}:{group}:{under}" (a
	// set's pictures in the Studio), "group:…", "suggestions:", "People" ("people-in:{folder}" shows one
	// group) and "people:{tab}:{person}" (one person's page). The shell
	// treated those as folders wherever it only had the address: a restored tab opened
	// "teach:…" as a drive ("Drive unplugged"), the tab showed the address itself, and Home did
	// nothing because these pages share the Home working directory (2026-09-27).
	internal static class MediaMindPages
	{
		private static readonly ConcurrentDictionary<string, string> LibraryNames = new();
		private static readonly ConcurrentDictionary<string, string> LibraryPaths = new();

		public static bool IsTeach(string? path)
			=> path?.StartsWith("teach:", StringComparison.Ordinal) == true;

		public static bool IsDuplicates(string? path)
			=> path?.StartsWith("duplicates:", StringComparison.Ordinal) == true;

		public static bool IsStudio(string? path)
			=> path?.StartsWith("studio:", StringComparison.Ordinal) == true;

		// One person's page, on one of its tabs (PersonPageViewModel.Tabs).
		private const string PersonPrefix = "people:";

		public const string PeopleInPrefix = "people-in:";

		private static readonly ConcurrentDictionary<string, string> PersonNames = new();

		public static string PersonAddress(string person, string? name, int tab = 0)
		{
			if (!string.IsNullOrEmpty(name))
				PersonNames[person] = name;
			return $"{PersonPrefix}{tab}:{person}";
		}

		public static bool TryPerson(string? path, out string person, out int tab)
		{
			person = string.Empty;
			tab = 0;
			if (path?.StartsWith(PersonPrefix, StringComparison.Ordinal) != true)
				return false;
			var parts = path.Split(':', 3);
			if (parts.Length < 3 || !int.TryParse(parts[1], out tab))
				return false;
			person = parts[2];
			return true;
		}

		// "n:{the name in small letters}": good enough for a tab restored before the page is read.
		private static string PersonTitle(string person)
			=> PersonNames.TryGetValue(person, out var name) ? name
				: person.StartsWith("n:", StringComparison.Ordinal)
					? System.Globalization.CultureInfo.CurrentCulture.TextInfo.ToTitleCase(person[2..])
					: Strings.People.GetLocalizedResource();

		public static bool IsPeople(string? path)
			=> path == "People" || path?.StartsWith(PeopleInPrefix, StringComparison.Ordinal) == true || TryPerson(path, out _, out _);

		// The Studio on pictures named one by one (from Suggestions), not on a Duplicates set:
		// "studio:files:{the paths, one per line, as base64url}". The paths ride in the address so a
		// restored tab still shows them.
		private const string StudioFilesPrefix = "studio:files:";

		public static string StudioFilesAddress(IEnumerable<string> paths)
			=> StudioFilesPrefix + Convert.ToBase64String(System.Text.Encoding.UTF8.GetBytes(string.Join('\n', paths)))
				.TrimEnd('=').Replace('+', '-').Replace('/', '_');

		public static bool TryStudioFiles(string? path, out List<string> paths)
		{
			paths = [];
			if (path?.StartsWith(StudioFilesPrefix, StringComparison.Ordinal) != true)
				return false;
			try
			{
				var text = path[StudioFilesPrefix.Length..].Replace('-', '+').Replace('_', '/');
				text = text.PadRight(text.Length + (4 - text.Length % 4) % 4, '=');
				paths = System.Text.Encoding.UTF8.GetString(Convert.FromBase64String(text))
					.Split('\n', StringSplitOptions.RemoveEmptyEntries).ToList();
			}
			catch (FormatException)
			{
			}
			return true;
		}

		// Pages about a folder of a library: Refresh reloads them, Up goes to that folder.
		public static bool IsFolderPage(string? path)
			=> IsTeach(path) || IsDuplicates(path) || IsStudio(path);

		// Pages opened on a folder: the path bar shows that folder, not the page's name.
		public static bool IsAboutFolder(string? path)
			=> IsFolderPage(path) || path?.StartsWith("group:", StringComparison.Ordinal) == true;

		// The folder's own path, so each part of it still leads there. The title stands in until
		// the folder is known, and stays if it can't be (engine down).
		public static async Task ShowFolderPathAsync(IShellPage shell, string address, string title)
		{
			var bar = shell.ToolbarViewModel.PathComponents;
			var placeholder = new PathBoxItem() { Title = title, Path = address };
			bar.Clear();
			bar.Add(placeholder);
			try
			{
				var folder = await BaseFolderAsync(address);
				// Still ours: another page may have written the bar while the folder was looked up.
				if (folder is not null && bar.Count == 1 && ReferenceEquals(bar[0], placeholder))
					await shell.UpdatePathUIToWorkingDirectoryAsync(folder);
			}
			catch (Exception ex)
			{
				Ioc.Default.GetRequiredService<ILogger<App>>().LogWarning(ex, "MediaMind: path bar update failed");
			}
		}

		// The folder the tab is on: what typing, searching and commands start from. MediaMind's
		// pages work out of "Home", so theirs is the folder the path bar shows.
		public static string? FolderOf(IShellPage? shell)
		{
			var address = CurrentAddress(shell);
			var shown = IsAboutFolder(address) ? shell!.ToolbarViewModel.PathComponents.LastOrDefault()?.Path : null;
			return shown is not null && shown != address ? shown : shell?.ShellViewModel?.WorkingDirectory;
		}

		// The address of the page the tab shows now (teach:…, a folder path, Home).
		public static string? CurrentAddress(IShellPage? shell)
			=> (shell as Views.Shells.BaseShellPage)?.TabBarItemParameter?.NavigationParameter as string;

		// teach:{id}:{under} | teach::{folder} | duplicates:{id}:{group}:{under} | duplicates:::{folder}
		private static (string LibraryId, string Under, string Folder) Parse(string path)
		{
			var teach = IsTeach(path);
			var parts = path.Split(':', teach ? 3 : 4);
			var libraryId = parts.Length > 1 ? parts[1] : string.Empty;
			var last = parts.Length > 0 ? parts[^1] : string.Empty;
			return libraryId.Length > 0 ? (libraryId, last, string.Empty) : (string.Empty, string.Empty, last);
		}

		// The folder the page is about, on disk: where Up, and the page's button pressed again, go back to.
		public static async Task<string?> BaseFolderAsync(string path)
		{
			// Pictures named one by one: the first one's folder.
			if (TryStudioFiles(path, out var files))
				return files.Count > 0 && SystemIO.Path.GetDirectoryName(files[0]) is { Length: > 0 } first ? MediaMindPaths.OnMappedDrive(first) : null;
			// group:{libraryId}:{path under it}
			var group = path.StartsWith("group:", StringComparison.Ordinal) ? path.Split(':', 3) : null;
			var (libraryId, under, folder) = group is { Length: 3 } ? (group[1], group[2], string.Empty) : Parse(path);
			if (libraryId.Length == 0)
				return folder.Length > 0 ? MediaMindPaths.OnMappedDrive(folder) : null;
			await LibraryNameAsync(libraryId);
			if (!LibraryPaths.TryGetValue(libraryId, out var root))
				return null;
			// A vault library is registered by its network name; show and open it on its drive.
			return MediaMindPaths.OnMappedDrive(under.Length == 0 ? root : SystemIO.Path.Combine(root, under.Replace('/', '\\')));
		}

		// The same folder in the other page: Who's who <-> Duplicates.
		public static string SwitchAddress(string path, bool toTeach)
		{
			var (libraryId, under, folder) = Parse(path);
			if (toTeach)
				return libraryId.Length > 0 ? $"teach:{libraryId}:{under}" : $"teach::{folder}";
			return libraryId.Length > 0 ? $"duplicates:{libraryId}::{under}" : $"duplicates:::{folder}";
		}

		public static bool IsPage(string? path)
			=> PageTypeFor(path) is not null;

		public static Type? PageTypeFor(string? path)
		{
			if (path is null)
				return null;
			if (path.StartsWith("teach:", StringComparison.Ordinal))
				return typeof(TeachPage);
			if (path.StartsWith("duplicates:", StringComparison.Ordinal))
				return typeof(DuplicatesPage);
			if (path.StartsWith("studio:", StringComparison.Ordinal))
				return typeof(StudioPage);
			if (path.StartsWith("group:", StringComparison.Ordinal))
				return typeof(PeopleGroupPage);
			if (path.StartsWith(SuggestionsNavigation.Address, StringComparison.Ordinal))
				return typeof(Views.MediaMind.SuggestionsPage);
			if (TryPerson(path, out _, out _))
				return typeof(PersonPage);
			if (IsPeople(path))
				return typeof(PeopleHomePage);
			return null;
		}

		// The tab's name, as the page's own title says it: "Who's who in Holiday 2024".
		public static async Task<string?> TitleForAsync(string path)
		{
			if (TryPerson(path, out var person, out _))
				return PersonTitle(person);
			if (IsPeople(path))
				return Strings.People.GetLocalizedResource();
			if (path.StartsWith(SuggestionsNavigation.Address, StringComparison.Ordinal))
				return Strings.MediaMind_Suggestions.GetLocalizedResource();
			// group:{id}:{path}: the group's folder, or the library itself
			if (path.StartsWith("group:", StringComparison.Ordinal))
			{
				var group = path.Split(':', 3);
				var folder = group.Length > 2 ? group[2].Trim('/', '\\') : string.Empty;
				return folder.Length > 0
					? folder.Split('/', '\\')[^1]
					: (group.Length > 1 ? await LibraryNameAsync(group[1]) : null) ?? Strings.People.GetLocalizedResource();
			}
			if (TryStudioFiles(path, out _))
				return Strings.MediaMind_StudioTitle.GetLocalizedResource();
			var isTeach = path.StartsWith("teach:", StringComparison.Ordinal);
			var isStudio = IsStudio(path);
			if (!isTeach && !isStudio && !path.StartsWith("duplicates:", StringComparison.Ordinal))
				return null;

			// teach:{id}:{under} | teach::{folder} | duplicates:{id}:{group}:{under} | duplicates:::{folder}
			var parts = path.Split(':', isTeach ? 3 : 4);
			var libraryId = parts.Length > 1 ? parts[1] : string.Empty;
			var name = libraryId.Length > 0
				? await LibraryNameAsync(libraryId)
				: SystemIO.Path.GetFileName((parts.Length > 0 ? parts[^1] : string.Empty).TrimEnd('\\', '/'));
			// Duplicates (and a set's Studio) opened from a subfolder: the tab names the folder.
			if (!isTeach && libraryId.Length > 0 && parts.Length > 3 && parts[3].Trim('/').Length > 0)
				name = parts[3].Trim('/').Split('/')[^1];
			var key = isTeach ? Strings.MediaMind_TeachTitleFor : isStudio ? Strings.MediaMind_StudioTitleFor : Strings.MediaMind_DupTitleFor;
			return string.IsNullOrEmpty(name)
				? (isTeach ? Strings.MediaMind_TeachTitle : isStudio ? Strings.MediaMind_StudioTitle : Strings.MediaMind_DupTitle).GetLocalizedResource()
				: string.Format(key.GetLocalizedResource(), name);
		}

		public static string GlyphFor(string path)
			=> IsStudio(path) ? "\uE91B" : path.StartsWith("duplicates:", StringComparison.Ordinal) ? "" : "";

		private static async Task<string?> LibraryNameAsync(string libraryId)
		{
			if (LibraryNames.TryGetValue(libraryId, out var name) && LibraryPaths.ContainsKey(libraryId))
				return name;
			try
			{
				var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
				if (await engine.EnsureStartedAsync(CancellationToken.None) && engine.Api is not null)
					foreach (var library in await engine.Api.Libraries.ListAsync())
					{
						LibraryNames[library.Id] = library.Name;
						LibraryPaths[library.Id] = library.Path;
					}
			}
			// The engine is down: the tab says "Who's who" without the folder's name.
			catch (Exception)
			{
			}
			return LibraryNames.TryGetValue(libraryId, out name) ? name : null;
		}
	}
}
