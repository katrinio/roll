# Smoke test

The path of a film through Roll, from the stock to the archive, as a user walks it. The plan names goals and results, not buttons: whoever runs it has to find the way on the page. It follows the template of `production-smoke` in [ai-toolkit](https://github.com/katrinio/ai-toolkit), but runs on an isolated local `rl serve`, never on production.

## Environment

- **Start.** `python -m tests.smoke_server 8790` from the repository, with the `dev` extra installed. It prints the version, the address to open and a folder with two sets of sample scans, `lab-scans` (12 frames) and `old-scans-2019` (8 frames).
- **Account.** The printed address signs in a test account with an empty catalog. Only this server has that address. Telegram is not part of this test.
- **Version.** Printed at the start and shown at the bottom of every page. It comes from git, so between releases also record the commit.
- **State, read-only.** `GET /api/rolls` and `GET /api/stock` in the same browser session. The server writes one JSON line per request to its output.
- **Waiting.** Up to 10 seconds for a page or a save.
- **Scope.** Writes are allowed, only on this server. Use the run name, such as `smoke-0101-1200`, as the name or the note of what you create.
- **Cleanup.** Stop the server with Ctrl+C: the catalog, the scans and the temporary home are deleted. Check that the folder it printed is gone. There is nothing else to remove.

Run the scenarios in order, in one session. All are required, at a width of 1280 px. 5 and 6 are also required at 390 px.

## 1. Stock up

- **Needs.** An empty catalog.
- **Do.** Put three rolls of one film into the stock: a name, ISO 400, 35mm, with the run name as the note.
- **Expect.** The stock shows the film with the quantity 3 and the note. `stock`: one position, `quantity` 3. `rolls`: empty.

## 2. Load a film into a camera

- **Needs.** 1.
- **Do.** Starting from the header of the page, load one of these films into a camera of your choice with today's date.
- **Expect.** The roll opens and is in the camera. Two films are left. `rolls`: one, `status` `loaded`, the film and the note of the stock. Note its `id`.

## 3. Finish shooting

- **Needs.** 2.
- **Do.** The film is shot and goes to the lab. Say so in Roll.
- **Expect.** The roll is in processing, on its page and in the list of films. Same `id`, `status` `processing`, the stock unchanged.

## 4. Add the scans of this film

- **Needs.** 3.
- **Do.** The lab sent `lab-scans`. Starting from the header, make the contact sheet **of the film from step 3**.
- **Expect.** Before saving: 12 scans, a preview, the details of the film without typing them again. After: the same `id`, `status` `archived`, the same film, camera, date and note, `sheet` true. Still one roll, and still two films in the stock.

## 5. Find it in the archive

- **Needs.** 4.
- **Do.** Find the roll in the archive by its film, then by its camera, and open it.
- **Expect.** Each search finds one roll. Its page shows the contact sheet with 12 frames.

## 6. Import old scans

- **Needs.** An open session. Independent of the steps before.
- **Do.** You found `old-scans-2019`. The film was never in Roll, and you do not remember when it was loaded. Make up the film and the camera. Make its contact sheet.
- **Expect.** A new archived roll with 8 frames and today's date. The stock is as it was.
