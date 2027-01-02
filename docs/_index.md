# Documentation

Start here:

| Doc | What it answers |
|---|---|
| [Getting Started](getting-started.md) | What the tool does and how to begin |
| [Editing](editing.md) | How to update metadata and run batch changes |
| [Architecture](architecture.md) | What files exist, what commands read and write, how the archive is structured |
| [Reference](reference.md) | Exact terms, behavior, and rules |
| [Storage](storage.md) | Migration from TOML, scans folders, recovery, backups |
| [Deployment](deployment.md) | Running the web catalog on a server: deploy, migrate, update, roll back, restore |
| [Deploying schema 6](deploy-schema-6.md) | One-time checklist: rehearsal, stopping every writer, backup, comparing the data, going back |
| [Analytics](analytics.md) | What `rl serve` reports to PostHog, about whom, and how to check, read and delete it |
| [Smoke test](smoke-test.md) | The user scenario to check by hand or by an agent on an isolated `rl serve` |
| [Development](development.md) | Setup, checks, and CI |
| [SQLite storage design](design-sqlite-storage.md) | Design of the SQLite storage: data model, locking, folder moves |
| [Multi-user server design](design-multi-user.md) | Telegram login, a catalog per user, the admin API for cockpit |
| [Equipment design](design-equipment.md) | Cameras, lenses, adapters and mounts; lenses on rolls; Shelf renamed Fridge |
| [Web-first architecture design](design-web-first.md) | Borders of Core, web and CLI; migrations, types and validation; steps and dependencies of #35 |

If you are new to the tool, read [Getting Started](getting-started.md) first, then [Editing](editing.md) and [Architecture](architecture.md). Use [Reference](reference.md) when you need exact rules.
