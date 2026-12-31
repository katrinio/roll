# Equipment and Fridge design

Roll grows from a film archive into a personal space for analog photography: **Archive** for shot rolls, **Fridge** for film and its lifecycle, **Equipment** for cameras, lenses and adapters.

Status: agreed and implemented. Schema 5 later replaced the Fridge sections In the camera and Not in the archive with Loaded, Processing and Failed. Schema 4 and export format 3 added the macro mark, the note and the page of a lens, and ranges and decimal commas to the normalization; [reference.md](reference.md) and [storage.md](storage.md) describe the current state.

## Requirements

- Cameras become part of Equipment, next to lenses and adapters. Mounts are a compatibility reference, not a page.
- A camera has a fixed or an interchangeable lens. A lens is its own item and works with any camera.
- An adapter is its own item. It makes a lens fit a camera with another mount.
- A roll can name several lenses. Lenses are optional and never per frame.
- Compatibility suggests, it never blocks a save.
- Shelf becomes Fridge, with every block it has now.
- Existing cameras and rolls keep working with no new field filled in. Nothing is guessed about their lenses or mounts.
- Each user's equipment stays in their own `roll.db`.
- A failed migration is recovered from the automatic backup.

## Data model

One additive migration, `schema/0003_equipment.sql`. No existing row is rewritten.

```mermaid
erDiagram
  mounts ||--o{ cameras : "mount_id"
  mounts ||--o{ lenses : "mount_id"
  mounts ||--o{ adapters : "lens_mount_id"
  mounts ||--o{ adapters : "camera_mount_id"
  cameras ||--o{ rolls : "camera_id"
  rolls ||--o{ roll_lenses : ""
  lenses ||--o{ roll_lenses : ""
```

| Table | Fields | Rules |
|---|---|---|
| `cameras` | + `interchangeable INTEGER` | `NULL` not set, `0` fixed, `1` interchangeable. Existing cameras get `NULL`. |
| `cameras` | + `mount_id INTEGER` | References `mounts`, `NULL` allowed. |
| `mounts` | `id, name, key` | A dictionary like `keywords`. Entered only in equipment forms, with autocomplete. |
| `lenses` | `id, name, focal, aperture, mount_id, key` | `name` is required and cannot contain `·`. `focal` and `aperture` are optional free text. `key` is the folded label, so a lens named by its label is found however it was split. |
| `adapters` | `id, name, key, lens_mount_id, camera_mount_id` | Both mounts required and different. The form fills the name, `M42 → Nikon F`, and it can be changed. |
| `roll_lenses` | `roll_id, lens_id` | Like `roll_features`: `ON DELETE CASCADE` for the roll, `RESTRICT` for the lens. |

- **Lens label:** `Asahi Super-Takumar · 50mm · f/1.4`; missing parts are left out, as in `films.LABEL`. Two `Asahi` lenses with different focal lengths are different lenses.
- **Light normalization:** `50`, `50mm`, `50 mm` → `50mm`; `28-70` → `28-70mm` (an ASCII hyphen, so a typed search matches); `1.4`, `f1.4`, `f/1.4` → `f/1.4`. Anything else is kept as typed.
- **Compatibility** is computed, never stored, by one function in the equipment service:
  - *direct*: lens mount equals camera mount;
  - *via adapter*: an adapter goes from the lens mount to the camera mount;
  - *unknown*: a mount is missing or no adapter fits.

  Chains of two adapters are not considered.
- `dictionaries.REFERENCES` gains `mounts`. No command renames or merges dictionary values yet; `dictionaries.merge` refuses to merge two mounts that one adapter joins. Lenses have labels like films and stay out of the generic dictionaries.

## User scenarios

### Equipment page

Replaces Cameras. Three blocks: Cameras, Lenses, Adapters. An empty block shows one line with its add button.

- **Camera card:** name, `Nikon F · interchangeable`, roll count, link to the archive filtered by it. A camera with the lens type not set shows `Lens type not set` with **Fixed** and **Interchangeable**. ••• → **Edit**.
- **Add camera:** name and an **Interchangeable lens** switch, off by default, so a compact is one click. On, it shows **Mount**.
- **Lens card:** label, mount, `Fits FM2, F3 · via adapter: EOS 5`, roll count, link to the archive filtered by it.
- **Add lens:** name, optional focal length, aperture and mount.
- **Add adapter:** lens-side mount and camera-side mount; the name is filled in.
- **Camera page:** the camera name opens `#camera/<name>` with its lens type, the lenses that fit it and all its rolls.
- **Linking without mount names:** the mount fields of cameras and lenses are a list of mounts labelled with their cameras, cameras without a mount, and **Other mount…**. Choosing a camera without a mount links both through a mount named after it (`Pentax KM mount`).

### Lenses on a roll

In **Load into camera**, **Roll without stock**, **Import scans** and **Edit roll**:

| Camera | Lens field |
|---|---|
| Fixed | hidden |
| Interchangeable | **Lenses**, a checkbox per lens, optional; new lenses are added in Equipment |
| Not set | a quiet line `Lens: Fixed · Interchangeable`; the answer is saved to the camera and never asked again. No answer saves the roll as usual. |

- The picker lists direct fits first, then fits via an adapter (`via M42 → EF`), then all other lenses. Any lens can be chosen.
- A roll that has lenses always shows the field. Changing the camera never removes lenses.
- Lenses show in the roll card's technical line (`FM2 / 50mm f/1.4, 105mm / Portra 400`), on the roll page and in archive search. They stay out of the contact sheet title: a new title would change every sheet's signature and rebuild them all.

