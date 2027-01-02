from roll.messages.cli import Message


class Storage:
    DB_MISSING = Message(
        "storage.db_missing",
        "База архива не найдена: {path}",
        "Archive database not found: {path}",
    )
    FILM_NAME_INVALID = Message(
        "storage.film_name_invalid",
        "Название плёнки не может содержать «·».",
        "A film name cannot contain “·”.",
    )
    LENS_NAME_INVALID = Message(
        "storage.lens_name_invalid",
        "Название объектива не может содержать «·».",
        "A lens name cannot contain “·”.",
    )
    EQUIPMENT_EXISTS = Message(
        "storage.equipment_exists",
        "{value} уже есть.",
        "{value} already exists.",
    )
    EQUIPMENT_USED = Message(
        "storage.equipment_used",
        "{value} нельзя удалить. Роллов с этим снаряжением: {count}.",
        "{value} cannot be deleted. Rolls that use it: {count}.",
    )
    CAMERA_FIXED = Message(
        "storage.camera_fixed",
        "У {camera} несъёмный объектив.",
        "{camera} has a fixed lens.",
    )
    CAMERA_SELF = Message(
        "storage.camera_self",
        "Выберите другую камеру.",
        "Choose another camera.",
    )
    ADAPTER_SAME_MOUNT = Message(
        "storage.adapter_same_mount",
        "У переходника должны быть два разных байонета.",
        "An adapter needs two different mounts.",
    )
    MOUNT_MERGE_ADAPTER = Message(
        "storage.mount_merge_adapter",
        "Нельзя объединить {source} и {target}: у переходника оба байонета стали бы одинаковыми.",
        "{source} and {target} cannot be merged: an adapter would get the same mount on both sides.",
    )
    FILM_ISO_INVALID = Message(
        "storage.film_iso_invalid",
        "ISO — целое число больше нуля или диапазон от меньшего к большему: 200 или 100–400.",
        "ISO must be a whole number above zero or a range from low to high, such as 200 or 100–400.",
    )
    EXPOSURE_INVALID = Message(
        "storage.exposure_invalid",
        "Экспоиндекс (EI) должен быть целым числом больше нуля. Его можно не указывать.",
        "Exposure index (EI) must be a whole number above zero. It can be left empty.",
    )
    FILM_FORMAT_INVALID = Message(
        "storage.film_format_invalid",
        "Формат должен быть одним из: {formats}.",
        "Format must be one of: {formats}.",
    )
    FILM_DETAILS_REQUIRED = Message(
        "storage.film_details_required",
        "«{film}» — новая плёнка. Укажите её ISO и формат.",
        "“{film}” is a new film. Give its ISO and format.",
    )
    DB_UPGRADED = Message(
        "storage.db_upgraded",
        "База архива обновлена с версии {old} до {new}. Копия до обновления: {backup}",
        "Archive database upgraded from version {old} to {new}. Copy before the upgrade: {backup}",
    )
    DB_VERSION = Message(
        "storage.db_version",
        "Версия базы архива {version} не поддерживается. Обновите roll.",
        "Archive database version {version} is not supported. Update roll.",
    )
    ARCHIVE_BUSY = Message(
        "storage.archive_busy",
        "С папками архива работает другая операция. Повторите позже.",
        "Another folder operation is running on this archive. Try again later.",
    )
    ROLL_NOT_FOUND = Message(
        "storage.roll_not_found", "Ролл не найден.", "Roll not found."
    )
    STATUS_CHANGE = Message(
        "storage.status_change",
        "Нельзя сменить статус {old} на {new}.",
        "Cannot change status from {old} to {new}.",
    )
    STATUS_MEANWHILE = Message(
        "storage.status_meanwhile",
        "Статус этой плёнки уже изменился: сейчас {status}. Проверьте и попробуйте снова.",
        "This roll changed meanwhile: it is {status} now. Check and try again.",
    )
    REQUEST_REUSED = Message(
        "storage.request_reused",
        "Эта плёнка уже сохранена, но без последних изменений. Проверьте её.",
        "This roll was saved already, without your last changes. Check it and choose Edit roll.",
    )
    STATUS_INVALID = Message(
        "storage.status_invalid",
        "Неверный статус: {status}. Допустимые: {valid}",
        "Invalid status: {status}. Use {valid}",
    )
    DATE_INVALID = Message(
        "storage.date_invalid",
        "Укажите дату в формате ГГГГ-ММ-ДД.",
        "Use the YYYY-MM-DD date format.",
    )
    VALUE_REQUIRED = Message(
        "storage.value_required", "Заполните поле: {field}.", "{field} is required."
    )
    VALUE_MISSING = Message(
        "storage.value_missing",
        "Значение не найдено: {value}",
        "Value not found: {value}",
    )
    VALUE_EXISTS = Message(
        "storage.value_exists",
        "{value} уже есть. Объедините значения.",
        "{value} already exists. Merge the values instead.",
    )
    EXPOSURE_KEPT = Message(
        "storage.exposure_kept",
        "{where}: поле exposure_index сохранено как дополнительное, в EI не перенесено.",
        "{where}: the field exposure_index is kept as an extra field, not read as EI.",
    )
    EXTRA_FIELD = Message(
        "storage.extra_field",
        "Дополнительное поле {field} совпадает с полем ролла.",
        "Extra field {field} duplicates a roll field.",
    )
    SOURCE_INVALID = Message(
        "storage.source_invalid",
        "Укажите полный путь к существующей папке со сканами.",
        "Enter the full path of an existing scan folder.",
    )
    SOURCE_ARCHIVE = Message(
        "storage.source_archive",
        "Выберите папку одного ролла, а не архив.",
        "Choose a single roll folder, not an archive.",
    )
    SOURCE_LAYOUT = Message(
        "storage.source_layout",
        "Папка внутри архива должна лежать прямо в YYYY/ и не содержать сканов во вложенных папках.",
        "A folder inside the archive must sit directly under YYYY/ with no scans in subfolders.",
    )
    SOURCE_LINKED = Message(
        "storage.source_linked",
        "Папка уже привязана к другому роллу.",
        "This folder already belongs to another roll.",
    )
    SCANS_NONE = Message(
        "storage.scans_none",
        "В папке нет сканов JPEG, PNG или TIFF.",
        "No JPEG, PNG or TIFF scans in this folder.",
    )
    SCANS_DUPLICATE = Message(
        "storage.scans_duplicate",
        "Эти сканы уже привязаны к папке {folder}.",
        "These scans already belong to {folder}.",
    )
    SCANS_CONFLICT = Message(
        "storage.scans_conflict",
        "В папке ролла уже есть другие файлы с такими именами: {names}",
        "The roll folder already has different files named: {names}",
    )
    SCANS_CHANGED = Message(
        "storage.scans_changed",
        "Сканы изменились во время копирования. Повторите.",
        "Scans changed while copying. Try again.",
    )
    MOVE_AMBIGUOUS = Message(
        "storage.move_ambiguous",
        "Перенос нельзя завершить автоматически: проверьте обе папки.",
        "The move cannot finish automatically: check both folders.",
    )
    FOLDER_SYMLINK = Message(
        "storage.folder_symlink",
        "Папка архива не может быть символической ссылкой: {path}",
        "Archive folders cannot be symbolic links: {path}",
    )
    MOVE_PENDING = Message(
        "storage.move_pending",
        "Перенос папки ролла не завершён. Запустите rl doctor --fix.",
        "A folder move for this roll is unfinished. Run rl doctor --fix.",
    )

    # archive format and migration
    LEGACY_ARCHIVE = Message(
        "storage.legacy_archive",
        "Архив хранится в формате TOML. Запустите rl migrate.",
        "This archive uses the TOML format. Run rl migrate.",
    )
    NOT_INITIALIZED = Message(
        "storage.not_initialized",
        "База архива не найдена. Запустите rl init {path}.",
        "Archive database not found. Run rl init {path}.",
    )
    ALREADY_INITIALIZED = Message(
        "storage.already_initialized",
        "Архив уже инициализирован.",
        "Archive is already initialized.",
    )
    ALREADY_MIGRATED = Message(
        "storage.already_migrated",
        "Архив уже перенесён в SQLite. Ничего не изменено.",
        "Archive is already migrated to SQLite. Nothing changed.",
    )
    NOTHING_TO_MIGRATE = Message(
        "storage.nothing_to_migrate",
        "В архиве нет данных TOML. Для нового архива запустите rl init.",
        "No TOML data in this archive. Run rl init for a new archive.",
    )
    MIGRATED = Message(
        "storage.migrated", "Архив перенесён: {path}", "Archive migrated: {path}"
    )
    DRY_RUN = Message(
        "storage.dry_run",
        "Пробный запуск: архив не изменён.",
        "Dry run: the archive was not changed.",
    )
    MIGRATION_BLOCKED = Message(
        "storage.migration_blocked",
        "Перенос невозможен. Исправьте ошибки и запустите снова.",
        "Migration is not possible. Fix the errors and run it again.",
    )
    SUMMARY = Message(
        "storage.summary",
        "Роллов: {rolls}. Позиций запаса: {stock}. Значений словарей: {values}.",
        "Rolls: {rolls}. Stock positions: {stock}. Dictionary values: {values}.",
    )
    ERRORS = Message("storage.errors", "Ошибки", "Errors")
    NOTICES = Message(
        "storage.notices", "Изменения при переносе", "Changes on transfer"
    )
    EXPORTED = Message("storage.exported", "Экспорт: {path}", "Exported: {path}")
    IMPORTED = Message(
        "storage.imported", "Импортировано роллов: {rolls}", "Imported rolls: {rolls}"
    )
    IMPORT_NOT_EMPTY = Message(
        "storage.import_not_empty",
        "Импорт возможен только в новый пустой архив.",
        "Import works only into a new, empty archive.",
    )
    BACKED_UP = Message(
        "storage.backed_up", "Резервная копия: {path}", "Backup: {path}"
    )
    TARGET_EXISTS = Message(
        "storage.target_exists",
        "Путь уже существует: {path}",
        "Path already exists: {path}",
    )

    # problems in TOML files
    FILE_UNREADABLE = Message(
        "storage.file_unreadable",
        "{where}: не удалось прочитать ({error})",
        "{where}: cannot read ({error})",
    )
    NOT_REGULAR = Message(
        "storage.not_regular",
        "{where}: нужна обычная папка и файл, а не символическая ссылка",
        "{where}: must be a regular folder and file, not a symbolic link",
    )
    FIELD_MISSING = Message(
        "storage.field_missing", "{where}: нет поля {field}", "{where}: missing {field}"
    )
    FIELD_INVALID = Message(
        "storage.field_invalid",
        "{where}: неверное поле {field}",
        "{where}: invalid {field}",
    )
    FIELD_CONVERTED = Message(
        "storage.field_converted",
        "{where}: поле {field} приведено к тексту",
        "{where}: {field} converted to text",
    )
    DATE_NORMALIZED = Message(
        "storage.date_normalized",
        "{where}: дата {old} записана как {new}",
        "{where}: date {old} stored as {new}",
    )
    VALUE_MERGED = Message(
        "storage.value_merged",
        "{kind}: «{value}» объединено с «{kept}»",
        "{kind}: '{value}' merged into '{kept}'",
    )
    COUNT_MISMATCH = Message(
        "storage.count_mismatch",
        "{what}: ожидалось {expected}, найдено {found}",
        "{what}: expected {expected}, found {found}",
    )
    DATA_DIFFERS = Message(
        "storage.data_differs",
        "{where}: данные отличаются после переноса",
        "{where}: data differs after transfer",
    )
    FORMAT_UNSUPPORTED = Message(
        "storage.format_unsupported",
        "Неподдерживаемый формат экспорта: {format}",
        "Unsupported export format: {format}",
    )

    # command help
    HELP_MIGRATE = Message(
        "storage.help_migrate",
        "Перенести архив TOML в SQLite",
        "Move a TOML archive into SQLite",
    )
    HELP_DRY_RUN = Message(
        "storage.help_dry_run",
        "Проверить перенос, ничего не записывая",
        "Check the migration without writing anything",
    )
    HELP_EXPORT = Message(
        "storage.help_export",
        "Выгрузить метаданные архива в TOML",
        "Export archive metadata as TOML",
    )
    HELP_EXPORT_DIR = Message(
        "storage.help_export_dir",
        "Новая папка для экспорта",
        "New folder for the export",
    )
    HELP_IMPORT = Message(
        "storage.help_import",
        "Загрузить экспорт в новый пустой архив",
        "Load an export into a new, empty archive",
    )
    HELP_IMPORT_DIR = Message(
        "storage.help_import_dir", "Папка экспорта", "Export folder"
    )
    HELP_BACKUP = Message(
        "storage.help_backup",
        "Сохранить копию базы архива в .roll/backups",
        "Save a copy of the archive database in .roll/backups",
    )
    HELP_SCANS = Message(
        "storage.help_scans",
        "Создать папку сканов ролла или добавить в неё сканы",
        "Create the scans folder of a roll or add scans to it",
    )
    HELP_SCANS_PATH = Message(
        "storage.help_scans_path",
        "Папка со сканами для добавления",
        "Folder with scans to add",
    )
    HELP_PUBLISH = Message(
        "storage.help_publish",
        "Собрать картотеку для rl serve: база и контрольки, без сканов",
        "Copy the catalog for rl serve: the database and contact sheets, no scans",
    )
    HELP_PUBLISH_TARGET = Message(
        "storage.help_publish_target",
        "Новая папка для картотеки",
        "New folder for the catalog",
    )
    PUBLISH_TARGET_EXISTS = Message(
        "storage.publish_target_exists",
        "{path} уже существует. Укажите новую папку: rl publish не перезаписывает картотеку.",
        "{path} already exists. Choose a new folder: rl publish never overwrites a catalog.",
    )
    PUBLISHED = Message(
        "storage.published",
        "Роллов: {rolls}. Контролек: {sheets}. Позиций Stock: {stock}. Картотека: {path}",
        "Rolls: {rolls}. Contact sheets: {sheets}. Stock positions: {stock}. Catalog: {path}",
    )
    HELP_SERVE = Message(
        "storage.help_serve",
        "Запустить веб-картотеку на сервере за reverse proxy",
        "Run the web catalog on a server behind a reverse proxy",
    )
    SCANS_FOLDER = Message(
        "storage.scans_folder", "Папка сканов: {path}", "Scans folder: {path}"
    )
    TAGS_DEPRECATED = Message(
        "storage.tags_deprecated",
        "rl normalize --tags больше не нужен: ключевые слова хранятся в верхнем регистре. "
        "Флаг будет удалён в следующем минорном релизе.",
        "rl normalize --tags is no longer needed: keywords are stored in upper case. "
        "The flag will be removed in the next minor release.",
    )
