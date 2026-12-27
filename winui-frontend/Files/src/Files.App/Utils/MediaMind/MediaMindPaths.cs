// Copyright (c) Files Community
// Licensed under the MIT License.

using System.Collections.Concurrent;
using Windows.Win32;
using Windows.Win32.Foundation;

namespace Files.App.Utils.MediaMind
{
	// MediaMind: one spelling per folder for "which library holds this folder?".
	// A mapped drive (e.g. a Cryptomator vault on D:) and its network path
	// (\\cryptomator-vault\...) are the same folder; a library registered under one
	// must still match when the user browses the other.
	internal static class MediaMindPaths
	{
		private static readonly ConcurrentDictionary<string, string> DriveRoots = new(StringComparer.OrdinalIgnoreCase);

		public static string Canonical(string path)
		{
			path = path.Replace('/', '\\').TrimEnd('\\');
			if (path.Length >= 2 && char.IsLetter(path[0]) && path[1] == ':')
			{
				var drive = path[..2];
				// Only a mapping is remembered: a vault drive often mounts after the app starts,
				// and a cached "not mapped" would hide it for the whole session.
				if (!DriveRoots.TryGetValue(drive, out var remote))
				{
					remote = RemoteNameOf(drive);
					if (remote.Length > 0)
						DriveRoots[drive] = remote;
				}
				if (remote.Length > 0)
					path = remote + path[2..];
			}
			return path;
		}

		// The reverse: a network path back on the drive it is mapped to. The shell can't open some
		// network names (a vault's \\cryptomator-vault\... fails to parse) while its drive opens fine.
		public static string OnMappedDrive(string path)
		{
			if (!path.StartsWith(@"\\", StringComparison.Ordinal))
				return path;
			path = path.Replace('/', '\\').TrimEnd('\\');
			foreach (var letter in "DEFGHIJKLMNOPQRSTUVWXYZ")
			{
				var drive = letter + ":";
				var remote = RemoteNameOf(drive);
				if (remote.Length > 0 && (path.Equals(remote, StringComparison.OrdinalIgnoreCase)
					|| path.StartsWith(remote + "\\", StringComparison.OrdinalIgnoreCase)))
					return drive + path[remote.Length..] + (path.Length == remote.Length ? "\\" : string.Empty);
			}
			return path;
		}

		// Engine paths of a vault library carry its network name, which StorageFile, the media
		// player and the launcher reject; these open the same file on its drive.
		public static Windows.Foundation.IAsyncOperation<Windows.Storage.StorageFile> FileAsync(string path)
			=> Windows.Storage.StorageFile.GetFileFromPathAsync(OnMappedDrive(path));

		public static Uri FileUri(string path)
			=> new(OnMappedDrive(path));

		// A folder as a task shows it: on its drive letter, and with the middle left out when it is
		// long, so the drive and the folder itself both stay readable.
		public static string Short(string path, int max = 46)
		{
			path = OnMappedDrive(path);
			if (path.Length <= max)
				return path;
			var parts = path.TrimEnd('\\').Split('\\');
			var head = path.StartsWith(@"\\", StringComparison.Ordinal) ? @"\\" + parts[2] : parts[0];
			var tail = parts[^1];
			for (var i = parts.Length - 2; i > 0 && head.Length + tail.Length + parts[i].Length + 4 <= max; i--)
				tail = parts[i] + "\\" + tail;
			return $@"{head}\…\{tail}";
		}

		public static bool OnNetwork(string path)
			=> Canonical(path).StartsWith(@"\\", StringComparison.Ordinal);

		public static bool IsUnder(string path, string root)
		{
			path = Canonical(path);
			root = Canonical(root);
			return path.Equals(root, StringComparison.OrdinalIgnoreCase)
				|| path.StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase);
		}

		// "" when the drive is local (not mapped to a network path).
		private static unsafe string RemoteNameOf(string drive)
		{
			Span<char> remote = stackalloc char[512];
			uint length = (uint)remote.Length;
			return PInvoke.WNetGetConnection(drive, remote, ref length) == WIN32_ERROR.NO_ERROR
				? remote.ToString().TrimEnd('\0').Split('\0')[0].TrimEnd('\\')
				: string.Empty;
		}
	}
}
