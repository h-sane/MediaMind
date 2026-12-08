// Copyright (c) Files Community
// Licensed under the MIT License.

using System.IO;
using Windows.Storage;

namespace Files.App.Utils.CommandLine
{
	// A "files-dev:" link can come from a web page or a document. The app signs the links it opens
	// itself; every other link may only show a local folder.
	internal static class LinkGuard
	{
		private static string Key
		{
			get
			{
				var values = ApplicationData.Current.LocalSettings.Values;
				if (values["LINK_KEY"] is not string key)
					values["LINK_KEY"] = key = Guid.NewGuid().ToString("N");
				return key;
			}
		}

		public static Uri Sign(string link)
			=> new($"{link}&key={Key}");

		// The query without the signature, and whether the signature was ours.
		public static string Read(Uri uri, out bool ours)
		{
			var query = uri.Query.TrimStart('?');
			var at = query.LastIndexOf("&key=", StringComparison.Ordinal);
			ours = at >= 0 && query[(at + 5)..] == Key;
			return at >= 0 ? query[..at] : query;
		}

		// No network, shell or device location, and no page that adds a folder and scans it unasked.
		public static bool IsSafeTarget(string value)
		{
			var path = value.Trim().Trim('"').Replace('/', '\\');
			return !path.StartsWith("\\\\", StringComparison.Ordinal)
				&& !path.StartsWith("shell:", StringComparison.OrdinalIgnoreCase)
				&& !path.StartsWith("::{", StringComparison.Ordinal)
				&& !value.Contains("duplicates:::", StringComparison.OrdinalIgnoreCase)
				&& !value.Contains("teach::", StringComparison.OrdinalIgnoreCase);
		}

		// What a link's command line may do: open and select. -OutputPath only into the temp folder
		// (the file dialogs use it); -Tag, which writes to files, never.
		public static ParsedCommands Restrict(ParsedCommands commands)
		{
			var allowed = new ParsedCommands();
			allowed.AddRange(commands.Where(command => command.Type switch
			{
				ParsedCommandType.OpenDirectory or ParsedCommandType.OpenPath or ParsedCommandType.SelectItem
					or ParsedCommandType.Unknown => IsSafeTarget(command.Payload),
				ParsedCommandType.OutputPath => IsInTemp(command.Payload),
				_ => false,
			}));
			return allowed;
		}

		private static bool IsInTemp(string path)
			=> Path.IsPathFullyQualified(path)
				&& Path.GetFullPath(path).StartsWith(Path.GetFullPath(Path.GetTempPath()), StringComparison.OrdinalIgnoreCase);
	}
}
