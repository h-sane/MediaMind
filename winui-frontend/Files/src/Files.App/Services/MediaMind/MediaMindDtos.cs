// Copyright (c) Files Community
// Licensed under the MIT License.

using System.Text.Json.Serialization;

namespace Files.App.Services.MediaMind
{
	// Mirrors app/src/renderer/src/api/client.ts verbatim (same order, same section
	// comments) so the two can be diffed side by side. That file is the spec —
	// update this one to match it, not the other way around.

	// ---------------------------------------------------------------------------
	// Shared types
	// ---------------------------------------------------------------------------

	public sealed record Health(
		[property: JsonPropertyName("status")] string Status,
		[property: JsonPropertyName("version")] string Version);

	public sealed record Library(
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("watched")] bool Watched = false,
		[property: JsonPropertyName("watch_faces")] bool WatchFaces = false,
		// "inbox": pictures arrive here and are sorted out into people's folders; "people": kept here.
		[property: JsonPropertyName("role")] string? Role = null);

	public sealed record FolderRef(
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name);

	// Whether new files in a folder are checked as they arrive (GET/PUT /v1/libraries/watch).
	public sealed record WatchStatus(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("library_id")] string? LibraryId,
		[property: JsonPropertyName("watched")] bool Watched,
		[property: JsonPropertyName("covered_by")] FolderRef? CoveredBy,
		[property: JsonPropertyName("watched_inside")] IReadOnlyList<FolderRef> WatchedInside,
		[property: JsonPropertyName("faces")] bool Faces = false,
		[property: JsonPropertyName("role")] string? Role = null,
		// The ignored folder it is, or lies in: neither scanned nor watched.
		[property: JsonPropertyName("ignored_by")] string? IgnoredBy = null,
		// The same for a folder kept for duplicates only: no faces are looked for.
		[property: JsonPropertyName("duplicates_only_by")] string? DuplicatesOnlyBy = null);

	// The folders inside a folder, to choose what is looked for in each and which are watched (GET /v1/folder-choices).
	public sealed record FolderChoices(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("library_id")] string? LibraryId,
		[property: JsonPropertyName("watched")] bool Watched,
		[property: JsonPropertyName("watched_for_faces")] bool WatchedForFaces,
		[property: JsonPropertyName("ignored_by")] string? IgnoredBy,
		[property: JsonPropertyName("duplicates_only_by")] string? DuplicatesOnlyBy,
		[property: JsonPropertyName("folders")] IReadOnlyList<SubfolderChoice> Folders);

	// Files null: never scanned. Person: whose own folder it is.
	public sealed record SubfolderChoice(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("ignored")] bool Ignored,
		[property: JsonPropertyName("duplicates_only")] bool DuplicatesOnly,
		[property: JsonPropertyName("watched")] bool Watched,
		[property: JsonPropertyName("files")] int? Files,
		[property: JsonPropertyName("person")] string? Person);

	// Folders relative to Path, "" being Path itself; those named nowhere stay as they are. Restore:
	// faces and duplicates again.
	public sealed record FolderChoicesBody(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("ignore")] IReadOnlyList<string> Ignore,
		[property: JsonPropertyName("duplicates_only")] IReadOnlyList<string> DuplicatesOnly,
		[property: JsonPropertyName("restore")] IReadOnlyList<string> Restore,
		[property: JsonPropertyName("unwatch")] IReadOnlyList<string> Unwatch,
		[property: JsonPropertyName("watch")] IReadOnlyList<string> Watch);

	// Removed: files that left MediaMind. Returned: files known again; a scan brings their faces back.
	// FacesRemoved: files that stayed, without their faces. The others count folders; Restored ones want a scan.
	public sealed record FolderChoicesResult(
		[property: JsonPropertyName("removed")] int Removed,
		[property: JsonPropertyName("returned")] int Returned,
		[property: JsonPropertyName("ignored")] int Ignored = 0,
		[property: JsonPropertyName("restored")] int Restored = 0,
		[property: JsonPropertyName("duplicates_only")] int DuplicatesOnly = 0,
		[property: JsonPropertyName("faces_removed")] int FacesRemoved = 0,
		// Saved, and counting; what is known follows by itself when the work running there is done.
		[property: JsonPropertyName("waiting")] bool Waiting = false)
	{
		public bool ChangedWhatIsKnown => Ignored + Restored + DuplicatesOnly > 0;

		// What the window before a watch was answered: look for faces too, or copies only.
		[JsonIgnore]
		public bool Faces { get; init; } = true;

		public static FolderChoicesResult operator +(FolderChoicesResult a, FolderChoicesResult b)
			=> new(a.Removed + b.Removed, a.Returned + b.Returned, a.Ignored + b.Ignored, a.Restored + b.Restored,
				a.DuplicatesOnly + b.DuplicatesOnly, a.FacesRemoved + b.FacesRemoved, a.Waiting || b.Waiting);
	}

	// Faces null keeps the folder's faces setting (off for a folder never watched).
	// Role "inbox" (a source: new pictures arrive here) or "people" (a destination: people's folders
	// are here) also turns faces on unless Faces says otherwise; null keeps the folder's role.
	public sealed record WatchBody(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("watched")] bool Watched,
		[property: JsonPropertyName("faces")] bool? Faces = null,
		[property: JsonPropertyName("role")] string? Role = null);

	public sealed record JobSnapshot(
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("type")] string Type,
		[property: JsonPropertyName("state")] string State,
		[property: JsonPropertyName("phase")] string Phase,
		[property: JsonPropertyName("done")] long Done,
		[property: JsonPropertyName("total")] long Total,
		[property: JsonPropertyName("error")] string Error,
		[property: JsonPropertyName("result")] Dictionary<string, object>? Result,
		[property: JsonPropertyName("created_at")] double CreatedAt,
		[property: JsonPropertyName("finished_at")] double? FinishedAt,
		[property: JsonPropertyName("triggered_by")] string TriggeredBy,
		// What the engine is working on right now (a file name) and running counters;
		// absent from an older engine.
		[property: JsonPropertyName("detail")] string? Detail = null,
		[property: JsonPropertyName("stats")] Dictionary<string, long>? Stats = null,
		// A long scan's whole plan: what it will do, which step is running, and how far the job is.
		[property: JsonPropertyName("steps")] List<string>? Steps = null,
		[property: JsonPropertyName("step")] long Step = 0,
		[property: JsonPropertyName("percent")] double Percent = 0,
		// Where it works (an absolute path, moving on with the job) and who it is for, when about one person.
		[property: JsonPropertyName("folder")] string? Folder = null,
		[property: JsonPropertyName("person")] string? Person = null);

	public sealed record DuplicateFile(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("size")] long Size,
		[property: JsonPropertyName("mtime")] double Mtime,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("width")] int Width,
		[property: JsonPropertyName("height")] int Height,
		[property: JsonPropertyName("suggested_keep")] bool SuggestedKeep,
		[property: JsonPropertyName("resolution")] string? Resolution,
		// "offline": its drive is not connected right now.
		[property: JsonPropertyName("state")] string State = "ok",
		// A file in another folder: Path is absolute and Folder names where it is. Pair and Side ("new"
		// or "there") name a file that is in no set of the folder's own check.
		[property: JsonPropertyName("side")] string? Side = null,
		[property: JsonPropertyName("folder")] string? Folder = null,
		[property: JsonPropertyName("recycle_bin")] bool? RecycleBin = null,
		[property: JsonPropertyName("pair")] long? Pair = null);

	// One file of a set with a copy in another folder, as the page showed it: the engine leaves one
	// that changed since alone.
	public sealed record DuplicateSetFile(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("size")] long Size,
		[property: JsonPropertyName("mtime")] double Mtime,
		[property: JsonPropertyName("permanent")] bool Permanent);

	public sealed record DuplicateSetAnswer(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("keep")] IReadOnlyList<DuplicateSetFile> Keep,
		[property: JsonPropertyName("remove")] IReadOnlyList<DuplicateSetFile> Remove);

	public sealed record DuplicateSetAnswersBody([property: JsonPropertyName("sets")] IReadOnlyList<DuplicateSetAnswer> Sets);

	public sealed record DuplicateSetKeepBody([property: JsonPropertyName("paths")] IReadOnlyList<string> Paths);

	// Id below zero: a file here with copies only in other folders.
	public sealed record DuplicateGroup(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("match")] string Match,
		[property: JsonPropertyName("files")] IReadOnlyList<DuplicateFile> Files);

	public sealed record DuplicatesSummary(
		[property: JsonPropertyName("groups")] int Groups,
		[property: JsonPropertyName("files")] int Files,
		[property: JsonPropertyName("reclaimable_bytes")] long ReclaimableBytes);

	public sealed record DuplicatesOut(
		[property: JsonPropertyName("scan_id")] string ScanId,
		[property: JsonPropertyName("scanned_at")] double? ScannedAt,
		[property: JsonPropertyName("summary")] DuplicatesSummary Summary,
		[property: JsonPropertyName("groups")] IReadOnlyList<DuplicateGroup> Groups,
		[property: JsonPropertyName("checked_here")] bool CheckedHere = true,
		// Sent back as `known`, the answer is only Unchanged (and no groups) while nothing changed.
		[property: JsonPropertyName("version")] string Version = "",
		[property: JsonPropertyName("unchanged")] bool Unchanged = false);

	public sealed record ManifestEntry(
		[property: JsonPropertyName("source")] string Source,
		[property: JsonPropertyName("action")] string Action,
		[property: JsonPropertyName("destination")] string Destination,
		[property: JsonPropertyName("error")] string Error);

	public sealed record ExecutionReport(
		[property: JsonPropertyName("planned")] int Planned,
		[property: JsonPropertyName("handled")] int Handled,
		[property: JsonPropertyName("ok")] bool Ok,
		[property: JsonPropertyName("dry_run")] bool DryRun,
		[property: JsonPropertyName("manifest_path")] string? ManifestPath,
		[property: JsonPropertyName("entries")] IReadOnlyList<ManifestEntry> Entries);

	// ---------------------------------------------------------------------------
	// Duplicate flag types (Performance & Ingest V4 Phase 3 — incremental,
	// advisory notices raised during ingest; independent of the manual dedupe
	// scan's DuplicatesOut above)
	// ---------------------------------------------------------------------------

	public sealed record DuplicateFlag(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("match_path")] string MatchPath,
		[property: JsonPropertyName("match_type")] string MatchType,
		[property: JsonPropertyName("flagged_at")] double FlaggedAt);

	public sealed record DuplicateLocation(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("is_source")] bool IsSource);

	public sealed record DuplicateLocationGroup(
		[property: JsonPropertyName("source")] string Source,
		[property: JsonPropertyName("locations")] IReadOnlyList<DuplicateLocation> Locations);

	// ---------------------------------------------------------------------------
	// Library file browser types (live, filesystem-first)
	// ---------------------------------------------------------------------------

	public sealed record FileEntry(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("size")] long Size,
		[property: JsonPropertyName("mtime")] double Mtime);

	public sealed record LibraryFiles(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("root")] string Root,
		[property: JsonPropertyName("total")] int Total,
		[property: JsonPropertyName("files")] IReadOnlyList<FileEntry> Files);

	// ---------------------------------------------------------------------------
	// Explorer shell (whole-filesystem browsing, library-free)
	// ---------------------------------------------------------------------------

	public sealed record Drive(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("label")] string Label);

	public sealed record BrowseFolder(
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("has_media")] bool? HasMedia,
		[property: JsonPropertyName("mtime")] double Mtime,
		[property: JsonPropertyName("created")] double? Created,
		[property: JsonPropertyName("accessed")] double? Accessed,
		[property: JsonPropertyName("read_only")] bool? ReadOnly,
		[property: JsonPropertyName("hidden")] bool? Hidden,
		[property: JsonPropertyName("system")] bool? System);

	public sealed record BrowseFile(
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("size")] long Size,
		[property: JsonPropertyName("mtime")] double Mtime,
		[property: JsonPropertyName("created")] double? Created,
		[property: JsonPropertyName("accessed")] double? Accessed,
		[property: JsonPropertyName("read_only")] bool? ReadOnly,
		[property: JsonPropertyName("hidden")] bool? Hidden,
		[property: JsonPropertyName("system")] bool? System);

	public sealed record BrowseDir(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("folders")] IReadOnlyList<BrowseFolder> Folders,
		[property: JsonPropertyName("files")] IReadOnlyList<BrowseFile> Files);

	// ---------------------------------------------------------------------------
	// Explorer shell — file operations (M12 Phase B)
	// ---------------------------------------------------------------------------

	public sealed record FsUndoResult(
		[property: JsonPropertyName("ok")] bool Ok,
		[property: JsonPropertyName("kind")] string? Kind,
		[property: JsonPropertyName("message")] string Message);

	public sealed record FsRedoResult(
		[property: JsonPropertyName("ok")] bool Ok,
		[property: JsonPropertyName("kind")] string? Kind,
		[property: JsonPropertyName("message")] string Message);

	// ---------------------------------------------------------------------------
	// Explorer shell — metadata + Quick Access (M12 Phase C)
	// ---------------------------------------------------------------------------

	public sealed record BrowseMetadata(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("size")] long Size,
		[property: JsonPropertyName("mtime")] double Mtime,
		[property: JsonPropertyName("width")] int? Width,
		[property: JsonPropertyName("height")] int? Height,
		[property: JsonPropertyName("duration_seconds")] double? DurationSeconds,
		[property: JsonPropertyName("created")] double? Created,
		[property: JsonPropertyName("accessed")] double? Accessed,
		[property: JsonPropertyName("read_only")] bool? ReadOnly,
		[property: JsonPropertyName("hidden")] bool? Hidden,
		[property: JsonPropertyName("system")] bool? System,
		[property: JsonPropertyName("owner")] string? Owner);

	public sealed record FolderStats(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("item_count")] int? ItemCount,
		[property: JsonPropertyName("total_bytes")] long? TotalBytes);

	public sealed record FolderPerson(
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("sample_face_id")] long SampleFaceId);

	public sealed record FolderFaces(
		[property: JsonPropertyName("library_id")] string? LibraryId,
		[property: JsonPropertyName("persons")] IReadOnlyList<FolderPerson> Persons,
		[property: JsonPropertyName("total_persons")] int TotalPersons);

	public sealed record DiskUsage(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("total_bytes")] long TotalBytes,
		[property: JsonPropertyName("used_bytes")] long UsedBytes,
		[property: JsonPropertyName("free_bytes")] long FreeBytes);

	public sealed record QuickAccessEntry(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name);

	public sealed record QuickAccessList(
		[property: JsonPropertyName("pins")] IReadOnlyList<QuickAccessEntry> Pins);

	public sealed record RecentFile(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("size")] long Size,
		[property: JsonPropertyName("mtime")] double Mtime,
		[property: JsonPropertyName("opened_at")] double OpenedAt);

	public sealed record RecentFilesList(
		[property: JsonPropertyName("files")] IReadOnlyList<RecentFile> Files);

	public sealed record MediaMindSettings(
		[property: JsonPropertyName("recent_files_enabled")] bool RecentFilesEnabled,
		[property: JsonPropertyName("auto_scan_enabled")] bool AutoScanEnabled,
		[property: JsonPropertyName("auto_scan_mode")] string AutoScanMode);

	public sealed record MediaMindSettingsPatch(
		[property: JsonPropertyName("recent_files_enabled")] bool? RecentFilesEnabled = null,
		[property: JsonPropertyName("auto_scan_enabled")] bool? AutoScanEnabled = null,
		[property: JsonPropertyName("auto_scan_mode")] string? AutoScanMode = null);

	// ---------------------------------------------------------------------------
	// Discovery suggestions (auto_scan_mode: 'system' — folders with new media
	// found outside any registered library)
	// ---------------------------------------------------------------------------

	public sealed record DiscoverySuggestion(
		[property: JsonPropertyName("folder")] string Folder,
		[property: JsonPropertyName("media_count")] int MediaCount,
		[property: JsonPropertyName("first_seen")] double FirstSeen,
		[property: JsonPropertyName("last_seen")] double LastSeen);

	// ---------------------------------------------------------------------------
	// Provider types (M5)
	// ---------------------------------------------------------------------------

	public sealed record License(
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("url")] string Url,
		[property: JsonPropertyName("commercial_use")] bool CommercialUse,
		[property: JsonPropertyName("summary")] string Summary);

	public sealed record Provider(
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("description")] string Description,
		[property: JsonPropertyName("guidance")] string Guidance,
		[property: JsonPropertyName("license")] License License,
		[property: JsonPropertyName("installed")] bool Installed,
		[property: JsonPropertyName("size_bytes")] long SizeBytes,
		[property: JsonPropertyName("embedding_dim")] int EmbeddingDim);

	// ---------------------------------------------------------------------------
	// Person types (M5)
	// ---------------------------------------------------------------------------

	public sealed record Person(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("auto_label")] string AutoLabel,
		[property: JsonPropertyName("name")] string? Name,
		[property: JsonPropertyName("face_count")] int FaceCount,
		[property: JsonPropertyName("media_count")] int MediaCount,
		[property: JsonPropertyName("sample_face_ids")] IReadOnlyList<long> SampleFaceIds,
		[property: JsonPropertyName("primary_folder_path")] string? PrimaryFolderPath);

	/// <summary>
	/// ADR-0001 recurring-unnamed-faces browse surface. <see cref="TotalUnnamed"/>
	/// counts every unnamed cluster regardless of the floor, so the UI can offer a
	/// "show all" hatch below <see cref="MinAppearances"/>.
	/// </summary>
	public sealed record RecurringUnnamed(
		[property: JsonPropertyName("persons")] IReadOnlyList<Person> Persons,
		[property: JsonPropertyName("min_appearances")] int MinAppearances,
		[property: JsonPropertyName("total_unnamed")] int TotalUnnamed);

	// ---------------------------------------------------------------------------
	// Global (cross-library) people
	// ---------------------------------------------------------------------------

	public sealed record GlobalPersonMember(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("library_path")] string LibraryPath,
		[property: JsonPropertyName("local_person_id")] long LocalPersonId,
		[property: JsonPropertyName("provider_id")] string ProviderId,
		[property: JsonPropertyName("name")] string? Name,
		[property: JsonPropertyName("face_count")] int FaceCount,
		[property: JsonPropertyName("media_count")] int MediaCount,
		[property: JsonPropertyName("sample_face_ids")] IReadOnlyList<long> SampleFaceIds);

	public sealed record GlobalPerson(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("primary_location")] string? PrimaryLocation,
		[property: JsonPropertyName("media_count")] int MediaCount,
		[property: JsonPropertyName("members")] IReadOnlyList<GlobalPersonMember> Members);

	public sealed record GlobalLinkSuggestion(
		[property: JsonPropertyName("library_id_a")] string LibraryIdA,
		[property: JsonPropertyName("local_person_id_a")] long LocalPersonIdA,
		[property: JsonPropertyName("library_id_b")] string LibraryIdB,
		[property: JsonPropertyName("local_person_id_b")] long LocalPersonIdB,
		[property: JsonPropertyName("similarity")] double Similarity);

	public sealed record GlobalLinkSuggestionPair(
		[property: JsonPropertyName("library_id_a")] string LibraryIdA,
		[property: JsonPropertyName("local_person_id_a")] long LocalPersonIdA,
		[property: JsonPropertyName("library_id_b")] string LibraryIdB,
		[property: JsonPropertyName("local_person_id_b")] long LocalPersonIdB);

	public sealed record GlobalMoveSuggestionItem(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("abs_path")] string AbsPath,
		[property: JsonPropertyName("content_hash")] string? ContentHash);

	public sealed record GlobalMoveSuggestionGroup(
		[property: JsonPropertyName("global_person_id")] long GlobalPersonId,
		[property: JsonPropertyName("global_person_name")] string GlobalPersonName,
		[property: JsonPropertyName("primary_location")] string PrimaryLocation,
		[property: JsonPropertyName("items")] IReadOnlyList<GlobalMoveSuggestionItem> Items);

	public sealed record GlobalMoveSuggestionDismiss(
		[property: JsonPropertyName("global_person_id")] long GlobalPersonId,
		[property: JsonPropertyName("content_hash")] string ContentHash);

	public sealed record GlobalMoveExecuteItem(
		[property: JsonPropertyName("global_person_id")] long GlobalPersonId,
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("file_id")] long FileId);

	public sealed record GlobalMoveExecuteBody(
		[property: JsonPropertyName("items")] IReadOnlyList<GlobalMoveExecuteItem> Items,
		[property: JsonPropertyName("dry_run")] bool? DryRun = null,
		[property: JsonPropertyName("expected_count")] int? ExpectedCount = null,
		[property: JsonPropertyName("expected_plan_hash")] string? ExpectedPlanHash = null);

	public sealed record GlobalMoveExecuteReport(
		[property: JsonPropertyName("planned")] int Planned,
		[property: JsonPropertyName("handled")] int Handled,
		[property: JsonPropertyName("ok")] bool Ok,
		[property: JsonPropertyName("dry_run")] bool DryRun,
		[property: JsonPropertyName("manifest_path")] string? ManifestPath,
		[property: JsonPropertyName("entries")] IReadOnlyList<ManifestEntry> Entries,
		[property: JsonPropertyName("plan_hash")] string PlanHash);

	public sealed record GlobalMoveUndoInfo(
		[property: JsonPropertyName("available")] bool Available,
		[property: JsonPropertyName("file_count")] int FileCount,
		[property: JsonPropertyName("destinations")] IReadOnlyList<string> Destinations);

	public sealed record PersonsOut(
		[property: JsonPropertyName("scan_id")] string ScanId,
		[property: JsonPropertyName("scanned_at")] double? ScannedAt,
		[property: JsonPropertyName("provider_id")] string ProviderId,
		[property: JsonPropertyName("persons")] IReadOnlyList<Person> Persons,
		[property: JsonPropertyName("unassigned_faces")] int UnassignedFaces,
		[property: JsonPropertyName("no_face_files")] int NoFaceFiles,
		[property: JsonPropertyName("unreadable_files")] int UnreadableFiles,
		[property: JsonPropertyName("pending_count")] int PendingCount,
		[property: JsonPropertyName("multi_person_count")] int MultiPersonCount);

	// People tree (ADR-0007/0008): person-centric projection. Groups mirror folder
	// nesting and hold only sub-Groups and Persons — never media directly.
	public sealed record PeopleGroup(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("subgroups")] IReadOnlyList<PeopleGroup> Subgroups,
		[property: JsonPropertyName("persons")] IReadOnlyList<Person> Persons,
		[property: JsonPropertyName("total_persons")] int TotalPersons);

	public sealed record PeopleTreeOut(
		[property: JsonPropertyName("scan_id")] string ScanId,
		[property: JsonPropertyName("scanned_at")] double? ScannedAt,
		[property: JsonPropertyName("root")] PeopleGroup Root);

	// Every folder's people tree in one request (GET /v1/people-trees), for the sidebar.
	public sealed record FolderPeopleTreeOut(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("scan_id")] string ScanId,
		[property: JsonPropertyName("scanned_at")] double? ScannedAt,
		[property: JsonPropertyName("root")] PeopleGroup Root);

	public sealed record PersonMediaItem(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("abs_path")] string AbsPath,
		[property: JsonPropertyName("kind")] string Kind,
		// Placement-attributed files (ADR-0010) carry no matching face for this
		// person — FaceId/Bbox are null and ViaPlacement is true.
		[property: JsonPropertyName("face_id")] long? FaceId,
		[property: JsonPropertyName("bbox")] IReadOnlyList<double>? Bbox,
		[property: JsonPropertyName("via_placement")] bool? ViaPlacement,
		[property: JsonPropertyName("via_manual")] bool? ViaManual = null);

	// A file the last scan could not process, kept with the reason (the folder view's "Not scanned" pane).
	public sealed record UnprocessedFile(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("abs_path")] string AbsPath,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("size")] long Size,
		[property: JsonPropertyName("reason")] string Reason,
		[property: JsonPropertyName("message")] string Message,
		[property: JsonPropertyName("attempts")] int Attempts,
		[property: JsonPropertyName("failed_at")] double FailedAt,
		[property: JsonPropertyName("person_ids")] IReadOnlyList<long> PersonIds);

	public sealed record UnprocessedTagBody(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("more_paths")] IReadOnlyList<string> MorePaths);

	// Teach who's who (backend api/routes/teach.py): one detected face to pick as an example.
	public sealed record TeachFace(
		[property: JsonPropertyName("face_id")] long FaceId,
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("abs_path")] string AbsPath,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("frame_no")] int FrameNo,
		[property: JsonPropertyName("width")] double Width,
		[property: JsonPropertyName("person_id")] long? PersonId,
		[property: JsonPropertyName("person_name")] string? PersonName,
		[property: JsonPropertyName("is_example")] bool IsExample,
		[property: JsonPropertyName("background")] bool Background);

	// A person's example face in another library; its thumbnail comes from that library.
	public sealed record TeachForeignExample(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("face")] TeachFace Face);

	public sealed record TeachFacesResult(
		[property: JsonPropertyName("total")] int Total,
		[property: JsonPropertyName("faces")] IReadOnlyList<TeachFace> Faces);

	// PersonId is null for someone named only in another library so far.
	public sealed record TeachPerson(
		[property: JsonPropertyName("person_id")] long? PersonId,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("examples_here")] int ExamplesHere,
		[property: JsonPropertyName("examples_elsewhere")] int ExamplesElsewhere,
		[property: JsonPropertyName("files")] int Files,
		// Only in a few pictures here (or named only elsewhere): listed apart, without a 1-9 key.
		[property: JsonPropertyName("guest")] bool Guest = false,
		// This person's physical folder (absolute, may be in another library); null until chosen.
		[property: JsonPropertyName("primary_location")] string? PrimaryLocation = null);

	// Someone a face can be said to be instead: anyone named in any folder. PersonId is null until
	// they are a person of this folder (picking them creates them by name); Group is the name of
	// the folder they belong to, null when no folder has them.
	public sealed record TeachName(
		[property: JsonPropertyName("person_id")] long? PersonId,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("group")] string? Group = null);

	// Files, not faces: sorted = someone in it is named; unsorted = faces, nobody named yet.
	public sealed record TeachStats(
		[property: JsonPropertyName("total")] int Total,
		[property: JsonPropertyName("sorted")] int Sorted,
		[property: JsonPropertyName("unsorted")] int Unsorted,
		[property: JsonPropertyName("no_faces")] int NoFaces,
		// The files lying in the folder itself, not in a folder below it, and why each is still
		// there (placement.here_breakdown). Null from an engine older than this.
		[property: JsonPropertyName("here")] TeachHere? Here = null);

	// Files is how many lie there; the rest add up to it. Home: already in their place.
	public sealed record TeachHere(
		[property: JsonPropertyName("files")] int Files,
		[property: JsonPropertyName("home")] int Home,
		[property: JsonPropertyName("ready")] int Ready,
		[property: JsonPropertyName("ready_elsewhere")] int ReadyElsewhere,
		[property: JsonPropertyName("check")] int Check,
		[property: JsonPropertyName("no_folder")] int NoFolder,
		[property: JsonPropertyName("groups_waiting")] int GroupsWaiting,
		[property: JsonPropertyName("groups_no_folder")] int GroupsNoFolder,
		[property: JsonPropertyName("groups_kept")] int GroupsKept,
		[property: JsonPropertyName("added_no_move")] int AddedNoMove,
		[property: JsonPropertyName("unnamed")] int Unnamed,
		[property: JsonPropertyName("no_faces")] int NoFaces,
		[property: JsonPropertyName("kept")] int Kept,
		// Files of someone whose own folder is outside this one, waiting for the user to confirm them.
		[property: JsonPropertyName("confirm")] int Confirm = 0,
		// Files whose folder already has an exact copy: they wait on Duplicates.
		[property: JsonPropertyName("copies")] int Copies = 0,
		// Files the user chose to ignore.
		[property: JsonPropertyName("ignored")] int Ignored = 0);

	public sealed record PrimaryLocationBody(
		[property: JsonPropertyName("path")] string? Path,
		// Make the folder first (its parent must exist); one already there is used as it is.
		[property: JsonPropertyName("create")] bool Create = false);

	public sealed record PersonMovePlan(
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("primary_location")] string PrimaryLocation,
		[property: JsonPropertyName("moves")] int Moves,
		[property: JsonPropertyName("to_group_folders")] int ToGroupFolders,
		[property: JsonPropertyName("groups_waiting")] int GroupsWaiting,
		[property: JsonPropertyName("plan_hash")] string PlanHash,
		// Identical copies already in the folder: left where they are, not copied again.
		[property: JsonPropertyName("already_there")] int AlreadyThere = 0);

	public sealed record PersonMoveBody(
		[property: JsonPropertyName("expected_plan_hash")] string ExpectedPlanHash);

	public sealed record GroupFolderOption(
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("path")] string Path);

	// A picture with two or more named people: it can only go one place, so it waits for a choice.
	public sealed record GroupQuestion(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("abs_path")] string AbsPath,
		[property: JsonPropertyName("people")] IReadOnlyList<string> People,
		[property: JsonPropertyName("folders")] IReadOnlyList<GroupFolderOption> Folders,
		[property: JsonPropertyName("new_folder_parent")] string NewFolderParent,
		// "image" or "video", and the folders already under NewFolderParent (an OT4 made earlier).
		[property: JsonPropertyName("kind")] string Kind = "image",
		[property: JsonPropertyName("existing_folders")] IReadOnlyList<string>? ExistingFolders = null);

	// A picture or video in which the scan found no face.
	public sealed record NoFaceFile(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("abs_path")] string AbsPath,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("size")] long Size,
		[property: JsonPropertyName("folder_person")] string? FolderPerson = null,
		// False: the scan never got through it, and `reason` says why when that is known.
		[property: JsonPropertyName("scanned")] bool Scanned = true,
		[property: JsonPropertyName("reason")] string Reason = "");

	public sealed record RescanFilesBody(
		[property: JsonPropertyName("paths")] IReadOnlyList<string> Paths);

	public sealed record ForgetMissingBody(
		[property: JsonPropertyName("paths")] IReadOnlyList<string>? Paths);

	public sealed record NoFaceAnswerBody(
		[property: JsonPropertyName("paths")] List<string> Paths,
		[property: JsonPropertyName("person")] string? Person = null);

	public sealed record NoFaceMovedBody(
		[property: JsonPropertyName("destinations")] List<string> Destinations);

	// A file the user chose to ignore: none of its faces count anywhere until they stop ignoring it.
	public sealed record IgnoredFile(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("abs_path")] string AbsPath,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("size")] long Size);

	public sealed record IgnoredFilesBody(
		[property: JsonPropertyName("paths")] List<string> Paths);

	public sealed record IgnoredFilesResult(
		[property: JsonPropertyName("ignored")] List<string>? Ignored = null,
		[property: JsonPropertyName("restored")] List<string>? Restored = null);

	public sealed record GroupPlaceBody(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("choice")] string Choice,
		[property: JsonPropertyName("person")] string? Person,
		[property: JsonPropertyName("folder_name")] string? FolderName,
		[property: JsonPropertyName("remember")] bool Remember,
		// For "existing": a folder that is already there.
		[property: JsonPropertyName("folder_path")] string? FolderPath = null);

	public sealed record GroupFolderList(
		[property: JsonPropertyName("folders")] IReadOnlyList<string> Folders);

	public sealed record GroupPlaceResult(
		[property: JsonPropertyName("moved")] int Moved,
		[property: JsonPropertyName("remembered")] bool Remembered,
		[property: JsonPropertyName("dest")] string? Dest = null);

	// What kind of folder a library is. Guessed: nobody said yet, Role is the guess (or null).
	public sealed record FolderRoleInfo(
		[property: JsonPropertyName("role")] string? Role,
		[property: JsonPropertyName("guessed")] bool Guessed,
		[property: JsonPropertyName("reason")] string Reason);

	public sealed record FolderRoleBody(
		[property: JsonPropertyName("role")] string? Role);

	// A named person in an inbox: their files here, how many can move now, and their folder.
	public sealed record InboxPerson(
		[property: JsonPropertyName("person_id")] long? PersonId,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("files_here")] int FilesHere,
		[property: JsonPropertyName("ready")] int Ready,
		[property: JsonPropertyName("folder")] string? Folder,
		[property: JsonPropertyName("check")] IReadOnlyList<InboxHeldFile> Check,
		[property: JsonPropertyName("other")] IReadOnlyList<InboxHeldFile> Other,
		// Files whose move out of this folder waits for the user to say they really are this person.
		[property: JsonPropertyName("confirm")] IReadOnlyList<string>? Confirm = null,
		// True when this person's own folder is outside this one: they are a guest here.
		[property: JsonPropertyName("leaving")] bool Leaving = false,
		// Their pictures with other people named too (group pictures), by where each stands.
		[property: JsonPropertyName("groups")] InboxPersonGroups? Groups = null,
		// Files with an exact copy in this person's folder already: answered on Duplicates.
		[property: JsonPropertyName("copies")] IReadOnlyList<string>? Copies = null,
		// What their page lists first: the files counted in Ready, or, with no folder yet, the files
		// that wait for one.
		[property: JsonPropertyName("files")] IReadOnlyList<string>? Files = null);

	// Library-relative paths of a person's group pictures in this folder that are not in anyone's
	// own folder: a question in Group pictures, answered earlier (they stay where they are), moved
	// by a rule the user saved, or of people none of whom has a folder yet.
	public sealed record InboxPersonGroups(
		[property: JsonPropertyName("waiting")] IReadOnlyList<string> Waiting,
		[property: JsonPropertyName("answered")] IReadOnlyList<string> Answered,
		[property: JsonPropertyName("rule")] IReadOnlyList<string> Rule,
		[property: JsonPropertyName("no_folder")] IReadOnlyList<string> NoFolder)
	{
		public IEnumerable<string> All => Waiting.Concat(Answered).Concat(Rule).Concat(NoFolder);
	}

	// A file of this person that holds another face the user has to look at: Suggestion is who the
	// sort doubts it is (empty when it asks about someone with no name), null when nobody asked.
	public sealed record InboxHeldFile(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("face_id")] long FaceId,
		[property: JsonPropertyName("suggestion")] string? Suggestion);

	public sealed record InboxReady(
		[property: JsonPropertyName("people")] IReadOnlyList<InboxPerson> People,
		[property: JsonPropertyName("ready_total")] int ReadyTotal,
		[property: JsonPropertyName("groups_waiting")] int GroupsWaiting,
		[property: JsonPropertyName("no_folder_files")] int NoFolderFiles,
		// People's own folders inside this one (library-relative, "/"): their files are already home.
		[property: JsonPropertyName("homes")] IReadOnlyList<string>? Homes = null,
		// Confirmed files ready to go out to folders outside this one, and files still waiting a confirm.
		[property: JsonPropertyName("guests_ready_total")] int GuestsReadyTotal = 0,
		[property: JsonPropertyName("confirm_total")] int ConfirmTotal = 0,
		// Files whose folder already has an exact copy: they wait on Duplicates.
		[property: JsonPropertyName("copies_total")] int CopiesTotal = 0,
		// The part of ReadyTotal on nobody's page: group pictures a saved choice has a folder for.
		[property: JsonPropertyName("groups_ready")] IReadOnlyList<string>? GroupsReady = null);

	// A file another program is still writing: its size so far, and the scanned folders it lies in.
	public sealed record DownloadingFile(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("size")] long Size,
		[property: JsonPropertyName("library_ids")] IReadOnlyList<string> LibraryIds,
		[property: JsonPropertyName("folder")] string Folder,
		[property: JsonPropertyName("watched")] bool Watched);

	// Under: the subfolder the page is narrowed to; a move takes only what is in it.
	// Guests: with no person, move only the confirmed files going out to folders outside this one.
	public sealed record InboxMoveBody(
		[property: JsonPropertyName("person")] string? Person,
		[property: JsonPropertyName("under")] string? Under,
		[property: JsonPropertyName("guests")] bool Guests = false,
		// The people picked on Suggestions, as one move; Groups: with the group pictures a saved choice has a folder for.
		[property: JsonPropertyName("people")] IReadOnlyList<string>? People = null,
		[property: JsonPropertyName("groups")] bool Groups = false);

	// The user looked at these files and says they are this person: they may now move out.
	public sealed record InboxConfirmBody(
		[property: JsonPropertyName("person")] string Person,
		[property: JsonPropertyName("paths")] IReadOnlyList<string> Paths);

	public sealed record InboxConfirmResult(
		[property: JsonPropertyName("confirmed")] int Confirmed);

	// Group pictures answered earlier, to be asked about again in Group pictures. Nothing moves.
	public sealed record GroupAskAgainBody(
		[property: JsonPropertyName("paths")] IReadOnlyList<string> Paths);

	public sealed record GroupAskAgainResult(
		[property: JsonPropertyName("pictures")] int Pictures,
		[property: JsonPropertyName("rules")] int Rules);

	public sealed record AutoFileLibraries(
		[property: JsonPropertyName("library_ids")] IReadOnlyList<string> LibraryIds);

	public sealed record AutoFileBody(
		[property: JsonPropertyName("enabled")] bool Enabled);

	public sealed record TeachMembershipBody(
		[property: JsonPropertyName("membership")] string? Membership);

	public sealed record TeachMembershipResult(
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("membership")] string? Membership);

	public sealed record TeachExamplesBody(
		[property: JsonPropertyName("face_ids")] IReadOnlyList<long> FaceIds,
		[property: JsonPropertyName("person_id")] long? PersonId,
		[property: JsonPropertyName("name")] string? Name);

	// One person of a file: At is where their face is in a video, 0 (start) to 1 (end).
	public sealed record FileFace(
		[property: JsonPropertyName("face_id")] long FaceId,
		[property: JsonPropertyName("face_ids")] List<long> FaceIds,
		[property: JsonPropertyName("name")] string? Name,
		[property: JsonPropertyName("at")] double? At,
		[property: JsonPropertyName("background")] bool Background,
		[property: JsonPropertyName("asked")] bool Asked,
		[property: JsonPropertyName("maybe")] FaceMaybe? Maybe = null);

	// Who the sort thinks an unnamed face is, not answered yet.
	public sealed record FaceMaybe(
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("name")] string Name);

	public sealed record FileFaceList(
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("faces")] List<FileFace> Faces,
		[property: JsonPropertyName("library_id")] string? LibraryId = null);

	public sealed record TeachExamplesResult(
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("added")] int Added);

	public sealed record TeachRemoveBody(
		[property: JsonPropertyName("face_ids")] IReadOnlyList<long> FaceIds,
		[property: JsonPropertyName("not_them")] bool NotThem = false,
		[property: JsonPropertyName("person_id")] long? PersonId = null);

	public sealed record TeachRemoveResult(
		[property: JsonPropertyName("removed")] int Removed,
		[property: JsonPropertyName("face_ids")] IReadOnlyList<long>? FaceIds = null);

	public sealed record TeachApplyPerson(
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("files")] int Files,
		[property: JsonPropertyName("examples")] int Examples);

	public sealed record TeachApplyResult(
		[property: JsonPropertyName("people")] IReadOnlyList<TeachApplyPerson> People,
		[property: JsonPropertyName("attached")] int Attached,
		[property: JsonPropertyName("pending")] int Pending,
		[property: JsonPropertyName("detached")] int Detached);

	public sealed record ForgetMissingResult(
		[property: JsonPropertyName("removed")] int Removed);

	// The ignored face and the same face in the file's other frames.
	public sealed record FaceIdsBody([property: JsonPropertyName("face_ids")] IReadOnlyList<long> FaceIds);

	// Every face that went: the ones asked for and the same faces in the file's other frames.
	public sealed record RejectFaceResult(
		[property: JsonPropertyName("face_ids")] IReadOnlyList<long> FaceIds);

	public sealed record MergeSuggestion(
		[property: JsonPropertyName("person_a")] long PersonA,
		[property: JsonPropertyName("person_b")] long PersonB,
		[property: JsonPropertyName("similarity")] double Similarity);

	// ---------------------------------------------------------------------------
	// Multi-person types (M6 remainder)
	// ---------------------------------------------------------------------------

	public sealed record PersonOption(
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("person_name")] string PersonName,
		[property: JsonPropertyName("face_count")] int FaceCount,
		[property: JsonPropertyName("sample_face_id")] long SampleFaceId);

	public sealed record MultiPersonFile(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("persons")] IReadOnlyList<PersonOption> Persons,
		[property: JsonPropertyName("current_choice")] long? CurrentChoice);

	// ---------------------------------------------------------------------------
	// Organize types (M6)
	// ---------------------------------------------------------------------------

	public sealed record PlannedMove(
		[property: JsonPropertyName("source_rel")] string SourceRel,
		[property: JsonPropertyName("dest_folder_rel")] string DestFolderRel,
		[property: JsonPropertyName("person_id")] long? PersonId,
		[property: JsonPropertyName("person_name")] string? PersonName,
		[property: JsonPropertyName("reason")] string Reason);

	public sealed record OrganizePreview(
		[property: JsonPropertyName("planned")] int Planned,
		[property: JsonPropertyName("by_person")] Dictionary<string, int> ByPerson,
		[property: JsonPropertyName("moves")] IReadOnlyList<PlannedMove> Moves,
		[property: JsonPropertyName("plan_hash")] string PlanHash,
		[property: JsonPropertyName("stayed_unrecognized")] int StayedUnrecognized);

	public sealed record OrganizeAction(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("created_at")] double CreatedAt,
		[property: JsonPropertyName("planned")] int Planned,
		[property: JsonPropertyName("handled")] int Handled,
		[property: JsonPropertyName("ok")] bool Ok,
		[property: JsonPropertyName("dry_run")] bool DryRun,
		[property: JsonPropertyName("undone")] bool Undone);

	public sealed record OrganizeUndoResult(
		[property: JsonPropertyName("ok")] bool Ok,
		[property: JsonPropertyName("handled")] int Handled,
		[property: JsonPropertyName("planned")] int Planned,
		[property: JsonPropertyName("errors")] int Errors,
		[property: JsonPropertyName("kind")] string Kind);

	// ---------------------------------------------------------------------------
	// Pending match types (M6)
	// ---------------------------------------------------------------------------

	public sealed record PendingMatch(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("face_id")] long FaceId,
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("person_name")] string PersonName,
		[property: JsonPropertyName("confidence")] double Confidence,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("abs_path")] string AbsPath,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("folded_face_ids")] List<long>? FoldedFaceIds = null);

	public sealed record PendingDecisionItem(
		[property: JsonPropertyName("pending_id")] long PendingId,
		[property: JsonPropertyName("decision")] string Decision,
		[property: JsonPropertyName("reassign_to_person_id")] long? ReassignToPersonId = null,
		[property: JsonPropertyName("face_id")] long? FaceId = null,
		[property: JsonPropertyName("person_id")] long? PersonId = null,
		[property: JsonPropertyName("reassign_to_name")] string? ReassignToName = null);

	// ---------------------------------------------------------------------------
	// Folder binding types (Phase B — respect pre-existing person/group folders)
	// ---------------------------------------------------------------------------

	public sealed record BindingSuggestion(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("folder_rel")] string FolderRel,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("file_count")] int FileCount,
		[property: JsonPropertyName("coverage")] double Coverage,
		[property: JsonPropertyName("person_ids")] IReadOnlyList<long> PersonIds,
		[property: JsonPropertyName("person_names")] IReadOnlyList<string> PersonNames,
		[property: JsonPropertyName("outlier_file_ids")] IReadOnlyList<long> OutlierFileIds,
		[property: JsonPropertyName("move_count")] int MoveCount,
		[property: JsonPropertyName("status")] string Status,
		[property: JsonPropertyName("created_at")] double CreatedAt);

	public sealed record RefreshSuggestionsResult(
		[property: JsonPropertyName("suggested")] int Suggested,
		[property: JsonPropertyName("removed_stale")] int RemovedStale);

	public sealed record OutlierFile(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("accepted")] bool Accepted,
		[property: JsonPropertyName("likely_person_name")] string? LikelyPersonName);

	public sealed record FolderBinding(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("folder_rel")] string FolderRel,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("person_ids")] IReadOnlyList<long> PersonIds,
		[property: JsonPropertyName("person_names")] IReadOnlyList<string> PersonNames,
		[property: JsonPropertyName("accepted_outlier_file_ids")] IReadOnlyList<long> AcceptedOutlierFileIds,
		[property: JsonPropertyName("outliers")] IReadOnlyList<OutlierFile> Outliers,
		[property: JsonPropertyName("created_at")] double CreatedAt);

	public sealed record MovePreviewItem(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("source_rel")] string SourceRel,
		[property: JsonPropertyName("dest_folder_rel")] string DestFolderRel,
		[property: JsonPropertyName("kind")] string Kind);

	public sealed record SuggestionMergePreview(
		[property: JsonPropertyName("suggestion_id")] long SuggestionId,
		[property: JsonPropertyName("folder_rel")] string FolderRel,
		[property: JsonPropertyName("person_names")] IReadOnlyList<string> PersonNames,
		[property: JsonPropertyName("leaf_name")] string LeafName,
		[property: JsonPropertyName("move_count")] int MoveCount,
		[property: JsonPropertyName("moves")] IReadOnlyList<MovePreviewItem> Moves,
		[property: JsonPropertyName("folder_outliers")] IReadOnlyList<OutlierFile> FolderOutliers,
		[property: JsonPropertyName("duplicate_file_ids")] IReadOnlyList<long> DuplicateFileIds);

	public sealed record ReassignItem(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("dest_folder_rel")] string DestFolderRel);

	public sealed record SuggestionMergeBody(
		[property: JsonPropertyName("dry_run")] bool? DryRun = null,
		[property: JsonPropertyName("expected_move_count")] int? ExpectedMoveCount = null,
		[property: JsonPropertyName("excluded_file_ids")] IReadOnlyList<long>? ExcludedFileIds = null,
		[property: JsonPropertyName("reassignments")] IReadOnlyList<ReassignItem>? Reassignments = null,
		[property: JsonPropertyName("confirmed_outlier_file_ids")] IReadOnlyList<long>? ConfirmedOutlierFileIds = null,
		[property: JsonPropertyName("rejected_outlier_file_ids")] IReadOnlyList<long>? RejectedOutlierFileIds = null);

	public sealed record FacesPrep(
		[property: JsonPropertyName("has_subfolders")] bool HasSubfolders,
		[property: JsonPropertyName("top_level_loose_count")] int TopLevelLooseCount,
		[property: JsonPropertyName("named_subfolder_count")] int NamedSubfolderCount,
		[property: JsonPropertyName("already_has_unsorted")] bool AlreadyHasUnsorted,
		[property: JsonPropertyName("recommend_unsorted")] bool RecommendUnsorted);

	public sealed record MaterializeCandidate(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("kind")] string Kind);

	public sealed record MaterializePreview(
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("candidates")] IReadOnlyList<MaterializeCandidate> Candidates);

	public sealed record MaterializeBody(
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("dry_run")] bool? DryRun = null,
		[property: JsonPropertyName("expected_move_count")] int? ExpectedMoveCount = null,
		[property: JsonPropertyName("excluded_file_ids")] IReadOnlyList<long>? ExcludedFileIds = null,
		[property: JsonPropertyName("reassignments")] IReadOnlyList<ReassignItem>? Reassignments = null);

	// ---------------------------------------------------------------------------
	// Small anonymous-shaped response records (client.ts inlines these as object
	// literal types; named here since C# needs a declared type)
	// ---------------------------------------------------------------------------

	public sealed record OkResult([property: JsonPropertyName("ok")] bool Ok);

	public sealed record PathResult([property: JsonPropertyName("path")] string Path);

	// Studio collage: pictures in order and how to lay them out (see core/collage.py).
	public sealed record CollageBody(
		[property: JsonPropertyName("paths")] IReadOnlyList<string> Paths,
		[property: JsonPropertyName("layout")] string Layout,
		[property: JsonPropertyName("columns")] int Columns,
		[property: JsonPropertyName("border")] double Border,
		[property: JsonPropertyName("background")] string Background,
		[property: JsonPropertyName("fill")] bool Fill,
		[property: JsonPropertyName("max_side")] int MaxSide);

	public sealed record StatusResult([property: JsonPropertyName("status")] string Status);

	public sealed record HasMediaResult(
		[property: JsonPropertyName("statuses")] Dictionary<string, bool?> Statuses,
		[property: JsonPropertyName("junk")] IReadOnlyList<string> Junk);

	public sealed record RecycleBinCheckResult(
		[property: JsonPropertyName("recycle_bin_supported")] bool RecycleBinSupported);

	public sealed record UpdatedCountResult([property: JsonPropertyName("updated")] int Updated);

	public sealed record DuplicatesConfirmResult(
		[property: JsonPropertyName("confirmed_groups")] int ConfirmedGroups,
		[property: JsonPropertyName("skipped_pending")] int SkippedPending);

	public sealed record DuplicatesResetDismissalsResult(
		[property: JsonPropertyName("cleared_dismissals")] int ClearedDismissals,
		[property: JsonPropertyName("restored_groups")] int RestoredGroups);

	public sealed record PrimaryFolderResult(
		[property: JsonPropertyName("ok")] bool Ok,
		[property: JsonPropertyName("primary_folder_path")] string? PrimaryFolderPath);

	public sealed record PrimaryLocationResult(
		[property: JsonPropertyName("ok")] bool Ok,
		[property: JsonPropertyName("primary_location")] string? PrimaryLocation);

	public sealed record DuplicateResolution(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("action")] string Action);

	public sealed record RouteChoice(
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("person_id")] long PersonId);

	public sealed record BindingsSuggestionsResult(
		[property: JsonPropertyName("provider_id")] string ProviderId,
		[property: JsonPropertyName("suggestions")] IReadOnlyList<BindingSuggestion> Suggestions);

	public sealed record BindingsListResult(
		[property: JsonPropertyName("provider_id")] string ProviderId,
		[property: JsonPropertyName("bindings")] IReadOnlyList<FolderBinding> Bindings);

	// ---------------------------------------------------------------------------
	// Request bodies (client.ts passes inline object literals; named here since
	// C# needs a declared type for each)
	// ---------------------------------------------------------------------------

	public sealed record PathBody([property: JsonPropertyName("path")] string Path);

	public sealed record NullablePathBody([property: JsonPropertyName("path")] string? Path);

	public sealed record PathsBody([property: JsonPropertyName("paths")] IReadOnlyList<string> Paths);

	public sealed record FolderBody([property: JsonPropertyName("folder")] string Folder);

	public sealed record NewFolderBody(
		[property: JsonPropertyName("parent")] string Parent,
		[property: JsonPropertyName("name")] string? Name);

	public sealed record RenameBody(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("new_name")] string NewName);

	public sealed record DeletePathsBody(
		[property: JsonPropertyName("paths")] IReadOnlyList<string> Paths,
		[property: JsonPropertyName("permanent")] bool Permanent);

	public sealed record MoveCopyBody(
		[property: JsonPropertyName("sources")] IReadOnlyList<string> Sources,
		[property: JsonPropertyName("dest")] string Dest);

	public sealed record CreateShortcutBody(
		[property: JsonPropertyName("target")] string Target,
		[property: JsonPropertyName("dest_folder")] string DestFolder,
		[property: JsonPropertyName("name")] string? Name);

	public sealed record ScanStartBody(
		[property: JsonPropertyName("type")] string Type,
		[property: JsonPropertyName("near_threshold")] double NearThreshold,
		[property: JsonPropertyName("provider_id")] string? ProviderId,
		[property: JsonPropertyName("with_duplicates")] bool WithDuplicates = false,
		[property: JsonPropertyName("watching")] bool Watching = false);

	public sealed record DuplicatesResolveBody(
		[property: JsonPropertyName("resolutions")] IReadOnlyList<DuplicateResolution> Resolutions);

	public sealed record DuplicatesExecuteBody(
		[property: JsonPropertyName("dry_run")] bool DryRun,
		[property: JsonPropertyName("expected_trash_count")] int ExpectedTrashCount,
		[property: JsonPropertyName("permanent")] bool Permanent);

	public sealed record DuplicatesExecuteJobBody(
		[property: JsonPropertyName("expected_trash_count")] int ExpectedTrashCount,
		[property: JsonPropertyName("permanent")] bool Permanent,
		[property: JsonPropertyName("file_ids")] IReadOnlyList<long> FileIds);

	public sealed record LicenseAcceptedBody(
		[property: JsonPropertyName("license_accepted")] bool LicenseAccepted);

	public sealed record OrganizeExecuteBody(
		[property: JsonPropertyName("dry_run")] bool DryRun,
		[property: JsonPropertyName("expected_planned")] int? ExpectedPlanned,
		[property: JsonPropertyName("expected_plan_hash")] string? ExpectedPlanHash,
		[property: JsonPropertyName("excluded_sources")] IReadOnlyList<string> ExcludedSources,
		[property: JsonPropertyName("mode")] string Mode,
		[property: JsonPropertyName("group_scope")] string GroupScope,
		[property: JsonPropertyName("person_id")] long? PersonId);

	public sealed record PruneDuplicateLocationsBody(
		[property: JsonPropertyName("paths")] IReadOnlyList<string> Paths,
		[property: JsonPropertyName("dry_run")] bool DryRun,
		[property: JsonPropertyName("permanent")] bool Permanent);

	public sealed record PendingDecideBody(
		[property: JsonPropertyName("decisions")] IReadOnlyList<PendingDecisionItem> Decisions);

	public sealed record RouteChoicesBody(
		[property: JsonPropertyName("choices")] IReadOnlyList<RouteChoice> Choices);

	public sealed record NameBody([property: JsonPropertyName("name")] string? Name);

	public sealed record NameRequiredBody([property: JsonPropertyName("name")] string Name);

	public sealed record PersonMergeBody(
		[property: JsonPropertyName("source_id")] long SourceId,
		[property: JsonPropertyName("target_id")] long TargetId);

	public sealed record PersonMergeDismissBody(
		[property: JsonPropertyName("person_a_id")] long PersonAId,
		[property: JsonPropertyName("person_b_id")] long PersonBId);

	public sealed record PersonIdBody([property: JsonPropertyName("person_id")] long PersonId);

	public sealed record FileIdsBody([property: JsonPropertyName("file_ids")] IReadOnlyList<long> FileIds);

	public sealed record DryRunBody([property: JsonPropertyName("dry_run")] bool DryRun);

	public sealed record GlobalLinkBody(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("local_person_id")] long LocalPersonId);

	// ---------------------------------------------------------------------------
	// People view (docs/PEOPLE_VIEW_V2_DESIGN.md): cross-library overview, pins, collections
	// ---------------------------------------------------------------------------

	public sealed record PeopleMember(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("local_person_id")] long LocalPersonId,
		[property: JsonPropertyName("sample_face_ids")] IReadOnlyList<long> SampleFaceIds);

	public sealed record PeopleDuplicate(
		[property: JsonPropertyName("entry_id")] string EntryId,
		[property: JsonPropertyName("similarity")] double Similarity);

	public sealed record PeopleEntry(
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("name")] string? Name,
		[property: JsonPropertyName("auto_label")] string AutoLabel,
		[property: JsonPropertyName("face_count")] int FaceCount,
		[property: JsonPropertyName("media_count")] int MediaCount,
		[property: JsonPropertyName("members")] IReadOnlyList<PeopleMember> Members,
		[property: JsonPropertyName("keys")] IReadOnlyList<string> Keys,
		[property: JsonPropertyName("folder_path")] string FolderPath,
		[property: JsonPropertyName("pinned")] bool Pinned,
		[property: JsonPropertyName("collection_id")] string? CollectionId,
		[property: JsonPropertyName("duplicates")] IReadOnlyList<PeopleDuplicate> Duplicates,
		// From the engine's People snapshot of the one index (docs/PEOPLE_TAB_V3_DESIGN.md); null before it.
		[property: JsonPropertyName("files")] int? Files = null,
		[property: JsonPropertyName("home_files")] int? HomeFiles = null,
		[property: JsonPropertyName("elsewhere_files")] int? ElsewhereFiles = null,
		[property: JsonPropertyName("home")] string? Home = null,
		[property: JsonPropertyName("tags")] IReadOnlyList<string>? Tags = null,
		[property: JsonPropertyName("folder_tags")] IReadOnlyList<string>? FolderTags = null,
		// What their page is opened by; when their newest file changed; faces to show them by ("{library}/{face}").
		[property: JsonPropertyName("ref")] string? Ref = null,
		[property: JsonPropertyName("last")] double Last = 0,
		[property: JsonPropertyName("faces")] IReadOnlyList<string>? Faces = null,
		// Without a name and in one file: how many other files their face turns up in. Null for everyone else.
		[property: JsonPropertyName("again")] int? Again = null);

	// POST /people-view/files: one person (part all | home | elsewhere) or several (any, or together).
	public sealed record PeopleFilesBody(
		[property: JsonPropertyName("people")] IReadOnlyList<string> People,
		[property: JsonPropertyName("part")] string Part,
		[property: JsonPropertyName("together")] bool Together);

	public sealed record PeopleExportBody(
		[property: JsonPropertyName("people")] IReadOnlyList<string> People,
		[property: JsonPropertyName("part")] string Part,
		[property: JsonPropertyName("together")] bool Together,
		[property: JsonPropertyName("to")] string To,
		// Instead of people: a folder of the Folders view, and whether everything below it.
		[property: JsonPropertyName("folder")] string? Folder = null,
		[property: JsonPropertyName("below")] bool Below = false);

	// Each folder once in Dirs; each file as [file id, folder index, name, kind, size, mtime], newest first.
	public sealed record PeopleFilesResult(
		[property: JsonPropertyName("ready")] bool Ready,
		[property: JsonPropertyName("dirs")] IReadOnlyList<string>? Dirs = null,
		[property: JsonPropertyName("files")] IReadOnlyList<IReadOnlyList<System.Text.Json.JsonElement>>? Files = null,
		[property: JsonPropertyName("reason")] string? Reason = null);

	public sealed record PeopleTagsBody([property: JsonPropertyName("tags")] IReadOnlyList<string> Tags);

	public sealed record PeopleTagsResult(
		[property: JsonPropertyName("ok")] bool Ok,
		[property: JsonPropertyName("tags")] IReadOnlyList<string>? Tags = null);

	public sealed record PeopleNode(
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("person_ids")] IReadOnlyList<string> PersonIds,
		[property: JsonPropertyName("subgroups")] IReadOnlyList<PeopleNode> Subgroups,
		[property: JsonPropertyName("total_persons")] int TotalPersons,
		[property: JsonPropertyName("pinned")] bool Pinned,
		[property: JsonPropertyName("files")] int? Files = null);

	public sealed record PeoplePin(
		[property: JsonPropertyName("key")] string Key,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("ref_id")] string? RefId,
		[property: JsonPropertyName("label")] string? Label,
		[property: JsonPropertyName("available")] bool Available);

	public sealed record PeopleCollection(
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("members")] IReadOnlyList<string> Members);

	public sealed record PeopleOverview(
		[property: JsonPropertyName("entries")] IReadOnlyList<PeopleEntry> Entries,
		[property: JsonPropertyName("tree")] IReadOnlyList<PeopleNode> Tree,
		[property: JsonPropertyName("collections")] IReadOnlyList<PeopleCollection> Collections,
		[property: JsonPropertyName("pins")] IReadOnlyList<PeoplePin> Pins,
		[property: JsonPropertyName("hidden")] IReadOnlyList<PeopleEntry>? Hidden = null,
		[property: JsonPropertyName("families")] IReadOnlyList<PeopleFamily>? Families = null);

	// A folder where people come together: it holds the own folders of two or more of them, or groups of
	// them. Homes: who is in it but in no smaller group; Total: everyone below.
	public sealed record PeopleFamily(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("parent")] string? Parent,
		[property: JsonPropertyName("homes")] IReadOnlyList<string> Homes,
		[property: JsonPropertyName("total")] int Total,
		[property: JsonPropertyName("files")] int Files,
		[property: JsonPropertyName("visitors")] IReadOnlyList<PeopleVisitor>? Visitors = null,
		[property: JsonPropertyName("loose")] IReadOnlyList<PeopleLooseFolder>? Loose = null);

	// Seen in a group's files, with a folder of their own somewhere else or none.
	public sealed record PeopleVisitor(
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("files")] int Files);

	// A folder right inside a group that is nobody's own folder; Named and Unnamed count the people seen in it.
	public sealed record PeopleLooseFolder(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("files")] int Files,
		[property: JsonPropertyName("named")] int Named,
		[property: JsonPropertyName("unnamed")] int Unnamed,
		[property: JsonPropertyName("duplicates_only")] bool DuplicatesOnly);

	// One person's page (docs/PEOPLE_TAB_V4_DESIGN.md). Faces are "{library id}/{face id}", best first; Ref is
	// what their page is opened by.
	public sealed record PersonPageBrief(
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("ref")] string Ref,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("home")] string? Home,
		[property: JsonPropertyName("faces")] IReadOnlyList<string> Faces);

	public sealed record PersonPagePerson(
		[property: JsonPropertyName("id")] string Id,
		[property: JsonPropertyName("ref")] string Ref,
		[property: JsonPropertyName("name")] string? Name,
		[property: JsonPropertyName("auto_label")] string AutoLabel,
		[property: JsonPropertyName("keys")] IReadOnlyList<string> Keys,
		[property: JsonPropertyName("thumb")] string Thumb,
		[property: JsonPropertyName("home")] string? Home,
		[property: JsonPropertyName("tags")] IReadOnlyList<string> Tags,
		[property: JsonPropertyName("folder_tags")] IReadOnlyList<string> FolderTags,
		[property: JsonPropertyName("faces")] IReadOnlyList<string> Faces,
		[property: JsonPropertyName("pinned")] bool Pinned);

	public sealed record PersonPageDir(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("above")] IReadOnlyList<string> Above,
		[property: JsonPropertyName("own")] bool Own,
		[property: JsonPropertyName("owner")] string? Owner,
		[property: JsonPropertyName("inbox")] bool Inbox);

	public sealed record PersonPageGroup(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("total")] int Total,
		[property: JsonPropertyName("people")] IReadOnlyList<string> People);

	public sealed record PersonPageRelation(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("total")] int Total,
		[property: JsonPropertyName("people")] IReadOnlyList<string> People,
		[property: JsonPropertyName("groups")] IReadOnlyList<PersonPageGroup> Groups);

	// Files as [file id, folder index, name, kind, size, mtime, [index into People of everyone else in it]].
	public sealed record PersonPageResult(
		[property: JsonPropertyName("ready")] bool Ready,
		[property: JsonPropertyName("reason")] string? Reason = null,
		[property: JsonPropertyName("person")] PersonPagePerson? Person = null,
		[property: JsonPropertyName("dirs")] IReadOnlyList<PersonPageDir>? Dirs = null,
		[property: JsonPropertyName("files")] IReadOnlyList<IReadOnlyList<System.Text.Json.JsonElement>>? Files = null,
		[property: JsonPropertyName("people")] IReadOnlyList<PersonPageBrief>? People = null,
		[property: JsonPropertyName("with")] IReadOnlyList<IReadOnlyList<int>>? With = null,
		[property: JsonPropertyName("relations")] IReadOnlyList<PersonPageRelation>? Relations = null,
		[property: JsonPropertyName("briefs")] Dictionary<string, PersonPageBrief>? Briefs = null);

	public sealed record PersonPlaceFolder(
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("path")] string Path);

	// Pictures of exactly these people: Rule is the folder they go to, "stay", or null (asked each time).
	public sealed record PersonPlaceGroup(
		[property: JsonPropertyName("key")] string Key,
		[property: JsonPropertyName("names")] IReadOnlyList<string> Names,
		[property: JsonPropertyName("files")] IReadOnlyList<long> Files,
		[property: JsonPropertyName("waiting")] int Waiting,
		[property: JsonPropertyName("rule")] string? Rule,
		[property: JsonPropertyName("folders")] IReadOnlyList<PersonPlaceFolder> Folders,
		[property: JsonPropertyName("suggested")] string? Suggested,
		// The folder picked while still asked each time; folders their groups keep such pictures in; their group's folder.
		[property: JsonPropertyName("picked")] string? Picked = null,
		[property: JsonPropertyName("shared")] IReadOnlyList<SharedFolder>? Shared = null,
		[property: JsonPropertyName("group_dir")] string? GroupDir = null);

	public sealed record SharedFolder(
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("group")] string Group);

	public sealed record PeopleGroupFoldersBody(
		[property: JsonPropertyName("group")] string Group,
		[property: JsonPropertyName("add")] string? Add = null,
		[property: JsonPropertyName("remove")] string? Remove = null);

	public sealed record PeopleGroupFoldersResult(
		[property: JsonPropertyName("folders")] IReadOnlyList<string> Folders);

	public sealed record PersonPlacesResult(
		[property: JsonPropertyName("ready")] bool Ready,
		[property: JsonPropertyName("why")] Dictionary<string, string>? Why = null,
		[property: JsonPropertyName("groups")] IReadOnlyList<PersonPlaceGroup>? Groups = null);

	// A face on that page. Ids: every frame of a video it was found in; Near: the example it is closest to.
	public sealed record PersonFaceItem(
		[property: JsonPropertyName("face_id")] long FaceId,
		[property: JsonPropertyName("library_id")] string? LibraryId,
		[property: JsonPropertyName("file_id")] long FileId,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("frame_no")] int? FrameNo = null,
		[property: JsonPropertyName("ids")] IReadOnlyList<long>? Ids = null,
		[property: JsonPropertyName("learn")] bool Learn = true,
		[property: JsonPropertyName("decides")] int Decides = 0,
		[property: JsonPropertyName("odd")] bool Odd = false,
		[property: JsonPropertyName("score")] double? Score = null,
		[property: JsonPropertyName("near")] long? Near = null,
		[property: JsonPropertyName("like_refused")] bool LikeRefused = false,
		[property: JsonPropertyName("sure")] bool Sure = false,
		[property: JsonPropertyName("same_file")] bool SameFile = false,
		[property: JsonPropertyName("path")] string? Path = null,
		[property: JsonPropertyName("at")] double? At = null);

	public sealed record PersonFacesResult(
		[property: JsonPropertyName("ready")] bool Ready,
		[property: JsonPropertyName("examples")] IReadOnlyList<PersonFaceItem>? Examples = null,
		[property: JsonPropertyName("filed")] IReadOnlyList<PersonFaceItem>? Filed = null,
		[property: JsonPropertyName("questions")] IReadOnlyList<PersonFaceItem>? Questions = null,
		[property: JsonPropertyName("refused")] int Refused = 0,
		[property: JsonPropertyName("looks")] int Looks = 0,
		[property: JsonPropertyName("bar")] double? Bar = null,
		[property: JsonPropertyName("unsure")] int Unsure = 0);

	public sealed record PeopleInsight(
		[property: JsonPropertyName("examples")] int Examples,
		[property: JsonPropertyName("left_out")] int LeftOut,
		[property: JsonPropertyName("filed")] int Filed,
		[property: JsonPropertyName("questions")] int Questions,
		[property: JsonPropertyName("looks")] int Looks);

	public sealed record PeopleInsightsResult(
		[property: JsonPropertyName("ready")] bool Ready,
		[property: JsonPropertyName("people")] Dictionary<string, PeopleInsight>? People = null);

	// Say: yes, no, someone (with Name), learn, leave_out.
	public sealed record PersonAnswerBody(
		[property: JsonPropertyName("person")] string Person,
		[property: JsonPropertyName("say")] string Say,
		[property: JsonPropertyName("faces")] IReadOnlyList<long> Faces,
		[property: JsonPropertyName("files")] IReadOnlyList<long> Files,
		[property: JsonPropertyName("name")] string? Name = null);

	public sealed record PersonAnswerResult(
		[property: JsonPropertyName("changed")] int Changed,
		[property: JsonPropertyName("job")] JobSnapshot? Job = null,
		[property: JsonPropertyName("undo")] string? Undo = null);

	public sealed record PersonAnswerUndoBody(
		[property: JsonPropertyName("person")] string Person,
		[property: JsonPropertyName("undo")] string Undo);

	public sealed record PersonRecheckBody(
		[property: JsonPropertyName("person")] string Person,
		[property: JsonPropertyName("more")] bool More);

	public sealed record PersonHomeBody(
		[property: JsonPropertyName("person")] string Person,
		[property: JsonPropertyName("path")] string? Path,
		[property: JsonPropertyName("create")] bool Create);

	public sealed record PersonFilesMoveBody(
		[property: JsonPropertyName("person")] string Person,
		[property: JsonPropertyName("files")] IReadOnlyList<long> Files,
		[property: JsonPropertyName("to")] string? To,
		[property: JsonPropertyName("create")] bool Create,
		[property: JsonPropertyName("expected_plan_hash")] string? ExpectedPlanHash = null);

	public sealed record PersonFilesMovePlan(
		[property: JsonPropertyName("dest")] string Dest,
		[property: JsonPropertyName("moves")] int Moves,
		[property: JsonPropertyName("already_there")] int AlreadyThere,
		[property: JsonPropertyName("group")] int Group,
		[property: JsonPropertyName("with")] IReadOnlyList<string> With,
		[property: JsonPropertyName("leaving")] Dictionary<string, int> Leaving,
		[property: JsonPropertyName("missing")] int Missing,
		[property: JsonPropertyName("plan_hash")] string PlanHash);

	public sealed record PeopleGroupRuleBody(
		[property: JsonPropertyName("names")] IReadOnlyList<string> Names,
		[property: JsonPropertyName("to")] string? To,
		[property: JsonPropertyName("ask")] bool Ask);

	public sealed record PeopleFilesExportBody(
		[property: JsonPropertyName("files")] IReadOnlyList<long> Files,
		[property: JsonPropertyName("to")] string To);

	public sealed record PeoplePinBody([property: JsonPropertyName("key")] string Key);

	public sealed record PeopleVerifyResult([property: JsonPropertyName("unusable")] IReadOnlyList<string> Unusable);

	public sealed record PeopleKeysBody([property: JsonPropertyName("keys")] IReadOnlyList<string> Keys);

	public sealed record PeopleNamesBody(
		[property: JsonPropertyName("keep")] string Keep,
		[property: JsonPropertyName("drop")] string Drop);

	public sealed record PeopleMergeBody(
		[property: JsonPropertyName("source_keys")] IReadOnlyList<string> SourceKeys,
		[property: JsonPropertyName("target_keys")] IReadOnlyList<string> TargetKeys);

	public sealed record PeopleCollectionNameBody([property: JsonPropertyName("name")] string Name);

	// Inbox (docs/WATCHDOG_PLAN.md §8): everything the watched folders picked up.
	public sealed record Inbox(
		[property: JsonPropertyName("watching")] InboxWatching Watching,
		[property: JsonPropertyName("filed")] IReadOnlyList<InboxFiled> Filed,
		[property: JsonPropertyName("unknown_groups")] IReadOnlyList<InboxUnknownGroup> UnknownGroups,
		[property: JsonPropertyName("copies")] IReadOnlyList<InboxCopy> Copies,
		[property: JsonPropertyName("group_pictures")] IReadOnlyList<InboxGroupPictures> GroupPictures,
		[property: JsonPropertyName("needs_home")] IReadOnlyList<InboxNeedsHome> NeedsHome);

	public sealed record InboxWatching(
		[property: JsonPropertyName("count")] int Count,
		[property: JsonPropertyName("names")] IReadOnlyList<string> Names);

	public sealed record InboxFiled(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("person_names")] IReadOnlyList<string> PersonNames,
		[property: JsonPropertyName("dest_folder")] string DestFolder,
		[property: JsonPropertyName("count")] int Count,
		[property: JsonPropertyName("sample_paths")] IReadOnlyList<string> SamplePaths,
		[property: JsonPropertyName("at")] double At,
		[property: JsonPropertyName("can_undo")] bool CanUndo);

	// path: the face's picture, given by GET /v1/suggestions ("" when its folder can't be read now).
	public sealed record InboxFaceRef(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("face_id")] long FaceId,
		[property: JsonPropertyName("path")] string Path = "");

	public sealed record InboxUnknownGroup(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("file_count")] int FileCount,
		[property: JsonPropertyName("faces")] IReadOnlyList<InboxFaceRef> Faces,
		[property: JsonPropertyName("at")] double At);

	public sealed record InboxCopy(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("other_path")] string OtherPath,
		[property: JsonPropertyName("other_library_id")] string? OtherLibraryId,
		[property: JsonPropertyName("other_folder")] string OtherFolder,
		[property: JsonPropertyName("at")] double At);

	public sealed record InboxGroupPictures(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("count")] int Count);

	// A named person whose new pictures arrived but who has no home folder yet (one per name).
	public sealed record InboxNeedsHome(
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("count")] int Count);

	public sealed record InboxNameBody([property: JsonPropertyName("name")] string Name);

	// GET /v1/suggestions: the inbox with every picture's path, plus each folder's duplicate flags
	// and its questions about arrived pictures, in one read. unreachable: folders that couldn't be read;
	// still_reading: folders shown from their last read because this one hadn't finished.
	public sealed record SuggestionsData(
		[property: JsonPropertyName("watching")] InboxWatching Watching,
		[property: JsonPropertyName("filed")] IReadOnlyList<InboxFiled> Filed,
		[property: JsonPropertyName("unknown_groups")] IReadOnlyList<InboxUnknownGroup> UnknownGroups,
		[property: JsonPropertyName("copies")] IReadOnlyList<InboxCopy> Copies,
		[property: JsonPropertyName("group_pictures")] IReadOnlyList<InboxGroupPictures> GroupPictures,
		[property: JsonPropertyName("needs_home")] IReadOnlyList<InboxNeedsHome> NeedsHome,
		[property: JsonPropertyName("duplicate_flags")] IReadOnlyList<SuggestionFlag> DuplicateFlags,
		[property: JsonPropertyName("pending")] IReadOnlyList<SuggestionQuestion> Pending,
		[property: JsonPropertyName("unreachable")] int Unreachable,
		[property: JsonPropertyName("still_reading")] int StillReading = 0,
		[property: JsonPropertyName("misplaced")] IReadOnlyList<SuggestionMisplaced>? Misplaced = null,
		[property: JsonPropertyName("maybe_same")] IReadOnlyList<SuggestionMaybeSame>? MaybeSame = null,
		[property: JsonPropertyName("to_do")] IReadOnlyList<SuggestionToDo>? ToDo = null);

	// GET /v1/notices (api/routes/notices.py): the Suggestions page. One entry per thing that still
	// waits in a folder, counted again on every read from what Who's who and Duplicates show, so it
	// goes away by itself once that page has nothing left. kind: person (ready, check, other,
	// confirm: Who's who's sections for that person), review ("Needs your check"), groups (Group
	// pictures) or duplicates. sample_paths: a few of its files on disk, for pictures.
	public sealed record Notice(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("kind")] string Kind,
		[property: JsonPropertyName("key")] string Key,
		[property: JsonPropertyName("count")] int Count,
		[property: JsonPropertyName("sample_paths")] IReadOnlyList<string> SamplePaths,
		[property: JsonPropertyName("person_id")] long? PersonId = null,
		[property: JsonPropertyName("name")] string? Name = null,
		[property: JsonPropertyName("ready")] int Ready = 0,
		[property: JsonPropertyName("check")] int Check = 0,
		[property: JsonPropertyName("other")] int Other = 0,
		[property: JsonPropertyName("confirm")] int Confirm = 0,
		// person: their own folder; misplaced: the folder the pictures are in.
		[property: JsonPropertyName("folder")] string? Folder = null,
		// person: that folder is outside this one.
		[property: JsonPropertyName("leaving")] bool Leaving = false,
		// duplicates: sets with a copy in another folder, and the page's two lists.
		[property: JsonPropertyName("elsewhere")] int Elsewhere = 0,
		[property: JsonPropertyName("exact")] NoticeCopies? Exact = null,
		[property: JsonPropertyName("lookalike")] NoticeCopies? Lookalike = null,
		// groups: the pictures by who is in them.
		[property: JsonPropertyName("sets")] IReadOnlyList<NoticeGroupSet>? Sets = null);

	// First: the id of the set the Duplicates page starts on. Bytes: what removing the extra files frees.
	public sealed record NoticeCopies(
		[property: JsonPropertyName("sets")] int Sets,
		[property: JsonPropertyName("files")] int Files,
		[property: JsonPropertyName("bytes")] long Bytes,
		[property: JsonPropertyName("first")] long First,
		[property: JsonPropertyName("sample_paths")] IReadOnlyList<string> SamplePaths);

	public sealed record NoticeGroupSet(
		[property: JsonPropertyName("names")] IReadOnlyList<string> Names,
		[property: JsonPropertyName("count")] int Count,
		[property: JsonPropertyName("sample_paths")] IReadOnlyList<string> SamplePaths);

	// A folder with something waiting, and the numbers its entries can't be added up to.
	public sealed record NoticeFolder(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("ready_files")] int ReadyFiles,
		[property: JsonPropertyName("groups_ready")] int GroupsReady,
		[property: JsonPropertyName("groups_ready_sample")] IReadOnlyList<string> GroupsReadySample,
		[property: JsonPropertyName("face_files")] int FaceFiles);

	public sealed record NoticesData(
		[property: JsonPropertyName("entries")] IReadOnlyList<Notice> Entries,
		[property: JsonPropertyName("unreachable")] int Unreachable,
		[property: JsonPropertyName("still_reading")] int StillReading,
		[property: JsonPropertyName("folders")] IReadOnlyList<NoticeFolder>? Folders = null);

	// A folder that still has work in it (core/to_do.py): files Move takes, files waiting for an
	// answer, and, on a registered folder's own line, duplicate sets still waiting. under: the
	// folder inside the registered one ("" for itself); path: the folder on disk.
	public sealed record SuggestionToDo(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("under")] string Under,
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("to_move")] int ToMove,
		[property: JsonPropertyName("to_check")] int ToCheck,
		[property: JsonPropertyName("duplicates")] int Duplicates);

	// Two "Someone new" groups whose faces look alike: maybe one person (core/unknown_faces.maybe_same).
	public sealed record SuggestionMaybeSame(
		[property: JsonPropertyName("a")] long A,
		[property: JsonPropertyName("b")] long B,
		[property: JsonPropertyName("similarity")] double Similarity);

	public sealed record InboxMergeGroupsBody([property: JsonPropertyName("others")] IReadOnlyList<long> Others);

	public sealed record InboxApartBody([property: JsonPropertyName("other")] long Other);

	// A new file in one person's folder that shows only other people (core/misplaced.py).
	// move_to: the one folder it can go to, or null when its people have no single home folder.
	public sealed record SuggestionMisplaced(
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("owner_name")] string OwnerName,
		[property: JsonPropertyName("owner_folder")] string OwnerFolder,
		[property: JsonPropertyName("names")] IReadOnlyList<string> Names,
		[property: JsonPropertyName("move_to")] string? MoveTo,
		[property: JsonPropertyName("at")] double At);

	// GET /v1/people/ready-everywhere: each person with pictures ready to move into their folder,
	// and in which folders (api/routes/ready_everywhere.py). still_reading: folders not read in time.
	public sealed record ReadyEverywhere(
		[property: JsonPropertyName("people")] IReadOnlyList<ReadyPerson> People,
		[property: JsonPropertyName("unreachable")] int Unreachable = 0,
		[property: JsonPropertyName("still_reading")] int StillReading = 0);

	public sealed record ReadyPerson(
		[property: JsonPropertyName("name")] string Name,
		[property: JsonPropertyName("folder")] string? Folder,
		[property: JsonPropertyName("ready")] int Ready,
		[property: JsonPropertyName("folders")] IReadOnlyList<ReadyFolder> Folders);

	public sealed record ReadyFolder(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("ready")] int Ready);

	// POST /v1/people/move-everywhere: one person's ready pictures from the folders the user saw.
	public sealed record MoveEverywhereBody(
		[property: JsonPropertyName("person")] string Person,
		[property: JsonPropertyName("library_ids")] IReadOnlyList<string>? LibraryIds);

	public sealed record SuggestionFlag(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("path")] string Path,
		[property: JsonPropertyName("match_path")] string MatchPath,
		[property: JsonPropertyName("match_type")] string MatchType,
		[property: JsonPropertyName("flagged_at")] double FlaggedAt);

	public sealed record SuggestionQuestion(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("library_name")] string LibraryName,
		[property: JsonPropertyName("id")] long Id,
		[property: JsonPropertyName("face_id")] long FaceId,
		[property: JsonPropertyName("person_id")] long PersonId,
		[property: JsonPropertyName("person_name")] string PersonName,
		[property: JsonPropertyName("confidence")] double Confidence,
		[property: JsonPropertyName("abs_path")] string AbsPath,
		[property: JsonPropertyName("kind")] string Kind);

	public sealed record InboxCopyIdsBody(
		[property: JsonPropertyName("ids")] IReadOnlyList<long> Ids,
		[property: JsonPropertyName("permanent")] bool Permanent,
		[property: JsonPropertyName("side")] string Side = "new",
		// The folder whose page asked: the job is listed under it.
		[property: JsonPropertyName("library_id")] string LibraryId = "");

	public sealed record InboxPathBody([property: JsonPropertyName("path")] string Path);

	public sealed record InboxActionResult(
		[property: JsonPropertyName("status")] string Status,
		[property: JsonPropertyName("job_id")] string? JobId = null,
		[property: JsonPropertyName("detail")] string? Detail = null);

	public sealed record OneIndexState(
		[property: JsonPropertyName("switched")] bool Switched,
		[property: JsonPropertyName("sqlite")] string Sqlite,
		[property: JsonPropertyName("sqlite_ok")] bool SqliteOk,
		[property: JsonPropertyName("to_settle")] int ToSettle);

	public sealed record SettlePicture(
		[property: JsonPropertyName("library_id")] string LibraryId,
		[property: JsonPropertyName("face_id")] int FaceId,
		string Path,
		bool Video,
		double? At);

	public sealed record SettlePerson(int Id, string Name, List<SettlePicture> Faces);

	public sealed record SettleItem(int Id, string Kind, string Detail, List<SettlePerson> Persons, SettlePicture? Picture, List<string> Answers);

	public sealed record SettleList(List<SettleItem> Items);

	public sealed record SettleAnswer([property: JsonPropertyName("answer")] string Answer);
}
