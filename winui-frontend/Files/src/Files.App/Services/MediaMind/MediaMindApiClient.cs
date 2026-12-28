// Copyright (c) Files Community
// Licensed under the MIT License.

using System.Diagnostics;
using System.Net;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization.Metadata;

namespace Files.App.Services.MediaMind
{
	/// <summary>
	/// Thrown for a non-2xx response from the MediaMind engine. Mirrors client.ts's
	/// <c>request()</c>, which throws <c>Error(detail)</c> using the response body's
	/// <c>detail</c> field when present.
	/// </summary>
	public sealed class MediaMindApiException(string detail, HttpStatusCode statusCode) : Exception(detail)
	{
		public HttpStatusCode StatusCode { get; } = statusCode;

		/// <summary>
		/// True for the engine's 409 <c>library_offline</c> response (ADR-0004): the
		/// library's drive is unmounted and it has no off-drive index yet. Mirrors
		/// client.ts's <c>isLibraryOffline</c>.
		/// </summary>
		public bool IsLibraryOffline => StatusCode is HttpStatusCode.Conflict && Message == "library_offline";
	}

	/// <summary>
	/// Typed client for the MediaMind engine's HTTP surface. Mirrors
	/// <c>app/src/renderer/src/api/client.ts</c>'s <c>api</c> object 1:1 — group
	/// names, method names, and endpoint shapes match; keep the two in sync.
	/// Bound to an <see cref="HttpClient"/> that already has <c>BaseAddress</c> and
	/// the <c>X-MediaMind-Token</c> header preset (see <see cref="MediaMindEngineService"/>).
	/// </summary>
	public sealed class MediaMindApiClient
	{
		private readonly HttpClient _http;

		public MediaMindApiClient(HttpClient http)
		{
			_http = http;
			Libraries = new(this);
			Files = new(this);
			Fs = new(this);
			FsOps = new(this);
			Scans = new(this);
			Jobs = new(this);
			Duplicates = new(this);
			Providers = new(this);
			Organize = new(this);
			Pending = new(this);
			MultiPerson = new(this);
			Persons = new(this);
			DuplicateFlags = new(this);
			Bindings = new(this);
			FacesPrep = new(this);
			GlobalPeople = new(this);
			PeopleView = new(this);
			Unprocessed = new(this);
			Teach = new(this);
			Inbox = new(this);
			Studio = new(this);
		}

		// How many replies were the last run's, shown while the engine works out new ones
		// (core/kept_answers.py): whoever got one asks again.
		private int keptReplies;
		public int KeptReplies => Volatile.Read(ref keptReplies);

		public Task<Health> HealthAsync(CancellationToken ct = default)
			=> GetAsync("/v1/health", MediaMindJsonContext.Default.Health, ct);

		public LibrariesApi Libraries { get; }
		public FilesApi Files { get; }
		public FsApi Fs { get; }
		public FsOpsApi FsOps { get; }
		public ScansApi Scans { get; }
		public JobsApi Jobs { get; }
		public DuplicatesApi Duplicates { get; }
		public ProvidersApi Providers { get; }
		public OrganizeApi Organize { get; }
		public PendingApi Pending { get; }
		public MultiPersonApi MultiPerson { get; }
		public PersonsApi Persons { get; }
		public DuplicateFlagsApi DuplicateFlags { get; }
		public BindingsApi Bindings { get; }
		public FacesPrepApi FacesPrep { get; }
		public GlobalPeopleApi GlobalPeople { get; }
		public PeopleViewApi PeopleView { get; }
		public UnprocessedApi Unprocessed { get; }
		public TeachApi Teach { get; }
		public InboxApi Inbox { get; }
		public StudioApi Studio { get; }

		// -------------------------------------------------------------------
		// Core request plumbing
		// -------------------------------------------------------------------

		internal Task<TResponse> GetAsync<TResponse>(string path, JsonTypeInfo<TResponse> responseType, CancellationToken ct)
			=> SendAsync(HttpMethod.Get, path, null, responseType, ct);

		internal Task<TResponse> PostAsync<TResponse>(string path, JsonTypeInfo<TResponse> responseType, CancellationToken ct)
			=> SendAsync(HttpMethod.Post, path, null, responseType, ct);

		internal Task<TResponse> PostAsync<TBody, TResponse>(string path, TBody body, JsonTypeInfo<TBody> bodyType, JsonTypeInfo<TResponse> responseType, CancellationToken ct)
			=> SendAsync(HttpMethod.Post, path, JsonSerializer.Serialize(body, bodyType), responseType, ct);

		internal Task<TResponse> PatchAsync<TBody, TResponse>(string path, TBody body, JsonTypeInfo<TBody> bodyType, JsonTypeInfo<TResponse> responseType, CancellationToken ct)
			=> SendAsync(HttpMethod.Patch, path, JsonSerializer.Serialize(body, bodyType), responseType, ct);

		internal Task<TResponse> PutAsync<TBody, TResponse>(string path, TBody body, JsonTypeInfo<TBody> bodyType, JsonTypeInfo<TResponse> responseType, CancellationToken ct)
			=> SendAsync(HttpMethod.Put, path, JsonSerializer.Serialize(body, bodyType), responseType, ct);

		internal Task<TResponse> DeleteAsync<TResponse>(string path, JsonTypeInfo<TResponse> responseType, CancellationToken ct)
			=> SendAsync(HttpMethod.Delete, path, null, responseType, ct);

		internal Task DeleteAsync(string path, CancellationToken ct)
			=> SendAsync(HttpMethod.Delete, path, null, ct);

		internal Task<byte[]> GetBytesAsync(string path, CancellationToken ct)
			=> GetBytesAsync(path, [], ct);

		// attempts: how long each try may take before the last, open-ended one. The engine keeps what it
		// made for a request that was given up, so asking again is quick.
		internal async Task<byte[]> GetBytesAsync(string path, TimeSpan[] attempts, CancellationToken ct)
		{
			foreach (var longest in attempts)
			{
				using var limit = CancellationTokenSource.CreateLinkedTokenSource(ct);
				limit.CancelAfter(longest);
				try
				{
					return await GetBytesOnceAsync(path, limit.Token).ConfigureAwait(false);
				}
				catch (OperationCanceledException) when (!ct.IsCancellationRequested)
				{
				}
			}
			return await GetBytesOnceAsync(path, ct).ConfigureAwait(false);
		}

		private async Task<byte[]> GetBytesOnceAsync(string path, CancellationToken ct)
		{
			using var response = await SendRequestAsync(HttpMethod.Get, path, null, ct).ConfigureAwait(false);
			await EnsureSuccessAsync(response, ct).ConfigureAwait(false);
			return await response.Content.ReadAsByteArrayAsync(ct).ConfigureAwait(false);
		}

		internal async Task<byte[]> PostForBytesAsync<TBody>(string path, TBody body, JsonTypeInfo<TBody> bodyType, CancellationToken ct)
		{
			using var response = await SendRequestAsync(HttpMethod.Post, path, JsonSerializer.Serialize(body, bodyType), ct).ConfigureAwait(false);
			await EnsureSuccessAsync(response, ct).ConfigureAwait(false);
			return await response.Content.ReadAsByteArrayAsync(ct).ConfigureAwait(false);
		}

		internal System.Net.Http.Headers.HttpRequestHeaders DefaultHeaders
			=> _http.DefaultRequestHeaders;

		internal Uri BuildUri(string path)
			=> new(_http.BaseAddress!, path);

		// Nothing here comes back to the calling thread, so replies are parsed off the UI thread.
		private async Task<TResponse> SendAsync<TResponse>(HttpMethod method, string path, string? jsonBody, JsonTypeInfo<TResponse> responseType, CancellationToken ct)
		{
			using var response = await SendRequestAsync(method, path, jsonBody, ct).ConfigureAwait(false);
			await EnsureSuccessAsync(response, ct).ConfigureAwait(false);

			if (response.StatusCode is HttpStatusCode.NoContent)
				return default!;
			if (response.Headers.Contains("X-MediaMind-Kept"))
				Interlocked.Increment(ref keptReplies);

			var stream = await response.Content.ReadAsStreamAsync(ct).ConfigureAwait(false);
			return (await JsonSerializer.DeserializeAsync(stream, responseType, ct).ConfigureAwait(false))!;
		}

		private async Task SendAsync(HttpMethod method, string path, string? jsonBody, CancellationToken ct)
		{
			using var response = await SendRequestAsync(method, path, jsonBody, ct).ConfigureAwait(false);
			await EnsureSuccessAsync(response, ct).ConfigureAwait(false);
		}

		private static readonly TimeSpan BusyLimit = TimeSpan.FromHours(12);

		// An action the engine could not start only because new files are being read did nothing yet
		// (X-MediaMind-Busy, FolderBusy in core/jobs.py): it is sent again until the folder is free, so
		// no page has to handle it. The engine reads no further files there while an action waits.
		// Something was changed through the engine, from whichever page: what is on screen may be old.
		// Raised on any thread, before the answer reaches whoever asked.
		public static event Action? Wrote;

		private async Task<HttpResponseMessage> SendRequestAsync(HttpMethod method, string path, string? jsonBody, CancellationToken ct)
		{
			var started = Stopwatch.StartNew();
			while (true)
			{
				var response = await SendOnceAsync(method, path, jsonBody, ct).ConfigureAwait(false);
				if (!response.Headers.Contains("X-MediaMind-Busy") || started.Elapsed > BusyLimit)
				{
					// A plan only says what would happen, and a job says itself when it is over.
					if (method != HttpMethod.Get && response.IsSuccessStatusCode && response.StatusCode != HttpStatusCode.Accepted && !path.Split('?')[0].EndsWith("plan", StringComparison.Ordinal))
						Wrote?.Invoke();
					return response;
				}
				response.Dispose();
				await Task.Delay(1000, ct).ConfigureAwait(false);
			}
		}

