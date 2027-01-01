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

Run the scenarios in order, in one session. All are required, at a width of 1280 px. 5, 6 and 7 are also required at 390 px.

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

## 7. Replace a contact sheet

- **Needs.** 4 and 6.
- **Do.** The roll from step 6 got the wrong scans. Open it and replace its contact sheet with `lab-scans`. Do not reload the page. Then go to the archive and back to the roll.
- **Expect.** The page shows 12 frames instead of 8 right after saving, and so does the archive. Same `id`, still one roll for it.

## 8. Two rolls of one day

- **Needs.** 6.
- **Do.** Import `old-scans-2019` once more as a new roll with another name and the date of the roll from step 6. Go to the archive without a reload, then reload it.
- **Expect.** The new roll stands before the older one of that day, both before and after the reload.

## 9. A page that is out of date

- **Needs.** 1. Two windows of the same session.
- **Do.** Load a film into a camera. In the first window prepare the import of `lab-scans` for it, but do not save. In the second window move this roll to processing. Save in the first window, read what it says, and finish the import there.
- **Expect.** The first save is refused and names the new status. Nothing is saved, and the scans stay chosen. The second attempt puts the contact sheet on the same `id`, `status` `archived`.

## 10. Leave in the middle, and a long name

- **Needs.** An open session.
- **Do.** Choose `lab-scans` for import, type in a field and go to another page at once, then come back. After that load a new film with a name of 500 characters into a camera and add `lab-scans` to that roll.
- **Expect.** No error on any page, and nothing saved by leaving. The roll with the long name takes the scans and is archived.
