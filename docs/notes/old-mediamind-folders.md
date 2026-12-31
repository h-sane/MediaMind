# Old .mediamind folders

Nothing runs from a folder's own `.mediamind` any more (ADR-0004); `mediamind folder tidy [--apply]` (`core/tidy.py`) copies the old move records it still holds into app data, rewrites the paths `organize_actions` and `global_move_actions` store for them, deletes the old thumbnail cache and removes the emptied folders. A folder with anything else in it (for example the CLI duplicate quarantine) is left alone. The scanner, watcher and path guard keep ignoring `.mediamind`.