		// HttpClient reports its own 100 s limit as a cancelled task, whose text means nothing on screen.
		private async Task<HttpResponseMessage> SendOnceAsync(HttpMethod method, string path, string? jsonBody, CancellationToken ct)
		{
			using var request = BuildRequest(method, path, jsonBody);
			try
			{
				return await _http.SendAsync(request, ct).ConfigureAwait(false);
			}
			catch (OperationCanceledException ex) when (!ct.IsCancellationRequested)
			{
				throw new TimeoutException(Strings.MediaMind_EngineBusy.GetLocalizedResource(), ex);
			}
		}

		private static HttpRequestMessage BuildRequest(HttpMethod method, string path, string? jsonBody)
		{
			var request = new HttpRequestMessage(method, path);
			if (jsonBody is not null)
				request.Content = new StringContent(jsonBody, Encoding.UTF8, "application/json");
			return request;
		}

		private static async Task EnsureSuccessAsync(HttpResponseMessage response, CancellationToken ct)
		{
			if (response.IsSuccessStatusCode)
				return;

			var detail = response.ReasonPhrase ?? response.StatusCode.ToString();
			try
			{
				var body = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
				using var doc = JsonDocument.Parse(body);
				if (doc.RootElement.TryGetProperty("detail", out var d) && d.ValueKind is JsonValueKind.String)
					detail = d.GetString() ?? detail;
			}
			catch
			{
				// Non-JSON error body — keep the status-derived detail.
			}

			throw new MediaMindApiException(detail, response.StatusCode);
		}

		private static string Q(string value) => Uri.EscapeDataString(value);

		// -------------------------------------------------------------------
		// api.libraries
		// -------------------------------------------------------------------

		public sealed class LibrariesApi(MediaMindApiClient c)
		{
			public Task<List<Library>> ListAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/libraries", MediaMindJsonContext.Default.ListLibrary, ct);

			public Task<Library> AddAsync(string path, CancellationToken ct = default)
				=> c.PostAsync("/v1/libraries", new PathBody(path), MediaMindJsonContext.Default.PathBody, MediaMindJsonContext.Default.Library, ct);

			public Task RemoveAsync(string id, CancellationToken ct = default)
				=> c.DeleteAsync($"/v1/libraries/{Q(id)}", ct);

			public Task<WatchStatus> WatchStatusAsync(string path, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/watch?path={Q(path)}", MediaMindJsonContext.Default.WatchStatus, ct);

			// Files still being written by another program; no scan reads them until they are whole.
			public Task<List<DownloadingFile>> DownloadingAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/downloading", MediaMindJsonContext.Default.ListDownloadingFile, ct);

			public Task<WatchStatus> WatchStatusOfLibraryAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/watch?library_id={Q(libraryId)}", MediaMindJsonContext.Default.WatchStatus, ct);

			// Watching on registers a never-scanned folder; off only unmarks it.
			public Task<WatchStatus> SetWatchAsync(string path, bool watched, bool? faces = null, string? role = null, CancellationToken ct = default)
				=> c.PutAsync("/v1/libraries/watch", new WatchBody(path, watched, faces, role), MediaMindJsonContext.Default.WatchBody, MediaMindJsonContext.Default.WatchStatus, ct);

			public Task<FolderChoices> FolderChoicesAsync(string path, CancellationToken ct = default)
				=> c.GetAsync($"/v1/folder-choices?path={Q(path)}", MediaMindJsonContext.Default.FolderChoices, ct);

			public Task<FolderChoicesResult> SetFolderChoicesAsync(FolderChoicesBody body, CancellationToken ct = default)
				=> c.PutAsync("/v1/folder-choices", body, MediaMindJsonContext.Default.FolderChoicesBody, MediaMindJsonContext.Default.FolderChoicesResult, ct);
		}

		// -------------------------------------------------------------------
		// api.files
		// -------------------------------------------------------------------

		public sealed class FilesApi(MediaMindApiClient c)
		{
			public Task<LibraryFiles> ListAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/files", MediaMindJsonContext.Default.LibraryFiles, ct);

			public Uri PreviewUrl(string libraryId, string path, int size = 2560)
				=> c.BuildUri($"/v1/libraries/{Q(libraryId)}/files/preview?path={Q(path)}&size={size}");

			public Uri RawUrl(string libraryId, string path)
				=> c.BuildUri($"/v1/libraries/{Q(libraryId)}/files/raw?path={Q(path)}");
		}

		// -------------------------------------------------------------------
		// api.fs (+ quickAccess, recent, settings, discovery)
		// -------------------------------------------------------------------

		public sealed class FsApi
		{
			private readonly MediaMindApiClient _c;

			public FsApi(MediaMindApiClient c)
			{
				_c = c;
				QuickAccess = new(c);
				Recent = new(c);
				Settings = new(c);
				Discovery = new(c);
			}

			public QuickAccessApi QuickAccess { get; }
			public RecentApi Recent { get; }
			public SettingsApi Settings { get; }
			public DiscoveryApi Discovery { get; }

			public Task<List<Drive>> DrivesAsync(CancellationToken ct = default)
				=> _c.GetAsync("/v1/fs/drives", MediaMindJsonContext.Default.ListDrive, ct);

			public Task<BrowseDir> ListAsync(string path, CancellationToken ct = default)
				=> _c.GetAsync($"/v1/fs/list?path={Q(path)}", MediaMindJsonContext.Default.BrowseDir, ct);

			public Task<HasMediaResult> HasMediaAsync(IReadOnlyList<string> paths, CancellationToken ct = default)
				=> _c.GetAsync($"/v1/fs/has-media?{string.Join('&', paths.Select(p => $"paths={Q(p)}"))}", MediaMindJsonContext.Default.HasMediaResult, ct);

			public Task<byte[]> ThumbnailAsync(string path, int size = 256, CancellationToken ct = default)
				=> _c.GetBytesAsync($"/v1/fs/thumbnail?path={Q(path)}&size={size}", ct);

			// Only one that is kept already: answered at once, empty when there is none.
			public Task<byte[]> KeptThumbnailAsync(string path, int size = 256, CancellationToken ct = default)
				=> _c.GetBytesAsync($"/v1/fs/thumbnail?path={Q(path)}&size={size}&cached=true", ct);

			public Task<OkResult> PrewarmAsync(string path, int size, CancellationToken ct = default)
				=> _c.GetAsync($"/v1/fs/prewarm?path={Q(path)}&size={size}", MediaMindJsonContext.Default.OkResult, ct);

			public Uri PreviewUrl(string path, int size = 2560)
				=> _c.BuildUri($"/v1/fs/preview?path={Q(path)}&size={size}");

			public Uri RawUrl(string path)
				=> _c.BuildUri($"/v1/fs/raw?path={Q(path)}");

			public Task<BrowseMetadata> MetadataAsync(string path, CancellationToken ct = default)
				=> _c.GetAsync($"/v1/fs/metadata?path={Q(path)}", MediaMindJsonContext.Default.BrowseMetadata, ct);

			public Task<FolderStats> FolderStatsAsync(string path, CancellationToken ct = default)
				=> _c.GetAsync($"/v1/fs/folder-stats?path={Q(path)}", MediaMindJsonContext.Default.FolderStats, ct);

			public Task<FolderFaces> FolderFacesAsync(string path, int limit = 3, CancellationToken ct = default)
				=> _c.GetAsync($"/v1/fs/folder-faces?path={Q(path)}&limit={limit}", MediaMindJsonContext.Default.FolderFaces, ct);

			public Task<DiskUsage> DiskUsageAsync(string path, CancellationToken ct = default)
				=> _c.GetAsync($"/v1/fs/disk-usage?path={Q(path)}", MediaMindJsonContext.Default.DiskUsage, ct);

			public sealed class QuickAccessApi(MediaMindApiClient c)
			{
				public Task<QuickAccessList> ListAsync(CancellationToken ct = default)
					=> c.GetAsync("/v1/fs/quick-access", MediaMindJsonContext.Default.QuickAccessList, ct);

				public Task<QuickAccessList> PinAsync(string path, CancellationToken ct = default)
					=> c.PostAsync("/v1/fs/quick-access", new PathBody(path), MediaMindJsonContext.Default.PathBody, MediaMindJsonContext.Default.QuickAccessList, ct);

				public Task<QuickAccessList> UnpinAsync(string path, CancellationToken ct = default)
					=> c.DeleteAsync($"/v1/fs/quick-access?path={Q(path)}", MediaMindJsonContext.Default.QuickAccessList, ct);

				public Task<QuickAccessList> ReorderAsync(IReadOnlyList<string> paths, CancellationToken ct = default)
					=> c.PutAsync("/v1/fs/quick-access/reorder", new PathsBody(paths), MediaMindJsonContext.Default.PathsBody, MediaMindJsonContext.Default.QuickAccessList, ct);
			}

			public sealed class RecentApi(MediaMindApiClient c)
			{
				public Task<RecentFilesList> ListAsync(CancellationToken ct = default)
					=> c.GetAsync("/v1/fs/recent", MediaMindJsonContext.Default.RecentFilesList, ct);

				public Task<RecentFilesList> RecordAsync(string path, CancellationToken ct = default)
					=> c.PostAsync("/v1/fs/recent", new PathBody(path), MediaMindJsonContext.Default.PathBody, MediaMindJsonContext.Default.RecentFilesList, ct);
			}

			public sealed class SettingsApi(MediaMindApiClient c)
			{
				public Task<MediaMindSettings> GetAsync(CancellationToken ct = default)
					=> c.GetAsync("/v1/fs/settings", MediaMindJsonContext.Default.MediaMindSettings, ct);

