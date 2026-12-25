// Copyright (c) Files Community
// Licensed under the MIT License.

using System.Text.RegularExpressions;

namespace Files.App.Utils.MediaMind
{
	// MediaMind's count strings are written in the plural ("{0} files"); this formats them and
	// says "1 file", "1 example" when the count is one, and makes the verb after it agree.
	internal static partial class Counts
	{
		private static readonly Dictionary<string, string> Singular = new()
		{
			["files"] = "file",
			["faces"] = "face",
			["examples"] = "example",
			["pictures and videos"] = "picture or video",
			["media files"] = "media file",
			["photos and videos"] = "photo or video",
			["photos or videos"] = "photo or video",
			["group pictures"] = "group picture",
			["pictures"] = "picture",
			["photos"] = "photo",
			["videos"] = "video",
			["copies"] = "copy",
			["extra copies"] = "extra copy",
			["sets"] = "set",
			["sets of copies"] = "set of copies",
			["sets of duplicates"] = "set of duplicates",
			["duplicates"] = "duplicate",
			["folders"] = "folder",
			["people"] = "person",
			["questions"] = "question",
		};

		private static readonly Dictionary<string, string> Agreeing = new()
		{
			[""] = "",
			[" look like ones"] = " looks like one",
			[" of pictures"] = " of a picture",
			[" need"] = " needs",
			[" stay"] = " stays",
			[" wait"] = " waits",
			[" move"] = " moves",
			[" are"] = " is",
			[" aren't"] = " isn't",
		};

		[GeneratedRegex(@"\b1 (new |more |)(pictures and videos|media files|photos and videos|photos or videos|sets of copies|sets of duplicates|extra copies|group pictures|duplicates|files|faces|examples|pictures|photos|videos|copies|sets|folders|people|questions)\b((?: look like ones| of pictures| need| stay| wait| move| are| aren't)?\b)")]
		private static partial Regex OneOf();

		public static string Format(string format, params object?[] args)
			=> OneOf().Replace(string.Format(format, args), m => "1 " + m.Groups[1].Value + Singular[m.Groups[2].Value] + Agreeing[m.Groups[3].Value]);
	}
}
