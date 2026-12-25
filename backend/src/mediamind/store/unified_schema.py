"""Schema of the one app-wide index (docs/ONE_INDEX_BLUEPRINT.md)."""

SCHEMA = """
CREATE TABLE volumes (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, root TEXT NOT NULL);
CREATE TABLE folders (
    id TEXT PRIMARY KEY,                 -- the library id
    volume_id INTEGER NOT NULL REFERENCES volumes(id),
    path TEXT NOT NULL,                  -- from the volume root
    name TEXT NOT NULL, watched INTEGER NOT NULL, watch_faces INTEGER NOT NULL, role TEXT
);
CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    volume_id INTEGER NOT NULL REFERENCES volumes(id),
    path TEXT NOT NULL, path_key TEXT NOT NULL,
    kind TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL,
    content_hash TEXT, decoded_ok INTEGER, phash TEXT, full_hash TEXT, width INTEGER, height INTEGER,
    UNIQUE (volume_id, path_key)
);
CREATE INDEX idx_files_hash ON files(content_hash);
CREATE TABLE persons (
    id INTEGER PRIMARY KEY, auto_label TEXT NOT NULL, name TEXT, provider_id TEXT NOT NULL,
    centroid BLOB
);
CREATE TABLE person_folders (
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    membership TEXT,
    primary_folder_path TEXT,             -- relative to this folder
    PRIMARY KEY (person_id, folder_id)
);
CREATE TABLE faces (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    provider_id TEXT NOT NULL, frame_no INTEGER NOT NULL DEFAULT 0,
    bbox_x1 REAL NOT NULL, bbox_y1 REAL NOT NULL, bbox_x2 REAL NOT NULL, bbox_y2 REAL NOT NULL,
    embedding BLOB NOT NULL,
    person_id INTEGER REFERENCES persons(id) ON DELETE SET NULL,
    confidence REAL NOT NULL DEFAULT 1.0
);
CREATE INDEX idx_faces_file ON faces(file_id);
CREATE INDEX idx_faces_person ON faces(person_id);
CREATE INDEX idx_faces_tiles ON faces(provider_id, person_id, file_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2);
CREATE TABLE face_assignments (
    id INTEGER PRIMARY KEY, content_hash TEXT NOT NULL, provider_id TEXT NOT NULL,
    bbox_x1 REAL NOT NULL, bbox_y1 REAL NOT NULL, bbox_x2 REAL NOT NULL, bbox_y2 REAL NOT NULL,
    frame_no INTEGER,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    source TEXT NOT NULL, created_at REAL NOT NULL,
    learn INTEGER NOT NULL DEFAULT 1     -- 0: named by the user, not to be used as an example
);
CREATE INDEX idx_face_assignments_key ON face_assignments(content_hash, provider_id);
CREATE TABLE rejected_matches (
    id INTEGER PRIMARY KEY, content_hash TEXT NOT NULL, provider_id TEXT NOT NULL,
    bbox_x1 REAL NOT NULL, bbox_y1 REAL NOT NULL, bbox_x2 REAL NOT NULL, bbox_y2 REAL NOT NULL,
    frame_no INTEGER,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    created_at REAL NOT NULL
);
CREATE INDEX idx_rejected_matches_key ON rejected_matches(content_hash, provider_id);
CREATE INDEX idx_face_assignments_person ON face_assignments(person_id);
CREATE INDEX idx_rejected_matches_person ON rejected_matches(person_id);
CREATE INDEX idx_person_folders_folder ON person_folders(folder_id, person_id);
CREATE TABLE rejected_face_regions (
    id INTEGER PRIMARY KEY, content_hash TEXT NOT NULL, provider_id TEXT NOT NULL,
    bbox_x1 REAL NOT NULL, bbox_y1 REAL NOT NULL, bbox_x2 REAL NOT NULL, bbox_y2 REAL NOT NULL,
    frame_no INTEGER, created_at REAL NOT NULL
);
CREATE TABLE ignored_files (content_hash TEXT PRIMARY KEY, ignored_at REAL NOT NULL);
CREATE TABLE rejected_person_files (
    content_hash TEXT NOT NULL, provider_id TEXT NOT NULL,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    PRIMARY KEY (content_hash, provider_id, person_id)
);
CREATE TABLE manual_tags (
    volume_id INTEGER NOT NULL REFERENCES volumes(id), path TEXT NOT NULL, path_key TEXT NOT NULL,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE, tagged_at REAL NOT NULL,
    PRIMARY KEY (volume_id, path_key, person_id)
);
CREATE TABLE no_face_kept (
    volume_id INTEGER NOT NULL REFERENCES volumes(id), path TEXT NOT NULL, path_key TEXT NOT NULL,
    kept_at REAL NOT NULL,
    PRIMARY KEY (volume_id, path_key)
);
CREATE TABLE dismissed_merge_suggestions (
    person_a_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    person_b_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    PRIMARY KEY (person_a_id, person_b_id)
);
CREATE TABLE migration_conflicts (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, detail TEXT NOT NULL,
                                  data TEXT NOT NULL DEFAULT '{}');
CREATE TABLE id_map (
    library_id TEXT NOT NULL, kind TEXT NOT NULL, old_id INTEGER NOT NULL, new_id INTEGER NOT NULL,
    PRIMARY KEY (library_id, kind, old_id)
);

-- A folder's own records: today's columns plus the folder they belong to.
CREATE TABLE embeddings (
    id INTEGER PRIMARY KEY, content_hash TEXT NOT NULL, provider_id TEXT NOT NULL, vector BLOB NOT NULL,
    dim INTEGER NOT NULL, frame_no REAL, bbox_x1 REAL, bbox_y1 REAL, bbox_x2 REAL, bbox_y2 REAL,
    folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE INDEX idx_embeddings_key ON embeddings(content_hash, provider_id, folder_id);
CREATE TABLE scans (
    id TEXT NOT NULL, type TEXT NOT NULL, state TEXT NOT NULL, params TEXT, started_at REAL,
    finished_at REAL, summary TEXT, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    PRIMARY KEY (folder_id, id)
);
CREATE TABLE duplicate_groups (
    id INTEGER PRIMARY KEY, scan_id TEXT NOT NULL, match TEXT NOT NULL, ignored_at REAL, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (folder_id, scan_id) REFERENCES scans(folder_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_dup_groups_scan ON duplicate_groups(folder_id, scan_id);
CREATE TABLE duplicate_members (
    id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES duplicate_groups(id) ON DELETE CASCADE,
    path TEXT NOT NULL, size INTEGER, mtime REAL, kind TEXT, width INTEGER, height INTEGER,
    suggested_keep INTEGER NOT NULL DEFAULT 0, resolution TEXT, content_hash TEXT, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE INDEX idx_dup_members_group ON duplicate_members(group_id);
CREATE TABLE dedupe_dismissals (
    id INTEGER PRIMARY KEY, signature TEXT NOT NULL, match TEXT NOT NULL, file_count INTEGER NOT NULL,
    dismissed_at REAL NOT NULL, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    UNIQUE (folder_id, signature)
);
CREATE TABLE duplicate_flags (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL, match_path TEXT NOT NULL, match_type TEXT NOT NULL,
    content_hash TEXT, flagged_at REAL NOT NULL, dismissed INTEGER NOT NULL DEFAULT 0, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    UNIQUE (folder_id, path, match_path)
);
CREATE TABLE organize_actions (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, created_at REAL NOT NULL, manifest_path TEXT NOT NULL,
    planned INTEGER NOT NULL, handled INTEGER NOT NULL, ok INTEGER NOT NULL,
    dry_run INTEGER NOT NULL DEFAULT 0, undone INTEGER NOT NULL DEFAULT 0, undo_data TEXT, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE TABLE manifest_entries (
    id INTEGER PRIMARY KEY, action_id INTEGER NOT NULL REFERENCES organize_actions(id) ON DELETE CASCADE,
    source TEXT NOT NULL, action TEXT NOT NULL, destination TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '', folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE INDEX idx_manifest_action ON manifest_entries(action_id);
CREATE TABLE unprocessed_files (
    path TEXT NOT NULL, kind TEXT NOT NULL, size INTEGER NOT NULL, reason TEXT NOT NULL,
    message TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 1, last_scan_id TEXT, failed_at REAL NOT NULL, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    PRIMARY KEY (folder_id, path)
);
CREATE TABLE watch_arrivals (
    path TEXT NOT NULL, arrived_at REAL NOT NULL, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    PRIMARY KEY (folder_id, path)
);
CREATE TABLE video_signatures (
    path TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, signature TEXT NOT NULL, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    tails TEXT,
    PRIMARY KEY (folder_id, path)
);
CREATE TABLE pending_matches (
    id INTEGER PRIMARY KEY, face_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    confidence REAL NOT NULL, decision TEXT, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE INDEX idx_pending_face ON pending_matches(face_id);
CREATE TABLE route_choices (
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE, decided_at REAL NOT NULL, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    PRIMARY KEY (folder_id, file_id)
);
CREATE TABLE folder_bindings (
    id INTEGER PRIMARY KEY, folder_rel TEXT NOT NULL, kind TEXT NOT NULL, provider_id TEXT NOT NULL,
    accepted_outlier_file_ids TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    UNIQUE (folder_id, folder_rel)
);
CREATE TABLE folder_binding_members (
    id INTEGER PRIMARY KEY, binding_id INTEGER NOT NULL REFERENCES folder_bindings(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    UNIQUE (folder_id, person_id)
);
CREATE TABLE binding_suggestions (
    id INTEGER PRIMARY KEY, folder_rel TEXT NOT NULL, kind TEXT NOT NULL, provider_id TEXT NOT NULL,
    file_count INTEGER NOT NULL, coverage REAL NOT NULL, person_ids TEXT NOT NULL,
    outlier_file_ids TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL, folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE ON UPDATE CASCADE,
    UNIQUE (folder_id, folder_rel, provider_id)
);
"""