				public Task<MediaMindSettings> UpdateAsync(MediaMindSettingsPatch patch, CancellationToken ct = default)
					=> c.PatchAsync("/v1/fs/settings", patch, MediaMindJsonContext.Default.MediaMindSettingsPatch, MediaMindJsonContext.Default.MediaMindSettings, ct);
			}

			public sealed class DiscoveryApi(MediaMindApiClient c)
			{
				public Task<List<DiscoverySuggestion>> SuggestionsAsync(CancellationToken ct = default)
					=> c.GetAsync("/v1/fs/discovery/suggestions", MediaMindJsonContext.Default.ListDiscoverySuggestion, ct);

				public Task<Library> RegisterAsync(string folder, CancellationToken ct = default)
					=> c.PostAsync("/v1/fs/discovery/register", new FolderBody(folder), MediaMindJsonContext.Default.FolderBody, MediaMindJsonContext.Default.Library, ct);

				public Task<OkResult> DismissAsync(string folder, CancellationToken ct = default)
					=> c.PostAsync("/v1/fs/discovery/dismiss", new FolderBody(folder), MediaMindJsonContext.Default.FolderBody, MediaMindJsonContext.Default.OkResult, ct);
			}
		}

		// -------------------------------------------------------------------
		// api.fsOps
		// -------------------------------------------------------------------

		public sealed class FsOpsApi(MediaMindApiClient c)
		{
			public Task<PathResult> NewFolderAsync(string parent, string? name = null, CancellationToken ct = default)
				=> c.PostAsync("/v1/fs/new-folder", new NewFolderBody(parent, name), MediaMindJsonContext.Default.NewFolderBody, MediaMindJsonContext.Default.PathResult, ct);

			public Task<PathResult> RenameAsync(string path, string newName, CancellationToken ct = default)
				=> c.PostAsync("/v1/fs/rename", new RenameBody(path, newName), MediaMindJsonContext.Default.RenameBody, MediaMindJsonContext.Default.PathResult, ct);

			public Task<ExecutionReport> DeleteAsync(IReadOnlyList<string> paths, bool permanent = false, CancellationToken ct = default)
				=> c.PostAsync("/v1/fs/delete", new DeletePathsBody(paths, permanent), MediaMindJsonContext.Default.DeletePathsBody, MediaMindJsonContext.Default.ExecutionReport, ct);

			// Files the app sent to the Recycle Bin itself: out of every folder's index.
			public Task<ForgetMissingResult> DeletedAsync(IReadOnlyList<string> paths, CancellationToken ct = default)
				=> c.PostAsync("/v1/fs/deleted", new ForgetMissingBody(paths), MediaMindJsonContext.Default.ForgetMissingBody, MediaMindJsonContext.Default.ForgetMissingResult, ct);

			public Task<ExecutionReport> MoveAsync(IReadOnlyList<string> sources, string dest, CancellationToken ct = default)
				=> c.PostAsync("/v1/fs/move", new MoveCopyBody(sources, dest), MediaMindJsonContext.Default.MoveCopyBody, MediaMindJsonContext.Default.ExecutionReport, ct);

			public Task<ExecutionReport> CopyAsync(IReadOnlyList<string> sources, string dest, CancellationToken ct = default)
				=> c.PostAsync("/v1/fs/copy", new MoveCopyBody(sources, dest), MediaMindJsonContext.Default.MoveCopyBody, MediaMindJsonContext.Default.ExecutionReport, ct);

			public Task<FsUndoResult> UndoAsync(CancellationToken ct = default)
				=> c.PostAsync("/v1/fs/undo", MediaMindJsonContext.Default.FsUndoResult, ct);

			public Task<FsRedoResult> RedoAsync(CancellationToken ct = default)
				=> c.PostAsync("/v1/fs/redo", MediaMindJsonContext.Default.FsRedoResult, ct);

			public Task<PathResult> CreateShortcutAsync(string target, string destFolder, string? name = null, CancellationToken ct = default)
				=> c.PostAsync("/v1/fs/create-shortcut", new CreateShortcutBody(target, destFolder, name), MediaMindJsonContext.Default.CreateShortcutBody, MediaMindJsonContext.Default.PathResult, ct);
		}

		// -------------------------------------------------------------------
		// api.scans / api.jobs
		// -------------------------------------------------------------------

		public sealed class ScansApi(MediaMindApiClient c)
		{
			// withDuplicates (faces scans): find duplicate files first, in the same job.
			// watching: new files in folders left out of the watch are not read.
			public Task<JobSnapshot> StartAsync(string libraryId, string type = "dedupe", double nearThreshold = 5, string? providerId = null, CancellationToken ct = default, bool withDuplicates = false, bool watching = false)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/scans", new ScanStartBody(type, nearThreshold, providerId, withDuplicates, watching), MediaMindJsonContext.Default.ScanStartBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			// Looks for faces again in these files (paths inside the library).
			public Task<JobSnapshot> RescanFilesAsync(string libraryId, IReadOnlyList<string> paths, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/scans/files", new RescanFilesBody(paths), MediaMindJsonContext.Default.RescanFilesBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			public Task<JobSnapshot> GetAsync(string libraryId, string jobId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/scans/{Q(jobId)}", MediaMindJsonContext.Default.JobSnapshot, ct);

			// The scan of this type running for the library; a 404 MediaMindApiException when there is none.
			public Task<JobSnapshot> RunningAsync(string libraryId, string type, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/scans/running?type={Q(type)}", MediaMindJsonContext.Default.JobSnapshot, ct);

			public Task<StatusResult> CancelAsync(string libraryId, string jobId, CancellationToken ct = default)
				=> c.DeleteAsync($"/v1/libraries/{Q(libraryId)}/scans/{Q(jobId)}", MediaMindJsonContext.Default.StatusResult, ct);
		}

		public sealed class JobsApi(MediaMindApiClient c)
		{
			public Task<JobSnapshot> GetAsync(string jobId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/jobs/{Q(jobId)}", MediaMindJsonContext.Default.JobSnapshot, ct);

			public Task<StatusResult> CancelAsync(string jobId, CancellationToken ct = default)
				=> c.DeleteAsync($"/v1/jobs/{Q(jobId)}", MediaMindJsonContext.Default.StatusResult, ct);
		}

		// -------------------------------------------------------------------
		// api.duplicates
		// -------------------------------------------------------------------

		public sealed class DuplicatesApi(MediaMindApiClient c)
		{
			// `under` (a library-relative folder) only fills in CheckedHere; the sets are the whole library's.
			// `known`: the Version of the answer already shown.
			public Task<DuplicatesOut> ListAsync(string libraryId, CancellationToken ct = default, string? under = null, string? known = null)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/duplicates?under={Q(under ?? string.Empty)}" + (string.IsNullOrEmpty(known) ? string.Empty : $"&known={Q(known)}"), MediaMindJsonContext.Default.DuplicatesOut, ct);

			public Task<RecycleBinCheckResult> RecycleBinCheckAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/duplicates/recycle-bin-check", MediaMindJsonContext.Default.RecycleBinCheckResult, ct);

