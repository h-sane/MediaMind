"""Schema of the one app-wide index (docs/ONE_INDEX_BLUEPRINT.md). Nothing reads it yet."""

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
    content_hash TEXT, decoded_ok INTEGER, phash TEXT,
    UNIQUE (volume_id, path_key)
);
CREATE INDEX idx_files_hash ON files(content_hash);
CREATE TABLE persons (
    id INTEGER PRIMARY KEY, auto_label TEXT NOT NULL, name TEXT, provider_id TEXT NOT NULL,
    centroid BLOB
);
CREATE TABLE person_folders (
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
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
CREATE TABLE face_assignments (
    id INTEGER PRIMARY KEY, content_hash TEXT NOT NULL, provider_id TEXT NOT NULL,
    bbox_x1 REAL NOT NULL, bbox_y1 REAL NOT NULL, bbox_x2 REAL NOT NULL, bbox_y2 REAL NOT NULL,
    frame_no INTEGER,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    source TEXT NOT NULL, created_at REAL NOT NULL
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
CREATE TABLE rejected_face_regions (
    id INTEGER PRIMARY KEY, content_hash TEXT NOT NULL, provider_id TEXT NOT NULL,
    bbox_x1 REAL NOT NULL, bbox_y1 REAL NOT NULL, bbox_x2 REAL NOT NULL, bbox_y2 REAL NOT NULL,
    frame_no INTEGER, created_at REAL NOT NULL
);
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
CREATE TABLE migration_conflicts (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE id_map (
    library_id TEXT NOT NULL, kind TEXT NOT NULL, old_id INTEGER NOT NULL, new_id INTEGER NOT NULL,
    PRIMARY KEY (library_id, kind, old_id)
);
"""
