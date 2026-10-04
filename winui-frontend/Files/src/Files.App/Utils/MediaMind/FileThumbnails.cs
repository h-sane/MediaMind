// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;

namespace Files.App.Utils.MediaMind
{
	// The engine serves a file's thumbnail (a video's poster frame too) by library and
	// library-relative path; the inbox and arrival jobs report absolute paths. Null when no
	// library holds the file.
	internal static class FileThumbnails
	{
		public static async Task<byte[]?> GetAsync(MediaMindApiClient api, string absolutePath, int size, CancellationToken ct)
		{
			var path = MediaMindPaths.Canonical(absolutePath);
			Library? holder = null;
			var holderRoot = string.Empty;
			foreach (var library in await api.Libraries.ListAsync(ct))
			{
				var root = MediaMindPaths.Canonical(library.Path);
				if (path.Length > root.Length + 1
					&& path.StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase)
					&& root.Length > holderRoot.Length)
				{
					holder = library;
					holderRoot = root;
				}
			}
			if (holder is null)
				return null;

			var relative = path.Substring(holderRoot.Length + 1).Replace('\\', '/');
			return await api.Teach.FileThumbnailAsync(holder.Id, relative, size, ct);
		}
	}
}