			public Task<UpdatedCountResult> ResolveAsync(string libraryId, IReadOnlyList<DuplicateResolution> resolutions, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/duplicates/resolutions", new DuplicatesResolveBody(resolutions), MediaMindJsonContext.Default.DuplicatesResolveBody, MediaMindJsonContext.Default.UpdatedCountResult, ct);

			public Task<ExecutionReport> ExecuteAsync(string libraryId, bool dryRun, int expectedTrashCount, bool permanent = false, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/duplicates/execute", new DuplicatesExecuteBody(dryRun, expectedTrashCount, permanent), MediaMindJsonContext.Default.DuplicatesExecuteBody, MediaMindJsonContext.Default.ExecutionReport, ct);

			/// <summary>
			/// Removes exactly the files named, as a background job — track it to completion via the WS
			/// job broadcast (<see cref="MediaMindEngineService.JobEvents"/>) instead of
			/// awaiting completion here, same pattern as client.ts's executeJob.
			/// </summary>
			public Task<JobSnapshot> ExecuteJobAsync(string libraryId, IReadOnlyList<long> fileIds, bool permanent = false, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/duplicates/execute-job", new DuplicatesExecuteJobBody(fileIds.Count, permanent, fileIds), MediaMindJsonContext.Default.DuplicatesExecuteJobBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			// Sets with a copy in another folder: the files not kept go, in one job, each compared with a
			// kept one first. The job's result lists the sets left alone ("skipped": id, reason).
			public Task<InboxActionResult> RemoveFromSetsAsync(string libraryId, IReadOnlyList<DuplicateSetAnswer> sets, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/duplicates/sets/remove", new DuplicateSetAnswersBody(sets), MediaMindJsonContext.Default.DuplicateSetAnswersBody, MediaMindJsonContext.Default.InboxActionResult, ct);

			// "Not duplicates" for such a set.
			public Task<InboxActionResult> KeepSetAsync(string libraryId, IReadOnlyList<string> paths, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/duplicates/sets/keep", new DuplicateSetKeepBody(paths), MediaMindJsonContext.Default.DuplicateSetKeepBody, MediaMindJsonContext.Default.InboxActionResult, ct);

			// "Not duplicates" for one group; it stays hidden after rescans unless its files change.
			public Task<OkResult> DismissGroupAsync(string libraryId, long groupId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/duplicates/groups/{groupId}/dismiss", MediaMindJsonContext.Default.OkResult, ct);

			public Task<DuplicatesConfirmResult> ConfirmAsync(string libraryId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/duplicates/confirm", MediaMindJsonContext.Default.DuplicatesConfirmResult, ct);

			public Task<DuplicatesResetDismissalsResult> ResetDismissalsAsync(string libraryId, CancellationToken ct = default)
				=> c.DeleteAsync($"/v1/libraries/{Q(libraryId)}/duplicates/dismissals", MediaMindJsonContext.Default.DuplicatesResetDismissalsResult, ct);

			public Task<byte[]> ThumbnailAsync(string libraryId, long memberId, int size = 256, CancellationToken ct = default)
				=> c.GetBytesAsync($"/v1/libraries/{Q(libraryId)}/duplicates/files/{memberId}/thumbnail?size={size}", ct);
		}

		// -------------------------------------------------------------------
		// api.providers
		// -------------------------------------------------------------------

		public sealed class StudioApi(MediaMindApiClient c)
		{
			// A JPEG at most MaxSide pixels on its longest side, made exactly as Save would make it.
			public Task<byte[]> CollagePreviewAsync(CollageBody body, CancellationToken ct = default)
				=> c.PostForBytesAsync("/v1/studio/collage/preview", body, MediaMindJsonContext.Default.CollageBody, ct);

			// Saved at full size next to the first picture, as the next free collage_NNN.jpg.
			public Task<PathResult> CollageSaveAsync(CollageBody body, CancellationToken ct = default)
				=> c.PostAsync("/v1/studio/collage/save", body, MediaMindJsonContext.Default.CollageBody, MediaMindJsonContext.Default.PathResult, ct);

			// Videos: a job ("studio-collage") whose result has the saved collage_NNN.mp4.
			public Task<JobSnapshot> CollageVideoAsync(CollageBody body, CancellationToken ct = default)
				=> c.PostAsync("/v1/studio/collage/video", body, MediaMindJsonContext.Default.CollageBody, MediaMindJsonContext.Default.JobSnapshot, ct);
		}

		public sealed class ProvidersApi(MediaMindApiClient c)
		{
			public Task<List<Provider>> ListAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/providers", MediaMindJsonContext.Default.ListProvider, ct);

			public Task<JobSnapshot> DownloadAsync(string id, CancellationToken ct = default)
				=> c.PostAsync($"/v1/providers/{Q(id)}/download", new LicenseAcceptedBody(true), MediaMindJsonContext.Default.LicenseAcceptedBody, MediaMindJsonContext.Default.JobSnapshot, ct);
		}

		// -------------------------------------------------------------------
		// api.organize
		// -------------------------------------------------------------------

		public sealed class OrganizeApi(MediaMindApiClient c)
		{
			/// <summary>
			/// mode 'move' organizes in place (changes originals); 'copy' exports
			/// (leaves originals). groupScope 'all' copies a group photo into every
			/// named person's folder (export fan-out); 'prominent' routes to the
			/// dominant person only.
			/// </summary>
			public Task<OrganizePreview> PreviewAsync(string libraryId, string groupScope = "prominent", long? personId = null, CancellationToken ct = default)
				=> c.PostAsync(
					$"/v1/libraries/{Q(libraryId)}/organize/preview?group_scope={groupScope}" + (personId is not null ? $"&person_id={personId}" : string.Empty),
					MediaMindJsonContext.Default.OrganizePreview,
					ct);

			public Task<ExecutionReport> ExecuteAsync(
				string libraryId,
				bool dryRun,
				int? expectedPlanned = null,
				string? expectedPlanHash = null,
				IReadOnlyList<string>? excludedSources = null,
				string mode = "move",
				string groupScope = "prominent",
				long? personId = null,
				CancellationToken ct = default)
				=> c.PostAsync(
					$"/v1/libraries/{Q(libraryId)}/organize/execute",
					new OrganizeExecuteBody(dryRun, expectedPlanned, expectedPlanHash, excludedSources ?? [], mode, groupScope, personId),
					MediaMindJsonContext.Default.OrganizeExecuteBody,
					MediaMindJsonContext.Default.ExecutionReport,
					ct);

			/// <summary>
			/// Real execution as a background job — track it to completion via the WS
			/// job broadcast, same pattern as <see cref="DuplicatesApi.ExecuteJobAsync"/>.
			/// </summary>
			public Task<JobSnapshot> ExecuteJobAsync(
				string libraryId,
				int? expectedPlanned = null,
				string? expectedPlanHash = null,
				IReadOnlyList<string>? excludedSources = null,
				string mode = "move",
				string groupScope = "prominent",
				long? personId = null,
				CancellationToken ct = default)
				=> c.PostAsync(
					$"/v1/libraries/{Q(libraryId)}/organize/execute-job",
					new OrganizeExecuteBody(false, expectedPlanned, expectedPlanHash, excludedSources ?? [], mode, groupScope, personId),
					MediaMindJsonContext.Default.OrganizeExecuteBody,
					MediaMindJsonContext.Default.JobSnapshot,
					ct);

			public Task<OrganizeUndoResult> UndoAsync(string libraryId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/organize/undo", MediaMindJsonContext.Default.OrganizeUndoResult, ct);

			public Task<List<OrganizeAction>> AuditAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/organize/audit", MediaMindJsonContext.Default.ListOrganizeAction, ct);

			public Task<List<DuplicateLocationGroup>> DuplicateLocationsAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/organize/duplicate-locations", MediaMindJsonContext.Default.ListDuplicateLocationGroup, ct);

			public Task<ExecutionReport> PruneDuplicateLocationsAsync(string libraryId, IReadOnlyList<string> paths, bool dryRun, bool permanent = false, CancellationToken ct = default)
				=> c.PostAsync(
					$"/v1/libraries/{Q(libraryId)}/organize/duplicate-locations/prune",
					new PruneDuplicateLocationsBody(paths, dryRun, permanent),
					MediaMindJsonContext.Default.PruneDuplicateLocationsBody,
					MediaMindJsonContext.Default.ExecutionReport,
					ct);
		}

		// -------------------------------------------------------------------
		// api.pending / api.multiPerson
		// -------------------------------------------------------------------

		public sealed class PendingApi(MediaMindApiClient c)
		{
			public Task<List<PendingMatch>> ListAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/pending", MediaMindJsonContext.Default.ListPendingMatch, ct);

			// Only files the folder watcher picked up recently (Suggestions), not a scan's questions.
			public Task<List<PendingMatch>> ListArrivedAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/pending?arrived=true", MediaMindJsonContext.Default.ListPendingMatch, ct);

			public Task<UpdatedCountResult> DecideAsync(string libraryId, IReadOnlyList<PendingDecisionItem> decisions, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/pending/decisions", new PendingDecideBody(decisions), MediaMindJsonContext.Default.PendingDecideBody, MediaMindJsonContext.Default.UpdatedCountResult, ct);
		}

		public sealed class MultiPersonApi(MediaMindApiClient c)
		{
			public Task<List<MultiPersonFile>> ListAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/multi-person", MediaMindJsonContext.Default.ListMultiPersonFile, ct);

			public Task<UpdatedCountResult> SetChoicesAsync(string libraryId, IReadOnlyList<RouteChoice> choices, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/route-choices", new RouteChoicesBody(choices), MediaMindJsonContext.Default.RouteChoicesBody, MediaMindJsonContext.Default.UpdatedCountResult, ct);
		}

		// -------------------------------------------------------------------
		// api.persons
		// -------------------------------------------------------------------

		public sealed class PersonsApi(MediaMindApiClient c)
		{
			public Task<PersonsOut> ListAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/persons", MediaMindJsonContext.Default.PersonsOut, ct);

			public Task<PeopleTreeOut> TreeAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/people-tree", MediaMindJsonContext.Default.PeopleTreeOut, ct);

			// Every folder's tree in one request; folders with no face scan are left out.
			public Task<List<FolderPeopleTreeOut>> TreesAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/people-trees", MediaMindJsonContext.Default.ListFolderPeopleTreeOut, ct);

			public Task<RecurringUnnamed> RecurringUnnamedAsync(string libraryId, int? minAppearances = null, CancellationToken ct = default)
				=> c.GetAsync(
					$"/v1/libraries/{Q(libraryId)}/recurring-unnamed" + (minAppearances is not null ? $"?min_appearances={minAppearances}" : string.Empty),
					MediaMindJsonContext.Default.RecurringUnnamed,
					ct);

			public Task<OkResult> RenameAsync(string libraryId, long personId, string? name, CancellationToken ct = default)
				=> c.PatchAsync($"/v1/libraries/{Q(libraryId)}/persons/{personId}", new NameBody(name), MediaMindJsonContext.Default.NameBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> MergeAsync(string libraryId, long sourceId, long targetId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/persons/merge", new PersonMergeBody(sourceId, targetId), MediaMindJsonContext.Default.PersonMergeBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<List<MergeSuggestion>> MergeSuggestionsAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/persons/merge-suggestions", MediaMindJsonContext.Default.ListMergeSuggestion, ct);

			public Task<OkResult> DismissMergeSuggestionAsync(string libraryId, long personAId, long personBId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/persons/merge-suggestions/dismiss", new PersonMergeDismissBody(personAId, personBId), MediaMindJsonContext.Default.PersonMergeDismissBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<List<PersonMediaItem>> MediaAsync(string libraryId, long personId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/persons/{personId}/media", MediaMindJsonContext.Default.ListPersonMediaItem, ct);

			public async Task<byte[]> FaceThumbnailAsync(string libraryId, long faceId, int size = 192, CancellationToken ct = default)
			{
				var kept = await KeptFaceThumbnailAsync(libraryId, faceId, size, ct);
				if (kept.Length > 0)
					return kept;

				// Cutting one opens the original, which may have to be downloaded first: those wait in a line of their own.
				await FaceCuts.EnterAsync();
				try
				{
					return await c.GetBytesAsync($"/v1/libraries/{Q(libraryId)}/faces/{faceId}/thumbnail?size={size}", ct);
				}
				finally
				{
					FaceCuts.Leave();
				}
			}

			// Only one that is kept already: answered at once, empty when there is none.
			public Task<byte[]> KeptFaceThumbnailAsync(string libraryId, long faceId, int size = 192, CancellationToken ct = default)
				=> c.GetBytesAsync($"/v1/libraries/{Q(libraryId)}/faces/{faceId}/thumbnail?size={size}&cached=true", ct);

			private static readonly Utils.MediaMind.NewestFirstGate FaceCuts = new(3);

			// One request for a whole selection, saved together: all of them are ignored or none is.
			public Task<RejectFaceResult> RejectFacesAsync(string libraryId, IReadOnlyList<long> faceIds, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/faces/reject", new FaceIdsBody(faceIds), MediaMindJsonContext.Default.FaceIdsBody, MediaMindJsonContext.Default.RejectFaceResult, ct);

			public Task<OkResult> ReassignFaceAsync(string libraryId, long faceId, long personId, CancellationToken ct = default)
				=> c.PatchAsync($"/v1/libraries/{Q(libraryId)}/faces/{faceId}/person", new PersonIdBody(personId), MediaMindJsonContext.Default.PersonIdBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<MaterializePreview> MaterializePreviewAsync(string libraryId, long personId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/persons/{personId}/materialize/preview", MediaMindJsonContext.Default.MaterializePreview, ct);

			public Task<ExecutionReport> MaterializeAsync(string libraryId, long personId, MaterializeBody body, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/persons/{personId}/materialize", body, MediaMindJsonContext.Default.MaterializeBody, MediaMindJsonContext.Default.ExecutionReport, ct);

			public Task<PrimaryFolderResult> SetPrimaryFolderAsync(string libraryId, long personId, string? path, CancellationToken ct = default)
				=> c.PutAsync($"/v1/libraries/{Q(libraryId)}/persons/{personId}/primary-folder", new NullablePathBody(path), MediaMindJsonContext.Default.NullablePathBody, MediaMindJsonContext.Default.PrimaryFolderResult, ct);
		}

		// -------------------------------------------------------------------
		// api.duplicateFlags
		// -------------------------------------------------------------------

		// -------------------------------------------------------------------
		// api.inbox — what the watched folders picked up (docs/WATCHDOG_PLAN.md §8)
		// -------------------------------------------------------------------

		public sealed class InboxApi(MediaMindApiClient c)
		{
			public Task<Inbox> GetAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/inbox", MediaMindJsonContext.Default.Inbox, ct);

			// The Suggestions page: what still waits in each folder, counted again on every read.
			public Task<NoticesData> NoticesAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/notices", MediaMindJsonContext.Default.NoticesData, ct);

			// Everything the Suggestions page showed before the notices (every folder in parallel on the engine).
			public Task<SuggestionsData> SuggestionsAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/suggestions", MediaMindJsonContext.Default.SuggestionsData, ct);

			// Keeps the arrived file and sends the copy already there to the Recycle Bin. The caller asks first.
			public Task<InboxActionResult> RemoveOtherCopyAsync(long id, bool permanent, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/copies/{id}/remove-other?permanent={(permanent ? "true" : "false")}", MediaMindJsonContext.Default.InboxActionResult, ct);

			// Both the arrived copy and the one already there. The caller asks first, naming both.
			public Task<InboxActionResult> RemoveBothCopiesAsync(long id, bool permanent, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/copies/{id}/remove-both?permanent={(permanent ? "true" : "false")}", MediaMindJsonContext.Default.InboxActionResult, ct);

			// Many copies in one job, each checked like a single one. side: "new", "there" or "both". The caller asks first.
			public Task<InboxActionResult> RemoveCopiesAsync(IReadOnlyList<long> ids, bool permanent, string side = "new", string libraryId = "", CancellationToken ct = default)
				=> c.PostAsync("/v1/inbox/copies/remove", new InboxCopyIdsBody(ids, permanent, side, libraryId), MediaMindJsonContext.Default.InboxCopyIdsBody, MediaMindJsonContext.Default.InboxActionResult, ct);

			// "Not this one": one face leaves a "who is this?" group.
			public Task<InboxActionResult> DropUnknownFaceAsync(long groupId, InboxFaceRef face, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/unknown-groups/{groupId}/drop", face, MediaMindJsonContext.Default.InboxFaceRef, MediaMindJsonContext.Default.InboxActionResult, ct);

			// One filed picture back where it arrived.
			public Task<InboxActionResult> UndoFiledOneAsync(long id, string path, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/filed/{id}/undo-one", new InboxPathBody(path), MediaMindJsonContext.Default.InboxPathBody, MediaMindJsonContext.Default.InboxActionResult, ct);

			public Task<InboxActionResult> UndoFiledAsync(long id, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/filed/{id}/undo", MediaMindJsonContext.Default.InboxActionResult, ct);

			public Task<InboxActionResult> DismissFiledAsync(long id, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/filed/{id}/dismiss", MediaMindJsonContext.Default.InboxActionResult, ct);

			public Task<byte[]> CopyThumbnailAsync(long id, string side, int size, CancellationToken ct = default)
				=> c.GetBytesAsync($"/v1/inbox/copies/{id}/thumbnail?side={Q(side)}&size={size}", ct);

			public Task<InboxActionResult> KeepCopyAsync(long id, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/copies/{id}/keep", MediaMindJsonContext.Default.InboxActionResult, ct);

			// Sends the arrived copy to the Recycle Bin. The caller asks the user first.
			// permanent: the drive has no Recycle Bin and the user agreed to delete it for good
			public Task<InboxActionResult> RemoveCopyAsync(long id, bool permanent, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/copies/{id}/remove?permanent={(permanent ? "true" : "false")}", MediaMindJsonContext.Default.InboxActionResult, ct);

			public Task<InboxActionResult> NameUnknownGroupAsync(long id, string name, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/unknown-groups/{id}/name", new InboxNameBody(name), MediaMindJsonContext.Default.InboxNameBody, MediaMindJsonContext.Default.InboxActionResult, ct);

			// "Same person": the other groups' faces join this one.
			public Task<InboxActionResult> MergeUnknownGroupsAsync(long id, IReadOnlyList<long> others, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/unknown-groups/{id}/merge", new InboxMergeGroupsBody(others), MediaMindJsonContext.Default.InboxMergeGroupsBody, MediaMindJsonContext.Default.InboxActionResult, ct);

			// "Not the same person": the two are not suggested together again.
			public Task<InboxActionResult> KeepUnknownGroupsApartAsync(long id, long other, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/unknown-groups/{id}/apart", new InboxApartBody(other), MediaMindJsonContext.Default.InboxApartBody, MediaMindJsonContext.Default.InboxActionResult, ct);

			public Task<InboxActionResult> DismissUnknownGroupAsync(long id, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/unknown-groups/{id}/dismiss", MediaMindJsonContext.Default.InboxActionResult, ct);

			// A file in the wrong person's folder: moved to the folder of the person it shows (a job),
			// or kept where it is and not asked about again.
			public Task<InboxActionResult> MoveMisplacedAsync(long id, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/misplaced/{id}/move", MediaMindJsonContext.Default.InboxActionResult, ct);

			public Task<InboxActionResult> KeepMisplacedAsync(long id, CancellationToken ct = default)
				=> c.PostAsync($"/v1/inbox/misplaced/{id}/keep", MediaMindJsonContext.Default.InboxActionResult, ct);

			// Each person's pictures ready to move into their folder, from every folder (Suggestions).
			public Task<ReadyEverywhere> ReadyEverywhereAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/people/ready-everywhere", MediaMindJsonContext.Default.ReadyEverywhere, ct);

			// "Move from all folders": one person's ready pictures, folder by folder, as one job.
			public Task<JobSnapshot> MoveEverywhereAsync(string person, IReadOnlyList<string>? libraryIds, CancellationToken ct = default)
				=> c.PostAsync("/v1/people/move-everywhere", new MoveEverywhereBody(person, libraryIds), MediaMindJsonContext.Default.MoveEverywhereBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			// "Not now" on a home-folder card: that name is not asked about again.
			public Task<InboxActionResult> DismissNeedsHomeAsync(string name, CancellationToken ct = default)
				=> c.PostAsync("/v1/inbox/needs-home/dismiss", new InboxNameBody(name), MediaMindJsonContext.Default.InboxNameBody, MediaMindJsonContext.Default.InboxActionResult, ct);
		}

		// -------------------------------------------------------------------
		// api.unprocessed: files a scan could not process, and hand labels
		// -------------------------------------------------------------------

		public sealed class UnprocessedApi(MediaMindApiClient c)
		{
			public Task<List<UnprocessedFile>> ListAsync(string libraryId, string? under = null, CancellationToken ct = default)
				=> c.GetAsync(
					$"/v1/libraries/{Q(libraryId)}/unprocessed" + (string.IsNullOrEmpty(under) ? string.Empty : $"?under={Q(under)}"),
					MediaMindJsonContext.Default.ListUnprocessedFile,
					ct);

			public Task<OkResult> TagAsync(string libraryId, IReadOnlyList<string> paths, long personId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/unprocessed/tag", new UnprocessedTagBody(paths[0], personId, paths.Skip(1).ToList()), MediaMindJsonContext.Default.UnprocessedTagBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> UntagAsync(string libraryId, string path, long personId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/unprocessed/untag", new UnprocessedTagBody(path, personId, []), MediaMindJsonContext.Default.UnprocessedTagBody, MediaMindJsonContext.Default.OkResult, ct);
		}

		public sealed class TeachApi(MediaMindApiClient c)
		{
			public Task<TeachFacesResult> FacesAsync(string libraryId, string? under, bool unnamedOnly, bool includeBackground, int limit = 600, CancellationToken ct = default)
				=> c.GetAsync(
					$"/v1/libraries/{Q(libraryId)}/teach/faces?limit={limit}&unnamed={(unnamedOnly ? "true" : "false")}&include_background={(includeBackground ? "true" : "false")}"
						+ (string.IsNullOrEmpty(under) ? string.Empty : $"&under={Q(under)}"),
					MediaMindJsonContext.Default.TeachFacesResult,
					ct);

			public Task<List<TeachPerson>> PeopleAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/people", MediaMindJsonContext.Default.ListTeachPerson, ct);

			public Task<List<TeachForeignExample>> ExamplesElsewhereAsync(string libraryId, string name, int limit, bool here = false, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/examples-elsewhere?name={Q(name)}&limit={limit}&here={(here ? "true" : "false")}", MediaMindJsonContext.Default.ListTeachForeignExample, ct);

			// Everyone named in any folder, sorted by name, with the folder they belong to.
			public Task<List<TeachName>> NamesAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/names", MediaMindJsonContext.Default.ListTeachName, ct);

			// The named people a face looks most like, leaving out who its question asks about, anyone
			// already said No to for it, and anyone already named in the same picture.
			public Task<List<TeachName>> ClosestAsync(string libraryId, long faceId, int limit, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/closest?face_id={faceId}&limit={limit}", MediaMindJsonContext.Default.ListTeachName, ct);

			// Every distinct person of the file a face is in.
			public Task<FileFaceList> InFileAsync(string libraryId, long faceId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/faces/{faceId}/in-file", MediaMindJsonContext.Default.FileFaceList, ct);

			public Task<FileFaceList> InFileByPathAsync(string path, CancellationToken ct = default)
				=> c.GetAsync($"/v1/faces/in-file?path={Q(path)}", MediaMindJsonContext.Default.FileFaceList, ct);

			public Task<TeachExamplesResult> AddExamplesAsync(string libraryId, IReadOnlyList<long> faceIds, long? personId, string? name, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/examples", new TeachExamplesBody(faceIds, personId, name), MediaMindJsonContext.Default.TeachExamplesBody, MediaMindJsonContext.Default.TeachExamplesResult, ct);

			public Task<TeachStats> StatsAsync(string libraryId, string? under, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/stats" + (string.IsNullOrEmpty(under) ? string.Empty : $"?under={Q(under)}"), MediaMindJsonContext.Default.TeachStats, ct);

			public Task<PrimaryLocationResult> SetPrimaryLocationAsync(string libraryId, long personId, string? path, bool create = false, CancellationToken ct = default)
				=> c.PutAsync($"/v1/libraries/{Q(libraryId)}/teach/people/{personId}/primary-location", new PrimaryLocationBody(path, create), MediaMindJsonContext.Default.PrimaryLocationBody, MediaMindJsonContext.Default.PrimaryLocationResult, ct);

			public Task<PersonMovePlan> MovePlanAsync(string libraryId, long personId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/people/{personId}/move-plan", MediaMindJsonContext.Default.PersonMovePlan, ct);

			// The same plan as a job (progress per folder read); the plan is the job's result.
			public Task<JobSnapshot> StartMovePlanAsync(string libraryId, long personId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/people/{personId}/move-plan", MediaMindJsonContext.Default.JobSnapshot, ct);

			// Starts the move as a job (progress and the result arrive through the engine's job updates).
			public Task<JobSnapshot> MoveAsync(string libraryId, long personId, string planHash, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/people/{personId}/move", new PersonMoveBody(planHash), MediaMindJsonContext.Default.PersonMoveBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			public Task<List<NoFaceFile>> NoFacesAsync(string libraryId, string? under = null, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/no-faces" + (string.IsNullOrEmpty(under) ? string.Empty : $"?under={Q(under)}"), MediaMindJsonContext.Default.ListNoFaceFile, ct);

			public Task<OkResult> AnswerNoFacesAsync(string libraryId, NoFaceAnswerBody body, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/no-faces/answer", body, MediaMindJsonContext.Default.NoFaceAnswerBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> NoFacesMovedAsync(string libraryId, NoFaceMovedBody body, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/no-faces/moved", body, MediaMindJsonContext.Default.NoFaceMovedBody, MediaMindJsonContext.Default.OkResult, ct);

			// "Ignore this file": every face in these files stops counting (people, sorting, Suggestions,
			// questions), also after rescans. Nothing on disk changes.
			public Task<IgnoredFilesResult> IgnoreFilesAsync(string libraryId, List<string> paths, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/ignored", new IgnoredFilesBody(paths), MediaMindJsonContext.Default.IgnoredFilesBody, MediaMindJsonContext.Default.IgnoredFilesResult, ct);

			public Task<List<IgnoredFile>> IgnoredAsync(string libraryId, string? under = null, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/ignored" + (string.IsNullOrEmpty(under) ? string.Empty : $"?under={Q(under)}"), MediaMindJsonContext.Default.ListIgnoredFile, ct);

			// Stop ignoring: the files' faces come back with the names they had.
			public Task<IgnoredFilesResult> RestoreIgnoredAsync(string libraryId, List<string> paths, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/ignored/restore", new IgnoredFilesBody(paths), MediaMindJsonContext.Default.IgnoredFilesBody, MediaMindJsonContext.Default.IgnoredFilesResult, ct);

			public Task<List<GroupFolderOption>> NoFaceFoldersAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/no-faces/folders", MediaMindJsonContext.Default.ListGroupFolderOption, ct);

			public Task<List<GroupQuestion>> GroupsAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/groups", MediaMindJsonContext.Default.ListGroupQuestion, ct);

			// Folders already where this group picture could go; read from the disk, seconds on a NAS.
			public Task<GroupFolderList> GroupFoldersAsync(string libraryId, long fileId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/teach/groups/{fileId}/folders", MediaMindJsonContext.Default.GroupFolderList, ct);

			// Forgets the answers to these group pictures (and a rule saved for exactly their
			// people): they are asked about again in Group pictures. Nothing moves.
			public Task<GroupAskAgainResult> AskGroupsAgainAsync(string libraryId, IReadOnlyList<string> paths, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/groups/ask-again", new GroupAskAgainBody(paths), MediaMindJsonContext.Default.GroupAskAgainBody, MediaMindJsonContext.Default.GroupAskAgainResult, ct);

			public Task<GroupPlaceResult> PlaceGroupAsync(string libraryId, GroupPlaceBody body, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/groups/place", body, MediaMindJsonContext.Default.GroupPlaceBody, MediaMindJsonContext.Default.GroupPlaceResult, ct);

			public Task<byte[]> FileThumbnailAsync(string libraryId, string path, int size = 256, CancellationToken ct = default)
				=> c.GetBytesAsync($"/v1/libraries/{Q(libraryId)}/files/thumbnail?path={Q(path)}&size={size}", ct);

			public Task<AutoFileLibraries> AutoFileLibrariesAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/auto-file", MediaMindJsonContext.Default.AutoFileLibraries, ct);

			public Task<AutoFileBody> AutoFileAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/auto-file", MediaMindJsonContext.Default.AutoFileBody, ct);

			public Task<AutoFileBody> SetAutoFileAsync(string libraryId, bool enabled, CancellationToken ct = default)
				=> c.PutAsync($"/v1/libraries/{Q(libraryId)}/auto-file", new AutoFileBody(enabled), MediaMindJsonContext.Default.AutoFileBody, MediaMindJsonContext.Default.AutoFileBody, ct);

			// Inbox or people folder (api/routes/folder_inbox.py).
			public Task<FolderRoleInfo> RoleAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/role", MediaMindJsonContext.Default.FolderRoleInfo, ct);

			public Task<FolderRoleInfo> SetRoleAsync(string libraryId, string? role, CancellationToken ct = default)
				=> c.PutAsync($"/v1/libraries/{Q(libraryId)}/role", new FolderRoleBody(role), MediaMindJsonContext.Default.FolderRoleBody, MediaMindJsonContext.Default.FolderRoleInfo, ct);

			public Task<InboxReady> InboxReadyAsync(string libraryId, string? under, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/inbox/ready" + (string.IsNullOrEmpty(under) ? string.Empty : $"?under={Q(under)}"), MediaMindJsonContext.Default.InboxReady, ct);

			// A job: moves what is ready and reports the files whose identical copy is already there.
			public Task<JobSnapshot> InboxMoveAsync(string libraryId, string? person, string? under, bool guests = false, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/inbox/move", new InboxMoveBody(person, under, guests), MediaMindJsonContext.Default.InboxMoveBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			// The people picked on Suggestions: their ready files, as one move.
			public Task<JobSnapshot> InboxMovePeopleAsync(string libraryId, IReadOnlyList<string> people, bool groups, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/inbox/move", new InboxMoveBody(null, null, false, people, groups), MediaMindJsonContext.Default.InboxMoveBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			// Marks a guest's files as checked, so they may move out to that person's own folder.
			public Task<InboxConfirmResult> ConfirmMovesAsync(string libraryId, string person, IReadOnlyList<string> paths, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/inbox/confirm", new InboxConfirmBody(person, paths), MediaMindJsonContext.Default.InboxConfirmBody, MediaMindJsonContext.Default.InboxConfirmResult, ct);

			// "member": belongs to this folder; "guest": only in a few of its pictures.
			public Task<TeachMembershipResult> SetMembershipAsync(string libraryId, long personId, string membership, CancellationToken ct = default)
				=> c.PutAsync($"/v1/libraries/{Q(libraryId)}/teach/people/{personId}/membership", new TeachMembershipBody(membership), MediaMindJsonContext.Default.TeachMembershipBody, MediaMindJsonContext.Default.TeachMembershipResult, ct);

			public Task<TeachRemoveResult> RemoveExamplesAsync(string libraryId, IReadOnlyList<long> faceIds, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/examples/remove", new TeachRemoveBody(faceIds), MediaMindJsonContext.Default.TeachRemoveBody, MediaMindJsonContext.Default.TeachRemoveResult, ct);

			// "That is not them": the faces lose their name and no sort gives it back.
			public Task<TeachRemoveResult> NotThemAsync(string libraryId, IReadOnlyList<long> faceIds, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/examples/remove", new TeachRemoveBody(faceIds, true), MediaMindJsonContext.Default.TeachRemoveBody, MediaMindJsonContext.Default.TeachRemoveResult, ct);

			// No to "Is this X?": the faces keep whoever they have, and X is not asked about again.
			public Task<TeachRemoveResult> NotThisPersonAsync(string libraryId, IReadOnlyList<long> faceIds, long personId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/examples/remove", new TeachRemoveBody(faceIds, true, personId), MediaMindJsonContext.Default.TeachRemoveBody, MediaMindJsonContext.Default.TeachRemoveResult, ct);

			public Task<byte[]> FrameAsync(string libraryId, long faceId, int size = 1600, CancellationToken ct = default)
				=> c.GetBytesAsync($"/v1/libraries/{Q(libraryId)}/teach/faces/{faceId}/frame?size={size}", FrameAttempts, ct);

			private static readonly TimeSpan[] FrameAttempts = [TimeSpan.FromSeconds(15), TimeSpan.FromSeconds(30)];

			public Task<TeachApplyResult> ApplyAsync(string libraryId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/apply", MediaMindJsonContext.Default.TeachApplyResult, ct);

			// The same sort as a job (progress per folder read); the TeachApplyResult is its result.
			public Task<JobSnapshot> StartApplyAsync(string libraryId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/teach/apply-job", MediaMindJsonContext.Default.JobSnapshot, ct);

			// Drops index rows of files that are gone from disk; never touches a file. `paths` (absolute):
			// the files an action just deleted or moved; without them every folder is listed.
			public Task<ForgetMissingResult> ForgetMissingAsync(string libraryId, IReadOnlyList<string>? paths = null, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/files/forget-missing", new ForgetMissingBody(paths), MediaMindJsonContext.Default.ForgetMissingBody, MediaMindJsonContext.Default.ForgetMissingResult, ct);
		}

		public sealed class DuplicateFlagsApi(MediaMindApiClient c)
		{
			public Task<List<DuplicateFlag>> ListAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/duplicate-flags", MediaMindJsonContext.Default.ListDuplicateFlag, ct);

			public Task<StatusResult> DismissAsync(string libraryId, long flagId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/duplicate-flags/{flagId}/dismiss", MediaMindJsonContext.Default.StatusResult, ct);

			// side "new": the flagged file; "there": the one it matched; "both": the two of them.
			// The engine re-reads both files first and answers 409 with the reason if either changed.
			public Task<StatusResult> RemoveAsync(string libraryId, long flagId, string side, bool permanent, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/duplicate-flags/{flagId}/remove?side={Q(side)}&permanent={(permanent ? "true" : "false")}", MediaMindJsonContext.Default.StatusResult, ct);
		}

		// -------------------------------------------------------------------
		// api.bindings
		// -------------------------------------------------------------------

		public sealed class BindingsApi(MediaMindApiClient c)
		{
			public Task<RefreshSuggestionsResult> RefreshAsync(string libraryId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/bindings/refresh", MediaMindJsonContext.Default.RefreshSuggestionsResult, ct);

			public Task<BindingsSuggestionsResult> SuggestionsAsync(string libraryId, string status = "pending", CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/bindings/suggestions?status={status}", MediaMindJsonContext.Default.BindingsSuggestionsResult, ct);

			public Task<FolderBinding> AcceptAsync(string libraryId, long suggestionId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/bindings/suggestions/{suggestionId}/accept", MediaMindJsonContext.Default.FolderBinding, ct);

			public Task<OkResult> DismissAsync(string libraryId, long suggestionId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/bindings/suggestions/{suggestionId}/dismiss", MediaMindJsonContext.Default.OkResult, ct);

			public Task<BindingsListResult> ListAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/bindings", MediaMindJsonContext.Default.BindingsListResult, ct);

			public Task<OkResult> ReleaseAsync(string libraryId, long bindingId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/bindings/{bindingId}/release", MediaMindJsonContext.Default.OkResult, ct);

			public Task<FolderBinding> SetOutliersAsync(string libraryId, long bindingId, IReadOnlyList<long> fileIds, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/bindings/{bindingId}/outliers", new FileIdsBody(fileIds), MediaMindJsonContext.Default.FileIdsBody, MediaMindJsonContext.Default.FolderBinding, ct);

			public Task<SuggestionMergePreview> MergePreviewAsync(string libraryId, long suggestionId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/bindings/suggestions/{suggestionId}/merge/preview", MediaMindJsonContext.Default.SuggestionMergePreview, ct);

			public Task<ExecutionReport> MergeAsync(string libraryId, long suggestionId, SuggestionMergeBody? body = null, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/bindings/suggestions/{suggestionId}/merge", body ?? new SuggestionMergeBody(), MediaMindJsonContext.Default.SuggestionMergeBody, MediaMindJsonContext.Default.ExecutionReport, ct);
		}

		// -------------------------------------------------------------------
		// api.facesPrep
		// -------------------------------------------------------------------

		public sealed class FacesPrepApi(MediaMindApiClient c)
		{
			public Task<FacesPrep> GetAsync(string libraryId, CancellationToken ct = default)
				=> c.GetAsync($"/v1/libraries/{Q(libraryId)}/faces/prep", MediaMindJsonContext.Default.FacesPrep, ct);

			public Task<ExecutionReport> CreateUnsortedAsync(string libraryId, bool dryRun, CancellationToken ct = default)
				=> c.PostAsync($"/v1/libraries/{Q(libraryId)}/faces/prep/create-unsorted", new DryRunBody(dryRun), MediaMindJsonContext.Default.DryRunBody, MediaMindJsonContext.Default.ExecutionReport, ct);
		}

		// -------------------------------------------------------------------
		// api.globalPeople
		// -------------------------------------------------------------------

		// -------------------------------------------------------------------
		// api.peopleView — cross-library People overview, pins, collections
		// -------------------------------------------------------------------

		public sealed class PeopleViewApi(MediaMindApiClient c)
		{
			// `kept`: at once, even if it is from before the last change (KeptReplies then moves on).
			public Task<PeopleOverview> OverviewAsync(bool kept = false, CancellationToken ct = default)
				=> c.GetAsync("/v1/people-view/overview" + (kept ? "?kept=true" : string.Empty), MediaMindJsonContext.Default.PeopleOverview, ct);

			public Task<PeopleInsightsResult> InsightsAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/people-view/insights", MediaMindJsonContext.Default.PeopleInsightsResult, ct);

			// One person's page: their files by folder, why each lies there, and what they are known by.
			public Task<PersonPageResult> PersonAsync(string person, bool kept = false, CancellationToken ct = default)
				=> c.GetAsync($"/v1/people-view/person?person={Q(person)}" + (kept ? "&kept=true" : string.Empty), MediaMindJsonContext.Default.PersonPageResult, ct);

			public Task<PersonPlacesResult> PersonPlacesAsync(string person, bool kept = false, CancellationToken ct = default)
				=> c.GetAsync($"/v1/people-view/person/places?person={Q(person)}" + (kept ? "&kept=true" : string.Empty), MediaMindJsonContext.Default.PersonPlacesResult, ct);

			public Task<PersonFacesResult> PersonFacesAsync(string person, CancellationToken ct = default)
				=> c.GetAsync($"/v1/people-view/person/faces?person={Q(person)}", MediaMindJsonContext.Default.PersonFacesResult, ct);

			// Saved at once; what else changes because of it is a job ("people-recheck").
			public Task<PersonAnswerResult> AnswerAsync(PersonAnswerBody body, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/person/answer", body, MediaMindJsonContext.Default.PersonAnswerBody, MediaMindJsonContext.Default.PersonAnswerResult, ct);

			public Task<PersonAnswerResult> UndoAnswerAsync(string person, string undo, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/person/answer/undo", new PersonAnswerUndoBody(person, undo), MediaMindJsonContext.Default.PersonAnswerUndoBody, MediaMindJsonContext.Default.PersonAnswerResult, ct);

			public Task<JobSnapshot> RecheckAsync(string person, bool more, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/person/recheck", new PersonRecheckBody(person, more), MediaMindJsonContext.Default.PersonRecheckBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			public Task<OkResult> SetHomeAsync(string person, string? path, bool create, CancellationToken ct = default)
				=> c.PutAsync("/v1/people-view/person/home", new PersonHomeBody(person, path, create), MediaMindJsonContext.Default.PersonHomeBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<PersonFilesMovePlan> MovePlanAsync(PersonFilesMoveBody body, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/person/move-plan", body, MediaMindJsonContext.Default.PersonFilesMoveBody, MediaMindJsonContext.Default.PersonFilesMovePlan, ct);

			public Task<JobSnapshot> MoveFilesAsync(PersonFilesMoveBody body, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/person/move", body, MediaMindJsonContext.Default.PersonFilesMoveBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			// Where pictures of exactly these people go: a folder, "stay", or null to be asked.
			public Task<OkResult> SetGroupRuleAsync(IReadOnlyList<string> names, string? to, bool ask, CancellationToken ct = default)
				=> c.PutAsync("/v1/people-view/group-rule", new PeopleGroupRuleBody(names, to, ask), MediaMindJsonContext.Default.PeopleGroupRuleBody, MediaMindJsonContext.Default.OkResult, ct);

			// The folders a group keeps pictures of several of its people in.
			public Task<PeopleGroupFoldersResult> GroupSharedAsync(string group, CancellationToken ct = default)
				=> c.GetAsync($"/v1/people-view/group-folders?group={Q(group)}", MediaMindJsonContext.Default.PeopleGroupFoldersResult, ct);

			public Task<PeopleGroupFoldersResult> SetGroupSharedAsync(string group, string? add, string? remove, CancellationToken ct = default)
				=> c.PutAsync("/v1/people-view/group-folders", new PeopleGroupFoldersBody(group, add, remove), MediaMindJsonContext.Default.PeopleGroupFoldersBody, MediaMindJsonContext.Default.PeopleGroupFoldersResult, ct);

			public Task<JobSnapshot> ExportPickedAsync(IReadOnlyList<long> files, string to, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/export", new PeopleFilesExportBody(files, to), MediaMindJsonContext.Default.PeopleFilesExportBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			// A person's files (part "all", "home" = their own folder, "elsewhere"), or several people's.
			public Task<PeopleFilesResult> FilesAsync(IReadOnlyList<string> people, string part, bool together, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/files", new PeopleFilesBody(people, part, together), MediaMindJsonContext.Default.PeopleFilesBody, MediaMindJsonContext.Default.PeopleFilesResult, ct);

			// A folder's files: only those right in it, or everything below it.
			public Task<PeopleFilesResult> FolderFilesAsync(string path, bool below, CancellationToken ct = default)
				=> c.GetAsync($"/v1/people-view/folder-files?path={Q(path)}&below={(below ? "true" : "false")}", MediaMindJsonContext.Default.PeopleFilesResult, ct);

			public Task<JobSnapshot> ExportFolderAsync(string folder, bool below, string to, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/export", new PeopleExportBody([], "all", false, to, folder, below), MediaMindJsonContext.Default.PeopleExportBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			public Task<PeopleTagsResult> SetTagsAsync(string personId, IReadOnlyList<string> tags, CancellationToken ct = default)
				=> c.PutAsync($"/v1/people-view/people-tags?person={Q(personId)}", new PeopleTagsBody(tags), MediaMindJsonContext.Default.PeopleTagsBody, MediaMindJsonContext.Default.PeopleTagsResult, ct);

			// Zips those files into `to` as a job ("people-export"); refuses a file that is already there.
			public Task<JobSnapshot> ExportAsync(IReadOnlyList<string> people, string part, bool together, string to, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/export", new PeopleExportBody(people, part, together, to), MediaMindJsonContext.Default.PeopleExportBody, MediaMindJsonContext.Default.JobSnapshot, ct);

			public Task<OkResult> PinAsync(string key, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/pins", new PeoplePinBody(key), MediaMindJsonContext.Default.PeoplePinBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> UnpinAsync(IReadOnlyList<string> keys, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/unpin", new PeopleKeysBody(keys), MediaMindJsonContext.Default.PeopleKeysBody, MediaMindJsonContext.Default.OkResult, ct);

			// The best croppable face of one person, from another folder when this one has none;
			// 410 Gone means the engine found it is not a person at all.
			public Task<byte[]> PersonThumbnailAsync(string libraryId, long personId, int size = 160, CancellationToken ct = default)
				=> c.GetBytesAsync($"/v1/people-view/persons/{Q(libraryId)}/{personId}/thumbnail?size={size}", ct);

			// Background sweep: the engine checks these persons now and reports the ones that are not people.
			public Task<PeopleVerifyResult> VerifyAsync(IReadOnlyList<string> keys, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/verify", new PeopleKeysBody(keys), MediaMindJsonContext.Default.PeopleKeysBody, MediaMindJsonContext.Default.PeopleVerifyResult, ct);

			public Task<OkResult> HideAsync(IReadOnlyList<string> keys, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/hide", new PeopleKeysBody(keys), MediaMindJsonContext.Default.PeopleKeysBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> UnhideAsync(IReadOnlyList<string> keys, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/unhide", new PeopleKeysBody(keys), MediaMindJsonContext.Default.PeopleKeysBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> MergeAsync(IReadOnlyList<string> sourceKeys, IReadOnlyList<string> targetKeys, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/merge", new PeopleMergeBody(sourceKeys, targetKeys), MediaMindJsonContext.Default.PeopleMergeBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> MergeNamesAsync(string keep, string drop, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/same-person", new PeopleNamesBody(keep, drop), MediaMindJsonContext.Default.PeopleNamesBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> KeepNamesApartAsync(string keep, string drop, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/not-same-person", new PeopleNamesBody(keep, drop), MediaMindJsonContext.Default.PeopleNamesBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<PeopleCollection> CreateCollectionAsync(string name, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/collections", new PeopleCollectionNameBody(name), MediaMindJsonContext.Default.PeopleCollectionNameBody, MediaMindJsonContext.Default.PeopleCollection, ct);

			public Task<OkResult> RenameCollectionAsync(string id, string name, CancellationToken ct = default)
				=> c.PatchAsync($"/v1/people-view/collections/{Q(id)}", new PeopleCollectionNameBody(name), MediaMindJsonContext.Default.PeopleCollectionNameBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> DeleteCollectionAsync(string id, CancellationToken ct = default)
				=> c.DeleteAsync($"/v1/people-view/collections/{Q(id)}", MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> AddToCollectionAsync(string id, IReadOnlyList<string> keys, CancellationToken ct = default)
				=> c.PostAsync($"/v1/people-view/collections/{Q(id)}/members", new PeopleKeysBody(keys), MediaMindJsonContext.Default.PeopleKeysBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> RemoveFromCollectionsAsync(IReadOnlyList<string> keys, CancellationToken ct = default)
				=> c.PostAsync("/v1/people-view/collections/remove-members", new PeopleKeysBody(keys), MediaMindJsonContext.Default.PeopleKeysBody, MediaMindJsonContext.Default.OkResult, ct);
		}

		public sealed class GlobalPeopleApi(MediaMindApiClient c)
		{
			public Task<List<GlobalPerson>> ListAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/global/people", MediaMindJsonContext.Default.ListGlobalPerson, ct);

			public Task<GlobalPerson> CreateAsync(string name, CancellationToken ct = default)
				=> c.PostAsync("/v1/global/people", new NameRequiredBody(name), MediaMindJsonContext.Default.NameRequiredBody, MediaMindJsonContext.Default.GlobalPerson, ct);

			public Task<OkResult> RenameAsync(long id, string name, CancellationToken ct = default)
				=> c.PatchAsync($"/v1/global/people/{id}", new NameRequiredBody(name), MediaMindJsonContext.Default.NameRequiredBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> RemoveAsync(long id, CancellationToken ct = default)
				=> c.DeleteAsync($"/v1/global/people/{id}", MediaMindJsonContext.Default.OkResult, ct);

			public Task<PrimaryLocationResult> SetPrimaryLocationAsync(long id, string? path, CancellationToken ct = default)
				=> c.PutAsync($"/v1/global/people/{id}/primary-location", new NullablePathBody(path), MediaMindJsonContext.Default.NullablePathBody, MediaMindJsonContext.Default.PrimaryLocationResult, ct);

			public Task<OkResult> LinkAsync(long globalPersonId, string libraryId, long localPersonId, CancellationToken ct = default)
				=> c.PostAsync($"/v1/global/people/{globalPersonId}/link", new GlobalLinkBody(libraryId, localPersonId), MediaMindJsonContext.Default.GlobalLinkBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> UnlinkAsync(string libraryId, long localPersonId, CancellationToken ct = default)
				=> c.PostAsync("/v1/global/people/unlink", new GlobalLinkBody(libraryId, localPersonId), MediaMindJsonContext.Default.GlobalLinkBody, MediaMindJsonContext.Default.OkResult, ct);

			public Task<List<GlobalLinkSuggestion>> LinkSuggestionsAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/global/link-suggestions", MediaMindJsonContext.Default.ListGlobalLinkSuggestion, ct);

			public Task<OkResult> AcceptLinkSuggestionAsync(GlobalLinkSuggestionPair pair, CancellationToken ct = default)
				=> c.PostAsync("/v1/global/link-suggestions/link", pair, MediaMindJsonContext.Default.GlobalLinkSuggestionPair, MediaMindJsonContext.Default.OkResult, ct);

			public Task<OkResult> DismissLinkSuggestionAsync(GlobalLinkSuggestionPair pair, CancellationToken ct = default)
				=> c.PostAsync("/v1/global/link-suggestions/dismiss", pair, MediaMindJsonContext.Default.GlobalLinkSuggestionPair, MediaMindJsonContext.Default.OkResult, ct);

			public Task<List<GlobalMoveSuggestionGroup>> MoveSuggestionsAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/global/move-suggestions", MediaMindJsonContext.Default.ListGlobalMoveSuggestionGroup, ct);

			public Task<OkResult> DismissMoveSuggestionAsync(GlobalMoveSuggestionDismiss body, CancellationToken ct = default)
				=> c.PostAsync("/v1/global/move-suggestions/dismiss", body, MediaMindJsonContext.Default.GlobalMoveSuggestionDismiss, MediaMindJsonContext.Default.OkResult, ct);

			public Task<GlobalMoveExecuteReport> ExecuteMoveAsync(GlobalMoveExecuteBody body, CancellationToken ct = default)
				=> c.PostAsync("/v1/global/move-suggestions/execute", body, MediaMindJsonContext.Default.GlobalMoveExecuteBody, MediaMindJsonContext.Default.GlobalMoveExecuteReport, ct);

			public Task<GlobalMoveUndoInfo> UndoableMoveAsync(CancellationToken ct = default)
				=> c.GetAsync("/v1/global/moves/undoable", MediaMindJsonContext.Default.GlobalMoveUndoInfo, ct);

			// With a manifest (from a move's result), that move; else the most recent one.
			public Task<ExecutionReport> UndoMoveAsync(string? manifest = null, CancellationToken ct = default)
				=> c.PostAsync("/v1/global/moves/undo" + (manifest is null ? string.Empty : $"?manifest={Q(manifest)}"), MediaMindJsonContext.Default.ExecutionReport, ct);
		}
	}
}
