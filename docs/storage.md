# Archive storage

Roll keeps the metadata of an archive in one SQLite file: `<archive>/.roll/roll.db`. This file holds rolls, stock and dictionaries. Scans stay ordinary files in `YYYY/MM-DD/` folders. The database records which folder belongs to which roll. Paths are stored relative to the archive, so the archive folder can be moved or renamed: see [Moving the archive folder](#moving-the-archive-folder).

```text
<archive>
├── .roll/
│   ├── roll.db          metadata: rolls, stock, dictionaries
│   ├── archive.lock     taken by folder operations; never delete it by hand
│   ├── tmp/             scans being copied; empty when nothing is running
│   └── backups/         copies made by rl backup
└── 2025/
    └── 06-02/
        ├── 01.jpg
        └── contact-sheet.jpg
```

The CLI and `rl web` can run at the same time on one computer. Use one computer per archive at a time. Do not keep an open archive in iCloud, Dropbox or on a network share: SQLite and file locks are not reliable there.

## New archive

```bash
rl init ~/Pictures/plenka
```

`rl init` creates `.roll/roll.db` and adds the archive to `~/.config/roll/config.toml`. Running it again changes nothing in the archive. If the folder holds an archive in the old TOML format, `rl init` only registers it and asks you to run `rl migrate`.

## Moving the archive folder

`~/.config/roll/config.toml` keeps the absolute path of every archive. After you move or rename the archive folder:

1. Register the new path:

   ```bash
   rl init ~/Pictures/plenka-new
   ```

   `rl init` prints `Archive is already initialized.` and adds the new path at the end of `archives`. The database is not changed.

2. Remove the old path. Roll keeps it, and outside an archive folder it uses the first path in `archives`. While the old path comes first, commands run from another folder stop with `Archive database not found. Run rl init <old path>`, and `rl doctor` reports `Archive not found`. `rl doctor --fix` does not remove the entry. Open `~/.config/roll/config.toml` and delete the line with the old path:

   ```toml
   lang = "EN"
   archives = [
     "/Users/me/Pictures/plenka-new",
   ]
   ```

   To keep several archives, put the one you want by default first. Commands run from inside an archive folder always use that archive.

3. Run `rl doctor` from any folder. It prints `OK` when the config and the archive are fine.

## Moving an old archive to SQLite

Archives made by earlier versions keep metadata in `roll.toml` files, `.roll/stock.toml` and `.roll/vocabulary/*.txt`. Every archive command stops on such an archive with:

```text
This archive uses the TOML format. Run rl migrate.
```

`rl migrate` works on the archive that contains the current folder, or on the first configured archive. On a new computer, run `rl init <archive>` first, so Roll knows the archive.

1. Check the migration:

   ```bash
   rl migrate --dry-run
   ```

   The dry run reads every file and builds a database in a temporary folder outside the archive. It writes nothing into the archive, not even `.roll/archive.lock`. It prints:
   - the number of rolls, stock positions and dictionary values;
   - **Changes on transfer:** normalized dates (`date 2025.06.02 stored as 2025-06-02`), values that differ only in case or spaces and become one (`films: 'kodak gold 200' merged into 'Kodak Gold 200'`), and values that were not text, such as a number in `camera`, converted to text;
   - **Errors:** for example a broken `roll.toml`, a missing `film` or `loaded_at`, an unknown status, or a symbolic link instead of a folder.

2. Fix the errors in the TOML files and run the dry run again. One error blocks the whole migration: nothing is transferred until all files can be read.

3. Migrate:

   ```bash
   rl migrate
   ```

   Roll writes the database under the archive lock, compares it with the source, and only then publishes `.roll/roll.db`. If the check fails, no `roll.db` appears. A second run prints `Archive is already migrated to SQLite. Nothing changed.`

After the migration:

- every roll gets a UUID, and its folder becomes its `scans_dir`;
- unknown fields of `roll.toml` are kept in the database with their types and come back in `rl export`. Only names, values and types are kept: [comments are not](#toml-comments);
- `roll.toml`, `stock.toml`, `vocabulary/*.txt` and `.roll/config.toml` stay byte for byte as they were. Roll no longer reads them. `rl doctor` counts the old `roll.toml` files as information. Keep them as a record of the migration or delete them yourself.

## Database upgrades

A newer Roll can change the database schema. The first command, `rl web` or `rl serve` that opens the archive upgrades it and prints:

```text
Archive database upgraded from version 1 to 2. Copy before the upgrade: <archive>/.roll/backups/roll-<time>-v1.db
```

- The copy is made before anything changes. Each step is one transaction: an upgrade that fails leaves the database at the version it had.
- Running two commands at once or opening the archive again is safe: only one of them upgrades.
- An older Roll refuses an upgraded database. To go back, install the older version and copy the backup over `.roll/roll.db` with every Roll command and `rl web` closed. Changes made after the upgrade are lost.

Version 2 gives films an ISO and a format. Existing films keep both empty; nothing is read from their names. Choose such a film for a new roll as before, or pick a film with ISO and format.

Version 3 adds equipment: mounts, a lens type and a mount for cameras, lenses, adapters and the lenses of a roll. Existing cameras keep the lens type and mount unset and existing rolls have no lenses; nothing is guessed.

Version 4 gives lenses a macro mark, off for existing ones, and a note. It also rewrites focal lengths and apertures of existing lenses in one form: `f / 3,5 - 4,5` becomes `f/3.5-4.5`, `28–70` becomes `28-70mm`. Text it does not recognize stays. If a lens would become the same as another one, it stays as typed; nothing is merged. Rolls keep their lenses.

Version 5 replaces the status `processed`, which meant both a roll waiting for its scans and a finished one, with `processing` and `archived`. It needs SQLite 3.35 or newer.

| Before | After |
|---|---|
| `processed` with a contact sheet | `archived` |
| `processed` without one | `processing` |
| `loaded`, `failed` | the same |

The sheet is `contact-sheet.jpg` in the roll's folder or, on a server, `.roll/sheets/<uuid>.jpg`. UUIDs, tags, features, lenses, folders, sheets, notes and stock stay as they are. For rolls that failed earlier the previous stage stays unknown; nothing is guessed.

Version 6 keeps the ISO of a film as two bounds, so that it can be a range such as 100–400, and adds an exposure index (EI) to rolls.

- One ISO becomes two equal bounds, and a film without ISO stays without it. Names are not read or changed, and no films are merged: `Metropolis 100-400` stays a name until you edit it.
- Every existing roll starts without EI. IDs, stock, notes, dates, folders, statuses and contact sheets stay as they are.
- If your archive had a field `exposure_index` of its own, Roll does not know what it meant and does not read it as EI. It stays with the other unknown fields, and the EI of the roll stays empty. To find such fields, run `rl export` and look for `[extra]` in `rolls/`.
- `rl export` writes format 5, which earlier versions do not read. An earlier Roll refuses the upgraded database too: the copy made before the upgrade is the way back, see [Restoring a backup](#restoring-a-backup).

### Upgrading to 0.24.0

What stops working or works differently after 0.23:

- `processed` is not a status anymore. `--status processed` and `--set-status processed` in `rl search` and `rl batch` are refused with the list of valid ones. Use `processing` or `archived`.
- `rl stock process` and `rl batch process` now mean `loaded → processing`. The next step is `rl stock archive`.
- `rl stock failed` offers rolls of every stage and film from stock, not only loaded rolls, and asks what happened. Press Enter to leave it empty.
- A failed roll goes back only to the stage it failed at, with `rl stock restore`, not always to `loaded`. `processing` goes back to `loaded`, `archived` to `processing`.
- `rl scans PATH`, **Add scans** and **Build contact sheet** archive a loaded or processing roll once its sheet is complete. Until now they left a loaded roll loaded.
- The web archive shows archived rolls, not every roll with a sheet. A processed roll that has scans but no sheet at the moment of the upgrade becomes `processing`: Roll builds its sheet but does not archive it. To archive such rolls together, check them with `rl search --status processing` and run `rl batch --status processing --set-status archived`.
- `POST /api/rolls/{id}/status` of the web server requires `expected`, the status the page showed. Reload pages left open during the upgrade.
- `rl status`, `rl stats` and `rl search` print the new statuses. `rl status` also counts available film.
- `rl export` writes format 4, which earlier versions do not read.
- An earlier Roll refuses the upgraded database. The copy made before the upgrade is the way back.

## Scans folders

`rl load` creates a roll without a folder. A folder appears only when you ask for it:

```bash
rl scans                  # choose a roll, create its folder
rl scans ~/Desktop/card   # choose a roll, add the scans from this folder
```

- The folder is named after `loaded_at`: `YYYY/MM-DD`. If that name is taken, Roll uses `MM-DD-2`, `MM-DD-3` and so on.
- `rl scans PATH` uses only the files directly in `PATH`: JPEG, PNG and TIFF. A folder outside the archive is copied, and the originals stay where they are. A flat folder already inside the archive under `YYYY/` is linked in place.
- If the roll already has scans, new files are added. A file with the same name and the same content is skipped. A file with the same name and different content stops the command before anything is copied. Nothing is overwritten or deleted.
- The same set of scans cannot belong to two rolls.
- `rl scans PATH` builds the contact sheet right away. A complete one archives a loaded or processing roll; otherwise the status stays and Roll says so. A failed roll gets the scans but no sheet.

`rl web` imports one folder the same way: the roll and its folder link are created together.

## Interrupted imports and moves

Copies go to `.roll/tmp/` first. The database records the new folder and the planned move in one transaction, and only then is the copy moved into place. If the computer or the process stops in the middle:

- **before that transaction**, no roll is created. The partial copy stays in `.roll/tmp/`. Import the folder again;
- **after that transaction**, the roll already exists with its UUID, and its folder is waiting. Run `rl doctor --fix` to finish the move.

```bash
rl doctor
rl doctor --fix
```

`rl doctor` only reads. It reports:

| Report | Level | Meaning |
|---|---|---|
| `Unfinished folder move, run rl doctor --fix` | error | a move started and did not finish |
| `Linked scans folder is missing` | warning | the roll points to a folder that is gone |
| `Folder not linked to any roll` | warning | a folder under `YYYY/` that no roll uses |
| `Folder not named after loaded_at, run rl normalize` | warning | `rl normalize` can move it |
| `Temporary data of an interrupted operation` | warning | leftovers in `.roll/tmp/` |
| `Rolls without scans folder` | info | rolls created by `rl load` that have no scans yet |
| `Old roll.toml files, kept and no longer read` | info | left by the migration |

`rl doctor --fix` waits for the archive lock, finishes every move it can, and deletes only temporary data that no unfinished move needs. When one move cannot be finished, for example because both its source and its destination have files, Roll reports it as `Folder move needs a person`, keeps its temporary data for the next attempt, and continues with the other moves. Unlinked folders are never deleted.

## Backups

Roll offers two different copies. Neither replaces the other.

| | `rl backup` | `rl export` | Full copy of the archive |
|---|---|---|---|
| What | the database file | metadata as TOML text | the whole archive folder |
| Includes scans | no | no | yes |
| Where | `.roll/backups/roll-<time>-v<N>.db` | `.roll/export-<time>/` or a folder you name | anywhere you copy it |
| Restores | metadata, see [Restoring a backup](#restoring-a-backup) | metadata, with `rl import` into a new archive | everything |

```bash
rl backup
rl export ~/Desktop/plenka-export
rl init ~/Pictures/plenka-new
cd ~/Pictures/plenka-new
rl import ~/Desktop/plenka-export
```

- `rl backup` is safe while the CLI or `rl web` is running. The copy lives inside the archive, so it does not protect against losing the disk.
- `rl export` writes `manifest.toml`, one file per roll in `rolls/<uuid>.toml`, `stock.toml`, `vocabulary/*.txt` and `equipment.toml`: mounts, cameras with a lens type or mount, lenses and adapters. A roll lists its lenses by label. The label of a film holds its ISO or its range, a roll has `exposure_index` when it is set, and fields that Roll does not know are in its table `[extra]`. `rl import` reads this format 5 and exports of earlier versions: format 4 has no ranges or EI and keeps unknown fields next to the others, also an `exposure_index`, which is not read as EI, format 3 has the status `processed`, format 2 no macro mark or note, format 1 no equipment. It accepts only a new, empty archive, checks the counts in the manifest and keeps UUIDs. The rolls keep their folder paths: copy the scans folders into the new archive, otherwise `rl doctor` reports `Linked scans folder is missing`. For formats 1 to 3 copy them **before** `rl import`: a processed roll becomes archived only if its contact sheet is already there.
- A **full copy** is the only way to keep your scans. Close `rl web` and any running `rl sheet --watch` before you copy the archive folder. Otherwise the copy can catch `roll.db-wal` and `roll.db-shm` in the middle of a write. If you cannot stop them, run `rl backup` first and keep that file with the copy.

A catalog served by `rl serve` keeps no scans: `scripts/backup.sh` snapshots `auth.db` and every user's database and contact sheets together. See [deployment.md](deployment.md#backups-and-restore).

### TOML comments

Roll keeps the data of a TOML file, not its text. Comments, order and number spelling such as `0xff` are not kept:

- `rl migrate` and `rl import` do not store comments, also those next to fields Roll does not know. Up to 0.31.0 a comment on the line of an unknown field could survive.
- `rl export` does not write comments, also those that an earlier version stored.
- The source stays as it was: `rl migrate` does not change `roll.toml`, and `rl import` does not change the export. Keep these files if their comments matter, or move the text into the note of the roll.

### Restoring a backup

1. Stop `rl web` and any `rl sheet --watch` with Ctrl+C, and wait until every other `rl` command has finished.
2. Create a separate folder outside `.roll/`, for example `~/Desktop/roll-db-before-restore`. Move the current `.roll/roll.db` into it together with `roll.db-wal` and `roll.db-shm`, if they exist. Move all three files together: a `-wal` file left next to another database can damage it.
3. Copy the backup to `.roll/roll.db`:

   ```bash
   cp ~/Pictures/plenka/.roll/backups/roll-20261215-020506-151453-v1.db ~/Pictures/plenka/.roll/roll.db
   ```

4. Run `rl doctor`. Changes made after the backup are gone. Scans folders that were linked after the backup show up as `Folder not linked to any roll`. Link each one again with `rl scans PATH`, where `PATH` is the folder inside the archive. If its roll was created after the backup, create the roll first with `rl load`.

Keep the moved files until you have checked the restored archive.