### Fridge

Shelf is renamed Fridge in the interface and the docs. Its blocks stay: Available film, In the camera, Not in the archive, Film statistics. That is the film's lifecycle. `#shelf` keeps working as an alias of `#fridge`. The CLI `rl stock` and the internal names (`/api/stock`, `loadShelf`) do not change.

### CLI

Read only in this release: lenses in `rl search`, `--lens` in `rl search` and `rl batch`, a by-lens block in `rl stats`, lenses, mounts and adapters in `rl vocab`, which only lists values. `rl load` does not ask for lenses. Equipment is edited in the web.

## Export and import

The export (`legacy.py`, `FORMAT = 1`) writes dictionaries as plain text, which cannot hold camera attributes, lens details or adapters.

- `FORMAT = 2` adds `equipment.toml`: mounts, cameras with a lens type or mount, lenses, adapters. A missing key means "not set"; a fixed lens is `interchangeable = false`. Cameras without either stay only in `vocabulary/cameras.txt`. A roll gains `lenses`, a list of lens labels; a `lenses` list in an older `roll.toml` is read the same way. The manifest counts equipment as `equipment.<kind>`.
- `rl import` reads formats 1 and 2. Format 1 imports as today: cameras get `NULL` attributes. An archive with only equipment is not empty and refuses an import.
- `verify` compares the new data too, so an import that loses equipment fails.
- `rl publish` copies `roll.db` and needs no change.

## Migration and recovery

- `db.connect` copies the database to `.roll/backups/roll-<time>-v2.db`, then applies `0003` in one `BEGIN IMMEDIATE` transaction. A failure rolls the migration back and leaves v2.
- The migration only adds tables and nullable columns. Old rolls and cameras need nothing filled in.
- An older Roll refuses a v3 database. Going back means the v2 backup, as for every schema change. On the server, `backup.sh` runs before the deploy and the schema check of `deploy.sh` covers every user catalog.
- Before the first run on the real archive, run the new version on a copy made with `rl backup`.
- Isolation: every new table lives in the user's own `roll.db`. There is no shared equipment catalog.

## Risks

| Risk | Answer |
|---|---|
| Export loses equipment | Format 2 and `verify` over the new data; round-trip test |
| Merging mounts leaves an adapter `M42 → M42` | Refuse the merge with a clear message; never delete the adapter silently |
| Merging cameras with different attributes | The target keeps its own |
| Rollback after the migration | The automatic v2 backup |

## Decisions

| Decision | Reason | Rejected |
|---|---|---|
| Rename Shelf to Fridge with all its blocks | In the camera and Not in the archive are the film's lifecycle | Move them to Archive as "In progress" |
| Lens = name + optional free-text focal and aperture, light normalization | Simple to enter, still sortable, no `50`/`50mm` duplicates | Everything in the name: no analysis by focal length. Strict numeric fields: zooms and odd notations do not fit |
| Compatibility suggests, never blocks | Adapters and odd combinations are common in film | Refuse incompatible lenses |
| Adapters are equipment, not linked to rolls | They explain compatibility; analysis by adapter is of little use. `roll_adapters` can come later as an additive migration | A roll field for adapters now |
| No adapter chains | Rare in practice, costly to search | Paths through several adapters |
| Lens type `NULL / 0 / 1`, asked when first needed | Nothing is guessed; old records need no upfront work; compacts never see a lens field | Mark every old camera before use. Treat unknown as interchangeable |
| Mounts are a dictionary without a page | They are a reference for compatibility | A mounts page |
| Separate tables for cameras, lenses, adapters | `rolls.camera_id` and the dictionaries stay as they are | One `equipment` table with a `kind` column: a large migration for no gain |
| CLI read only in this release | Equipment editing is a form-shaped task | Lens prompt in `rl load` |
| Link a lens to a camera through a mount named after the camera when nobody knows the mount | One mount per camera group still links every lens and adapter; no new table | A direct lens ↔ camera table: every new camera needs every lens marked again |
| Lenses stay out of the contact sheet title | A new title rebuilds every sheet | Show lenses on the sheet |

## Plan

Each step ships on its own and updates `architecture.md`, `reference.md`, `storage.md` and the README where it changes them.

1. **Fridge.** Rename in the interface, `#fridge` with the `#shelf` alias, docs. *Accept:* no "Shelf" in user-visible text; old links open the Fridge.
2. **Schema and services.** `0003_equipment.sql`; an equipment service for cameras, lenses, adapters, mounts and compatibility; `REFERENCES`; export format 2 and import of 1 and 2; `rl vocab`. *Accept:* a v2 database upgrades with a backup and unchanged rolls; export → import round-trips equipment; format 1 still imports; merging mounts into an `M42 → M42` adapter is refused.
3. **Equipment page.** Cameras with lens type and mount, lenses, adapters, compatibility on lens cards. *Accept:* add and edit each kind; a not-set camera is marked once by one click.
4. **Lenses on rolls.** Every roll form, the picker order, cards, roll page, archive search. *Accept:* a fixed camera shows no field; a not-set camera asks once; any lens can be saved; changing the camera keeps lenses.
5. **CLI.** `--lens` in `rl search` and `rl batch`, `rl stats` by lens. *Accept:* filters match the web search.

## Open questions

- Renaming a mount (`Pentax KM mount` → `Pentax K`). The service exists (`dictionaries.rename`); renaming to an existing mount needs a merge.
