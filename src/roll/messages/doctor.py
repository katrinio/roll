from __future__ import annotations


class Doctor:
    # status
    OK = "OK"
    ERROR_PREFIX = "ERROR:"
    WARN_PREFIX = "WARN:"
    INFO_PREFIX = "INFO:"

    # global config
    NO_ARCHIVES = "No archives."
    GLOBAL_CONFIG_MISSING = "Missing global config:"
    GLOBAL_CONFIG_INVALID = "Invalid global config:"
    LANGUAGE_NOT_EXPLICIT = "Language not set explicitly; using EN."
    LANGUAGE_INVALID = "Invalid global config language:"
    GLOBAL_CONFIG_DUPLICATE_ARCHIVES = "Duplicate archives in global config:"
    ARCHIVE_NOT_DIRECTORY = "Archive is not a directory:"

    # archive
    ARCHIVE_MISSING = "Archive not found:"
    DB_UNUSABLE = "Archive database cannot be read:"

    # rolls and folders
    MOVE_UNFINISHED = "Unfinished folder move, run rl doctor --fix:"
    FOLDER_MISSING = "Linked scans folder is missing:"
    FOLDER_UNLINKED = "Folder not linked to any roll:"
    ROLL_LOADED_AT_MISMATCH = "Folder not named after loaded_at, run rl normalize:"
    TEMP_LEFTOVER = "Temporary data of an interrupted operation:"
    ROLLS_WITHOUT_FOLDER = "Rolls without scans folder:"
    LEGACY_FILES = "Old roll.toml files, kept and no longer read:"
    MOVE_UNRESOLVED = "Folder move needs a person:"

    # filesystem hygiene
    SUSPICIOUS_YEAR = "Suspicious year name:"
    SUSPICIOUS_ROLL = "Suspicious folder name:"
