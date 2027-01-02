<div align="center">

<img src="docs/images/readme-roll-header.png" width="332" alt="Roll logo" />


A quiet space for your film photography archive.

Track film stock, equipment, shooting history, and contact sheets.
Keep your original scans where they belong — with you.

[Join the closed beta](https://forms.gle/fUhbFT5LS5s5q63h8) ·
[Instagram](https://instagram.com/roll.project) ·
[Documentation](docs/_index.md)

![Python](https://img.shields.io/badge/Python-3.15%2B-343430)
![License](https://img.shields.io/badge/License-MIT-343430)
![Status](https://img.shields.io/badge/Status-Beta-b85343)

<img src="docs/images/readme-roll-archive.webp" width="550" alt="Roll Archive with contact sheets, search, and film filters" />

</div>

---

## Why Roll?

Film photography produces a surprising amount of metadata
for a medium that doesn't have EXIF.

Which camera was it?
What film was loaded?
Which lens did I use?
Where are the scans from that particular roll?

These are easy questions until a few months pass.

Roll started as a personal tool to keep track of these details.
The goal is to keep this information next to the archive
instead of in my head.

## Features

### Fridge

Keep track of your film stock, see what's loaded into your cameras,
what's being processed, and what is still waiting in the fridge.

A film has the ISO its maker advertises: one value or a range, such as 100–400.
A roll can also record the exposure index (EI) you chose for it. It is optional.

Choose **Edit** on a card to correct the film name, ISO or format.
Apply the change to this card or to every use of the film, including archived rolls.
If the corrected film is saved already, Roll asks before it joins the two.
Edit a stock position to change its quantity or note, mark one film as failed,
or delete one film or the whole position.

Deleting a roll also removes its uploaded contact sheet on the server.
In a local archive, the scans and contact sheet stay in their folder.

<img src="docs/images/readme-roll-fridge.png" width="500" alt="Fridge with available film stock and a roll in camera" />

### Equipment

Organize cameras, lenses, and adapters.

Keep track of equipment compatibility and the gear used
for individual rolls.

<img src="docs/images/readme-roll-equipment.png" width="500" alt="Equipment catalog showing cameras and lenses" />

### Film lifecycle

Follow each roll through its lifecycle:

Available → In camera → Processing → Archived

A roll can also be marked as Failed at any stage.
Mistakes happen. Occasionally, even before pressing the shutter.

Failed rolls can be restored to their previous stage
without losing their existing metadata.

### Archive

Browse your rolls through contact sheets rather than
individual image files.

Search by film, camera, lens, year, or tags.
Keep shooting notes and technical details alongside your rolls.

<img src="docs/images/readme-roll-detail.webp" width="500" alt="Individual roll with its contact sheet, camera metadata, and tags" />

### Contact sheets

Generate contact sheets from JPEG or TIFF scans
and keep a visual index of your archive.

In hosted mode, contact sheets are generated directly
in your browser. The original scans are not uploaded.

[Example contact sheet with synthetic frames](docs/images/contact-sheet.jpg).

## Your archive stays yours

Roll is not an online photo album or a cloud storage service.

It is an index of your film photography archive.

- Original scans remain under your control.
- Hosted catalogs store contact sheets and metadata,
  not full-resolution scans.
- Local archives remain ordinary directories.
- Metadata is stored in SQLite and can be exported.
- Local usage does not require an internet connection.

The application should be replaceable.
Your archive should not be.

## Getting started

Roll is currently available in three modes.

| Mode | Description |
| --- | --- |
| Hosted | A browser-based catalog, currently in closed beta |
| Local | A web interface running on your own computer |
| Self-hosted | Your own server with private user catalogs |

### Hosted version

Roll is in active development, and access to the hosted
version is currently limited to a small group of testers.

If you shoot film and would like to try it:

**[Join the closed beta](https://forms.gle/fUhbFT5LS5s5q63h8)**

Feedback is particularly welcome at this stage.

### Run locally

Requirements: Python 3.15 or newer.

Install Roll using `uv`:

    uv tool install git+https://github.com/katrinio/roll.git

Initialize your archive:

    rl init ~/Pictures/film

Open the web interface:

    rl web

Your existing photo archive does not need to move anywhere.

### Self-hosting

Roll supports multi-user server deployments with isolated
catalogs and authentication.

See the [deployment guide](docs/deployment.md)
for configuration, deployment, updates, and backups.

### Command-line interface

Roll originally started as a CLI.
The terminal is still there for those who prefer it.

See the [command reference](docs/reference.md)
and [getting started guide](docs/getting-started.md).

## Privacy and analytics

The hosted version supports optional usage analytics
to help understand how the application is used.

The CLI and local web interface do not send analytics.

See [Analytics](docs/analytics.md) for details.

## Built with

`Python` `FastAPI` `SQLite` `Typer` `Pillow` `HTML, CSS, and JavaScript` `Docker` `GitHub Actions`

## Documentation

| Document | Description |
| --- | --- |
| [Getting started](docs/getting-started.md) | Installation and first steps |
| [Editing](docs/editing.md) | Metadata and batch operations |
| [Reference](docs/reference.md) | Commands, terminology, and behavior |
| [Storage](docs/storage.md) | Data structure, migrations, and backups |
| [Architecture](docs/architecture.md) | Internal structure and design |
| [Deployment](docs/deployment.md) | Self-hosting and maintenance |
| [Analytics](docs/analytics.md) | Usage analytics and privacy |
| [Development](docs/development.md) | Development setup and quality checks |

## Development

Roll is an independent, open-source project
built and maintained by [Katrin](https://github.com/katrinio).

It is still evolving. Some things may change as the project
grows and more photographers use it.

Bug reports, feedback, and contributions are welcome.

- [Report an issue](https://github.com/katrinio/roll/issues)
- [Follow the development on Instagram](https://instagram.com/roll.project)

## License

[MIT License](LICENSE)

Copyright © 2026 Katrin Torsunova.
