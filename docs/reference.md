# Reference

Project concepts and exact rules. File structure, command effects, and flows — see [docs/architecture.md](architecture.md).

---

## Archive

A folder with a film archive: year folders with roll scans plus `.roll/` (workspace). `roll` does not store archive data in code — it only knows where the archive is.

---

## Workspace

`.roll/` inside the archive. It holds `roll.db` (rolls, stock, dictionaries), the archive lock, temporary copies and backups. Keep it together with the archive. See [docs/storage.md](storage.md).

---

## Stock

Film that has not been loaded into a camera yet. Stock is a list of positions: the same film can have several positions with different comments, for example an expired batch. Stock is not a roll yet and does not create an archive folder.

---

## Roll

One exposed roll of film, identified by a UUID. Fields and their requirements — see [docs/architecture.md](architecture.md#lifecycle). `features` and `keywords` start empty and are filled in later. A roll has no folder until `rl scans` creates one.

---

## Status

`available → loaded → processing → archived`, and `failed` from any of them.

- **Available** is film in stock, not a roll yet. **Loaded** is in a camera; the web calls it **In camera**. **Processing** covers everything between the camera and the archive: development, scanning, waiting for either. **Archived** is finished.
- A roll moves one stage at a time. One stage back is a correction: scans, the contact sheet, notes and stock stay as they are. A loaded roll does not go back to stock.
- **Failed** remembers the stage it came from and an optional comment on what happened. Restoring returns the film to exactly that stage and deletes the comment; the note of the roll is a separate field and is never changed. A roll that failed before version 0.24.0 has no known stage, so you choose one.
- One film in stock can fail too. Failed film is a separate position per film, note and comment, and cannot be loaded.
- Importing the scans of a film in stock makes an archived roll at once: **Import scans** takes the film and saves the roll together with its contact sheet. This is the only way from Available to Archived; the status control does not offer it.
- Only two things change a status: you choosing it, and a complete contact sheet made because you added scans or asked for the sheet. The second one archives a loaded or processing roll. If the sheet cannot be made or misses a scan, the scans stay and the status does not change. Sheets built on their own, by the startup check, `rl sheet` or `--watch`, change no status.
- A change made from an outdated page is refused, and the page shows the current status.

Diagram and commands: [docs/architecture.md](architecture.md#lifecycle).

---

## Camera

The camera a film was loaded into.

---

## Film

The film stock type: a name, the ISO its maker advertises and a format. Lists show it as one label, for example `Kodak Portra · ISO 400 · 120`. The ISO of the film is not the exposure: see [Exposure index](#exposure-index-ei).

- **Name.** Values that differ only in case or spaces are the same name. A name cannot contain `·`.
- **ISO.** A whole number above zero, or the range the maker recommends, from low to high: `200`, `100-400` or `100–400`. A range is shown with a dash, `ISO 100–400`. `200-200` is the same as `200`.
- **Format.** One of `35mm`, `120`, `220`, `4×5`, `5×7`, `8×10`. `4x5` is accepted as `4×5`.

The same name with another ISO or format is another film, and so are ISO 100 and ISO 100–400. Numbers in a name, such as `CineStill 800T`, stay part of the name. Choose a saved film by its label to reuse it; a name that matches no saved film is a new film and needs its ISO and format. The Fridge, **Load into camera**, **Import scans**, **Edit roll**, `rl stock add` and `rl load --manual` ask for them.

Films from an archive made before version 2 of the database have no ISO or format: Roll does not read them out of names such as `Kodak Gold 200`. They keep their name as the label and stay usable as they are. To move such a name into the fields, use **Edit** in the Fridge.

**Joining two films.** If the corrected film is saved already, Roll names it and changes nothing until you confirm. This is the same for one position, one roll and all uses of the film. After you confirm:

- Stock with the same note is added together. Other notes, failed film and its reasons stay apart.
- Rolls change only their film: the EI, note, status, tags, lenses and scans stay.
- The old film disappears when nothing uses it. This cannot be undone.
- If either film changed after the question, nothing is saved and Roll asks you to check again.

Examples:
- Kodak Gold · ISO 200 · 35mm
- Ilford HP5 Plus · ISO 400 · 120
- Fomapan · ISO 100 · 4×5
- LomoChrome Metropolis · ISO 100–400 · 35mm

---

## Exposure index (EI)

The speed the photographer chose to expose a roll at: one whole number above zero, optional. It belongs to the roll and never changes its film.

- Roll does not fill it in from the ISO of the film. It can be outside the range of the film.
- The web asks for it, without requiring it, when a film is loaded, when scans are imported as a new roll and in **Edit roll**, where it can also be cleared, whatever the status. The roll page shows it only when it is set. The command line neither asks for it nor shows it; `rl export` and `rl import` keep it.
- If it changed during the roll, leave it empty or keep the main one, and write the rest in the note.
- It says nothing about development. A push or pull is a separate choice: note it in the [features](#features).

---

## Features

Short, reusable characteristics of a shoot that narrow down a search. Entered comma-separated (`rl features add`), autocomplete per value, duplicates aren't written, `_` is allowed inside a value.

Examples: `redscale`, `push +1`, `push +2`, `expired`.

---

## Keywords

Called "tags" in the CLI. Keywords for finding a roll from memory: short, no long descriptions, written the way you'd later search for them. Entered comma-separated (`rl tags add`), stored in uppercase.

Examples: `pizza`, `balcony`, `evening`, `belgrade`.

---

## Loaded at

The date a film was loaded into the camera.

This is the base date that the folder name and part of normalization are built from.

---

## Scans folder

The folder of one roll: `YYYY/MM-DD` from `loaded_at`, or `MM-DD-2`, `MM-DD-3` when the name is taken. `rl scans` creates it; `rl scans PATH` creates it if needed and adds the scans directly in `PATH`. Nothing is overwritten or deleted. Rules — see [docs/storage.md](storage.md#scans-folders).

---

## Normalize

Moves roll folders that are not named after `loaded_at` to `YYYY/MM-DD` (or the next free `MM-DD-N`): builds a plan from the database, asks for confirmation, and updates each roll's folder link with the move. `--photos` sorts unlinked photo folders by photo date and never moves a folder that holds a roll. `--tags` does nothing: keywords are always stored in uppercase. It prints a warning and will be removed in the next minor release.

---

## Editing

`rl tags add` and `rl features add` update one roll at a time. `rl batch` applies one change to many rolls selected by filters. `rl search` uses the same filters for read-only lookup and also accepts a positional free-text query; a roll matches when it has every word of it, in any order and any field.

See [docs/editing.md](editing.md) for the shared editing model and the boundary between the two commands.

---

## Doctor

Integrity check: global config, the archive database, unfinished folder moves, missing and unlinked folders, folders not named after `loaded_at`, temporary data, suspicious folder names and rolls without a folder. Diagnostics stay in English. `--fix` finishes interrupted moves, deletes temporary data no move needs, and fixes an invalid language setting; it prints them in a separate block. `-v` shows the full list of fixes. The report levels — see [docs/storage.md](storage.md#interrupted-imports-and-moves).

---

## Commands

The web on the server is the product; the command line helps with what the web does not do. Every command has one of two statuses:

- **Supported**: it is part of the product and follows its changes.
- **Maintenance**: the web does this work. The command keeps working with the current data and rules, and defects are fixed. It gets no new fields or features. If a change of the product makes it wrong, it is corrected or refuses with a clear message.

No command is deprecated. Removing one needs its own decision. Reasons: [design-web-first.md](design-web-first.md#cli-commands). What each command reads and writes: [architecture.md](architecture.md#command-effects).

| Command | Status | Purpose |
|---|---|---|
| `rl init` | Supported | Create the database of an archive and add the archive to the config |
| `rl migrate` | Supported | Move a TOML archive of an earlier version into the database |
| `rl config` | Supported | Show the archives in the config |
| `rl config lang` | Supported | Show or change the language of the command line |
| `rl update` | Supported | Show how to update Roll with the package manager |
| `rl web` | Supported | Open the web for an archive on this computer |
| `rl serve` | Supported | Run the web on a server |
| `rl backup` | Supported | Copy the database |
| `rl export` | Supported | Write the catalog as readable files |
| `rl import` | Supported | Fill an empty database from an export |
| `rl publish` | Supported | Build a copy of the catalog for a server |
| `rl doctor` | Supported | Check the config, the database and the folders; repair what is safe |
| `rl normalize` | Supported | Name roll folders after the date loaded; sort folders of photos |
| `rl sheet` | Supported | Build and watch contact sheets |
| `rl scans` | Supported | Create the folder of a roll and copy scans into it |
| `rl search` | Supported | Find rolls by text and filters |
| `rl batch` | Supported | Change many rolls at once |
| `rl batch process` | Supported | Move all loaded rolls to processing |
| `rl status` | Supported | Count films by status and folders without a roll |
| `rl load`, `rl stock load` | Maintenance | Load a film into a camera: the same command under two names |
| `rl stock add` | Maintenance | Add film to the stock |
| `rl stock list` | Maintenance | List the stock |
| `rl stock process` | Maintenance | Move one roll from loaded to processing |
| `rl stock archive` | Maintenance | Move one roll from processing to archived |
| `rl stock failed` | Maintenance | Mark a roll or one film in stock as failed |
| `rl stock restore` | Maintenance | Return failed film to the stage it came from |
| `rl tags add` | Maintenance | Add tags to one roll |
| `rl features add` | Maintenance | Add features to one roll |
| `rl vocab` | Maintenance | List films, cameras, lenses, adapters, mounts, features and tags |
| `rl stats` | Maintenance | Count rolls by film, camera and other fields |
| `rl scan` | Maintenance | Show the folders of the archive and the number of scans |

---

## Principle

The user only enters what can't be figured out automatically. Everything else comes from the filesystem or is computed.

## Language

Language of the CLI, stored in the global config. `rl web` and `rl serve` are always English. Use `rl config lang` to inspect it and `rl config lang EN` / `rl config lang RU` to change it. Missing or invalid values fall back to `EN`.

Code, tests, and CI — see [docs/development.md](development.md).


## Contact sheets

`rl sheet` checks every migrated archive in the config. Pass a roll folder path to limit the command to one processing or archived roll linked to that folder. `--force` rebuilds existing Roll sheets on the initial pass. `--watch` keeps checking until Ctrl+C. It installs no service.

- JPEG, PNG and TIFF scans in the roll folder and its subfolders are sorted by relative path in natural order. Extensions are case-insensitive. Hidden entries, symlinks, tilde-prefixed files and `contact-sheet.jpg` are skipped.
- The title uses `loaded_at`, film and camera from the database. Changing tags or features leaves the sheet alone. EXIF orientation is applied to the preview.
- 16-bit scans are scaled to 8 bits. An embedded ICC profile, including the profile of a CMYK TIFF, is converted to sRGB; an unreadable profile leaves the colours as they are. Sheets made before this keep their colours until `rl sheet --force`.
- Pillow's decompression bomb check stays on: a scan over about 179 megapixels is reported as unreadable. The browser in server mode reads TIFF scans up to 500 megapixels.
- At startup, archive commands wait at most one second for scans to settle across all rolls. Rendering stable rolls still takes time. Busy rolls are deferred until the next check. An explicit `rl sheet` waits for stability and retries if files change during rendering.
- The watcher checks every half second and waits for one second of stability per roll. A longer pause during copying can produce an intermediate sheet. The next change starts a new check.
- Empty rolls get no sheet. Removing the last scan removes only a sheet marked by Roll. A conflicting unmarked file is preserved even with `--force`.
- Roll reports unreadable scans on stderr, including at startup. It keeps an existing sheet. If there is no sheet yet, Roll can save a preview of the readable frames marked incomplete in the JPEG comment. A new run retries without `--force`. The watcher waits for a change before retrying. Explicit runs report errors and exit with status 1 after checking the remaining rolls.
- Generation requires a filesystem supporting POSIX directory locks. The watcher scans the directory tree on every pass, so large network archives may be slow.

## Local web interface

On a server, `rl serve` runs the same interface without access to server paths: every user signs in with Telegram and sees only their own catalog, and the browser draws the contact sheet from a folder of JPEG or TIFF scans and sends only that image. See [deployment.md](deployment.md#server-mode).

Run `rl web` from inside a configured archive to open it, or from elsewhere to use the first configured archive. Use the printed address if the browser does not open. The server is available only on the same computer. Stop it with Ctrl+C. Reload the page to see external edits.

- **Usage analytics.** Only on a server that has it on: a panel asks once, and the footer shows and changes the answer. Nothing is sent before **Allow** or after **No thanks**. `rl web` and the CLI send nothing. See [analytics.md](analytics.md).
- **Header.** Every page links to the Archive, the Fridge and Equipment and marks the section it belongs to. On a server the gear opens **Settings**, which has **Sign out**; `rl web` has no sign-in and no gear.
- **Browse.** The archive lists archived rolls; search, filters, grouping and the count work on them only. The others are in the Fridge. An archived roll without a contact sheet shows a placeholder. Search names, notes, dates, film stocks, cameras, lenses, features and tags; a roll matches when it has every word of the query, whole or in part, in any order and any field. Filter by date, film stock, camera, lens or tag. Date filters use the year loaded. Grouping by tag lists a roll under each of its tags. A roll without a name shows the date it was loaded, for example `2026-12-30`.
- **View.** Click a sheet to switch between fit width and double size. Scroll to inspect a zoomed sheet. Add comma-separated tags or click a tag to remove it from the whole roll. Changes are saved to the database immediately.
- **Fridge.** **Available film** lists the stock, **In camera** the loaded rolls, **Processing** the rolls on their way to the archive, each with its next step, and **Failed** the failed rolls and stock with what happened. Empty Processing and Failed are hidden. A roll opens the same page from the Fridge and from the Archive; links to `#shelf` from earlier versions open the Fridge.
- **Status.** The status on a roll page and on a stock card opens the whole lifecycle: the current stage is marked, the allowed ones are buttons, the rest are disabled. **Failed** asks `What happened?`; the answer is optional. On a stock card every move takes one film, and **In camera** opens the form of **Load into camera**. Escape closes the menu. Rules: [Status](#status).
- **Film statistics** in the Fridge counts the rolls shot with each film: processing, archived and failed rolls, not loaded ones or stock. Rolls are grouped by film, so the same name with another ISO or format is a separate card. Each card shows the name, ISO and format (or "not set"), the number of rolls, the date the last of them was loaded and a link to the archive filtered by that film with the number of its rolls there. Cards are sorted by the number of rolls, then by name. Each stock position shows a film, its quantity and an optional note, for example `Color 92 ×2` and `Color 92 ×1 · Expired 2022`. Each position is a card; positions of one film with different notes are separate cards. **＋ Add film** next to the title opens the form: the same film and note add to that position, a new note opens a new one. A film that is not on the list yet shows ISO and Format fields; see [Film](#film). **+1** adds one film. **Edit quantity or note** is in the card's ••• menu. A quantity is saved only if nobody changed it since the page showed it, and a note cannot repeat another position of the same film. Only the chosen card shows a form.
- **Cards** in the Fridge have one order in every section: the name, the details, the note or the next step, the status, the actions. Film shows its name alone in the title and its ISO and format below it, each "not set" when unknown. A name is never cut. Cards in one row have the same height, with the actions on one line.
- **Cards** in Equipment have the same size within a section. A name takes up to two lines; a longer one ends with an ellipsis and shows in full on hover.
- **Equipment.** Cameras, lenses and adapters, each with its **＋ Add** button. Links to `#cameras` from earlier versions open it. Serial numbers and ownership are not tracked.
  - **Cameras.** Every camera is a card with its lens type, its number of rolls and a link to the latest roll. A link opens the archive filtered by that camera; like the archive, it shows only archived rolls, and the rest stay in the Fridge. **＋ Add camera** takes a name and **Interchangeable lens**, off for a fixed lens; on, it asks for an optional mount in **Takes lenses of**. That list names each mount with its cameras (`Nikon F — FM2`) and the cameras without a mount; **Other mount…** takes a typed one. Choosing a camera without a mount gives both cameras a new mount named after it, such as `Pentax KM mount`, so nobody needs to know mount names. A camera, lens or adapter that already exists is refused; change it from its card. The new camera is offered at once when you load a film or import scans. A camera from an earlier version, or one typed into a roll form, shows `Lens type not set` with **Fixed** and **Interchangeable**; one click sets it. **Edit camera** in the ••• menu changes the lens type and deletes the camera. The camera's name opens its page (`#camera/<name>`): its lens type, the lenses that fit it (directly first, then through an adapter) and all its rolls.
  - **Lenses.** A lens is a name with an optional focal length, maximum aperture, mount, **Macro capability** and note. Focal length and aperture take one value or a range, with a point or a comma and any dash. They are stored as `58mm`, `35-70mm`, `f/1.8` and `f/3.5-4.5`, which the command line shows and takes; the web shows `58 mm`, `35–70 mm` and `f/3.5–4.5`. Anything else, such as `1:2.8`, is kept as typed. Name, focal length and aperture together name one lens: `Helios-44-2 · 58mm · f/2`. A name cannot contain `·`. Each card is titled with the name and shows the focal length, the aperture, the mount and `Macro` below it, the number of rolls shot with the lens, the cameras it fits (directly by mount, or through an adapter) and a link to the archive filtered by it. The name opens the lens's page (`#lens/<id>`): its details, note, cameras, directly first, and all its rolls. **Edit lens** in the ••• menu opens the form on that page. It changes every field; the rolls keep the lens, and a lens that already exists is refused. **＋ Add lens** and that form choose what it fits from the same list as **Takes lenses of**. Choosing a camera without a mount gives it the lens's mount, or a new one named after the camera when the lens has none; a camera with a fixed lens is refused.
  - **Adapters.** An adapter joins a lens mount to a different camera mount. Its name defaults to `M42 → Nikon F`. Adapters only tell which lenses fit which cameras; a roll does not record them.
  - **Delete.** A camera or a lens can be deleted only while no roll uses it; otherwise its form shows how many rolls do. An adapter can always be deleted from its ••• menu, and lenses stop fitting cameras through it. A mount that nothing else has goes with it. Every deletion asks first and cannot be undone.
- **Lenses of a roll.** **Load into camera**, **Import scans** and **Edit roll** follow the camera. A fixed-lens camera shows no lens field. An interchangeable one lists every lens: those that fit first, then those that fit through an adapter, then the rest; tick any number of them, or none. A saved camera whose lens type is not set asks `Lens: Fixed · Interchangeable` once and saves the answer to the camera; the roll saves without an answer too. A camera typed anew lists every lens and is asked about next time. A roll that has lenses always shows them, and changing its camera keeps them. New lenses are added in **Equipment**. The roll card shows camera, lenses and film; the roll page lists the lenses.
- **＋ Add roll.** The menu next to the title of the Archive offers **Load into camera** for a new roll and **Import scans** for developed film.
- **Load into camera.** Opens from the menu, or from a film in the Fridge. In the menu **Choose from Fridge** takes one film from the stock and **New film** leaves the stock alone; an empty Fridge starts with **New film**. Choose a camera and date, an [EI](#exposure-index-ei) if you like, and keep or drop the position's note. One transaction takes one film and creates a loaded roll. If the position was used up meanwhile, nothing is taken: the page shows the current Fridge and you choose again.
- **Edit a roll.** **Edit roll** saves only the fields you changed: name, date, film, camera, EI, note, tags, features and the original fields. For tags and features only the difference from what the form showed is saved: values added elsewhere meanwhile are kept, and values removed meanwhile do not come back. Unknown fields kept from the migration stay as they are. A new date, film or camera retitles the contact sheet of a processing or archived roll; a loaded or failed roll keeps the old title until it moves on. The folder keeps its name until `rl normalize`.
- **Import scans.** Choose which film the scans are from. **New roll** comes first and leaves the Fridge alone. **Choose from Fridge** lists the films by section, without empty sections, failed and archived ones:
  - **In camera** and **Processing**: the contact sheet is added to that roll, which moves to the archive and keeps its ID and everything you entered. Change the details later in **Edit roll**. A sheet the roll already has is replaced, and the page says so.
  - **Available film**: one film leaves the stock and an archived roll appears. Camera, date, EI, name, tags and the note are asked as for a new roll.
  - The stock and the status change only together with the saved contact sheet. If the film or the roll changed meanwhile, nothing is saved: the page shows the Fridge as it is now and keeps the scans and the form.
  - **Only on a server.** `rl web` offers **New roll** alone, because it saves a roll before its contact sheet. There, open a roll from the Fridge and choose **Add scans**; load a film from the stock first.
- **The same request again.** If the connection is lost while a roll is saved, choose the button again: the roll is created once and the stock is taken once. If you changed the form in between, Roll opens the saved roll and says that it lacks the last changes. This lasts while the page stays open. `rl web` protects loading in the same way, and refuses to import the same scans twice.
- **Upload scans.** **Import scans** and a roll page choose scans in the same area. **Upload scans** opens a menu:
  - `rl serve`: **Select folder** or **Select files**, JPEG and TIFF. The browser reads them and draws the contact sheet. Original scans stay on your device; only the contact sheet and what you enter in the form are uploaded. The sheet shows the file names. A phone browser without a folder picker, such as iOS before 18.4, opens its file picker for **Select folder**; select all the frames there.
  - `rl web`: **Select folder**, the macOS picker or Zenity on Linux, or **Enter folder path**. JPEG, PNG and TIFF. Only scans directly in that folder are taken.
  - The area then shows the number of scans, the folder and the files left out. **Change selection** opens the same menu and keeps everything typed in the form; the roll name follows the folder until you type your own. A cancelled or failed choice keeps the previous selection, and a failed one says so.
- **Scans.** In `rl web`, **Add scans** appears while a roll has none. It uses the same rules as `rl scans PATH`. **Build contact sheet** appears for a roll with scans and no sheet, unless it failed. A sheet that misses unreadable scans is incomplete: replace them and choose **Rebuild contact sheet**. All three archive the roll once the sheet is complete.
- **Add.** The preview shows unreadable files. At least one scan must be readable. The latest preview replaces any previous one.
- **Confirm.** Enter the film and camera, with ISO and format for a new film. The name, the date loaded and the EI are optional. Without a date the roll gets the date of the import: the contact sheet, sorting, the year filter and the folder use it until you correct it in **Edit roll**. Without a name the roll shows its date. A name taken from the folder can be cleared; a `roll.toml` next to the scans is not read. The roll is added as archived. External scans are copied into a dated folder. An unlinked flat scan folder under `YYYY/` is linked in place if it has no existing sheet. Folders that already belong to a roll and identical sets of scans in natural file order are rejected. If scans change, select the folder again. An import interrupted by a crash is finished by `rl doctor --fix`.

The [archive](images/web-archive.jpg), [detail](images/web-detail.jpg) and [narrow layout](images/web-mobile.jpg) screenshots use a temporary demonstration archive with sample photographs from [Unsplash](https://unsplash.com/license).
