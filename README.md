## `roll`

[//]: # (<div align="center">)
[//]: # (  <img src="docs/images/roll.png" width="310"/>)
[//]: # (</div>)

A small CLI and local web viewer for managing a film photography archive.

`roll` follows a roll of film from the moment it is loaded into a camera until it becomes part of the archive.

---

## Why

I don't shoot film often enough to remember everything months later.

`roll` helps answer questions like:

- Which films do I still have?
- What's currently loaded?
- Where is that roll I took with Kir?
- Which camera, film and lab was it?

The goal is to keep this information next to the archive instead of in my head.

---

## What it does

Use `roll` to:

- keep film stock in one place;
- record when a film was loaded and into which camera;
- follow each film from the fridge through the camera and processing to the archive, or mark it failed and say why;
- add features and tags later, when the memory is still fresh;
- search the archive by film, camera, lens, status, year, or a short text query;
- create a scans folder for a roll and keep a contact sheet next to the scans;
- normalize folder names without moving the archive into a separate system.

It is a CLI for small, durable records around the archive, not for managing the photos themselves.

---

## Principles

`roll` doesn't try to replace your photo archive.

Your archive stays an ordinary folder. `roll` only keeps the information that would be difficult to reconstruct later.

Some principles behind the project:

- the archive belongs to the user;
- data lives inside the archive;
- metadata lives in one SQLite file inside the archive and can be exported as plain text;
- removing the application never removes your data;
- the user only enters what cannot be detected automatically.

---

## Installation

`brew install katrinio/tap/roll`

Alternative install methods: `uv tool install git+https://github.com/katrinio/roll.git`, `pip install git+https://github.com/katrinio/roll.git`.

Tap details: [docs/homebrew.md](docs/homebrew.md).

---

## Main flow

| Status | Command | Description |
|--------|----------|-------------|
| — | `rl init` | Initialize an archive |
| — | `rl migrate` | Move an archive from an earlier version to SQLite |
| `stock` | `rl stock add` | Add film to stock |
| `stock → loaded` | `rl load` | Load a film into a camera; no folder is created yet |
| `loaded → processing` | `rl stock process` | Finish shooting |
| `loaded`, `processing → archived` | `rl scans PATH` | Add scans; a complete contact sheet archives the roll |
| `processing → archived` | `rl stock archive` | Archive a roll without a contact sheet |
| any `→ failed` | `rl stock failed` | Mark a roll or a film from stock as failed |
| `failed →` the previous one | `rl stock restore` | Undo a failure |
| any | `rl scans` | Create the roll's scans folder |
| any | `rl tags add` | Add keywords and features |
| `processing`, `archived` | `rl sheet` | Build contact sheets from scans |
| any | `rl search` | Search the archive |
| any | `rl normalize` | Normalize folder names |

Coming from 0.23 or earlier? `processed` is gone: see [Upgrading to 0.24.0](docs/storage.md#upgrading-to-0240).

Typical use:

```bash
rl init ~/Pictures/plenka
rl stock add
rl load
rl stock process
rl scans ~/Desktop/card
rl search balcony
```

Upgrading from a version that stored `roll.toml` files: run `rl migrate --dry-run`, then `rl migrate`. See [docs/storage.md](docs/storage.md).

---

## Storage

```text
<archive>
├── .roll
│   ├── roll.db
│   └── backups/
└── 2026/
    └── 05-12/
        ├── 001.jpg
        ├── 002.jpg
        └── contact-sheet.jpg
```

- `roll.db` — rolls, stock and autocomplete dictionaries (SQLite)
- `backups/` — copies made by `rl backup`
- `2026/05-12/` — the scans folder of one roll, created by `rl scans`

Everything lives inside the archive. The application can be removed or reinstalled without affecting your data. `rl backup` copies the database, `rl export` writes the metadata as TOML text. Neither copies scans: back up the whole archive folder for that. Details: [docs/storage.md](docs/storage.md).

---

## Local archive

Run `rl web` after initializing an archive. Roll opens the default browser on this computer. The archive lists archived rolls: search by camera, film or tags, group rolls by year and zoom into a sheet. Tag changes are saved to the archive database at once, and edits made with the CLI show up after a reload.

A film has a name, a nominal ISO and a format, shown as `Kodak Portra · ISO 400 · 120`. Choose **Fridge** to keep film stock, load a position into a camera, see what is in your cameras, what is being processed, what failed and how much of each film you have shot. **Equipment** lists your cameras, lenses and adapters, shows which lenses fit which cameras and adds new ones; a camera's name opens its page with its lenses and rolls, a lens's name its page with its cameras, note and rolls. **Add roll** creates a roll without stock or imports a folder of scans. On a roll page, edit its fields, tags and features, change its status, add scans or build a missing contact sheet.

Choose **Add roll → Import scans** to preview one folder of scans. Fill in the metadata and check the preview before confirming. External scans are copied. Original files stay where they are.

[Archive preview](docs/images/web-archive.jpg) · [Roll detail](docs/images/web-detail.jpg) · [Mobile layout](docs/images/web-mobile.jpg) · [Import rules](docs/reference.md#local-web-interface)

Stop the server with Ctrl+C. No internet connection or frontend build is needed.

## Web catalog on a server

`rl serve` runs the catalog on a server: people sign in with Telegram, and each gets a private catalog. The server keeps the database and contact sheets only: the browser reads your JPEG or TIFF scans, draws the contact sheet and sends that image. `rl publish` moves an existing catalog there with its UUIDs, stock, cameras and sheets. A server can ask its users to share [usage analytics](docs/analytics.md); the CLI and `rl web` never send any. [Deployment](docs/deployment.md)

## Contact sheets

Add scans to a roll with `rl scans PATH`: once its contact sheet is complete, the roll is archived. You can also copy scans into the folder of a processing or archived roll; its sheet is built, and its status stays as it is. Archive commands check for missing or outdated sheets on startup. To see updates as you copy files, leave the watcher running in a terminal.

```bash
rl sheet
rl sheet ~/Pictures/plenka/2026/05-12
rl sheet --force
rl sheet --watch
```

Each roll gets a single `contact-sheet.jpg` next to its scans. You can open it in any image viewer or delete it and let Roll rebuild it. The scans stay untouched.

[Example with synthetic frames](docs/images/contact-sheet.jpg) · [Formats and update rules](docs/reference.md#contact-sheets)

## Documentation

- `docs/_index.md` — start here
- `docs/getting-started.md` — project scope and first flows
- `docs/storage.md` — migration, scans folders, recovery and backups
- `docs/architecture.md` — file map and command effects
- `docs/reference.md` — terminology and exact rules
- `docs/development.md` — setup and checks
