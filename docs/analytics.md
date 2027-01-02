# Analytics

`rl serve` can report which features people use to PostHog Cloud in the EU. The CLI and `rl web` never report anything. Code: `src/roll/web/analytics.py`.

## Who is counted

Events are sent only when all of this is true:

- `ROLL_POSTHOG_KEY` is set. Without it analytics is off and nobody is asked.
- `ROLL_OWNER_TELEGRAM_ID` is set. Without it the owner could not be left out, so analytics stays off and the log says so.
- The user is not the owner and not in `ROLL_ANALYTICS_EXCLUDE`. These accounts never see the question.
- The user chose **Allow**. The footer changes the answer; a refusal works from the next request.

An existing user is asked on their next visit. `analytics_started` carries the time of the consent, never the registration date, and `catalog` says whether there was anything before it: `empty` or `in_use`. Registrations are in cockpit, not in PostHog. Cockpit also shows each user's answer, read-only, through the [admin API](design-multi-user.md#admin-api).

## What is sent

The server sends every event, after the change is saved. The browser talks only to Roll and reports what the server cannot see through `POST /api/usage`, which accepts fixed words only. There is no PostHog script, autocapture, session replay or cookie.

| Event | When | Properties |
|---|---|---|
| `analytics_started` | first consent | `catalog`: empty, in_use; `rolls_total` |
| `visit_started` | consent, or the first request after 30 minutes without one or after a restart of Roll | |
| `signed_in` | Telegram sign-in of a user who agreed earlier | |
| `equipment_added`, `equipment_edited` | Equipment forms | `kind`: camera, lens, adapter |
| `film_stocked` | film added to the fridge | `quantity`; `method`: form, plus_one |
| `stock_edited` | quantity, note or film of a stock position changed | `fields`: names only |
| `roll_created` | a film loaded, or a sheet imported | `method`: stock, manual, import; `source`: new, fridge; `new_camera`; `lenses_count`; `rolls_total` |
| `roll_lifecycle_transition` | a film moved from one status to another | `from_status`, `to_status`: available, loaded, processing, archived, failed; `trigger`: button, sheet |
| `roll_edited` | roll form, tag buttons or the editor of the Fridge | `fields`: names only; `place`: form, tags, fridge |
| `sheet_prepared` | the browser has read the scans | `outcome`: ready, no_files, unreadable, too_large; `format`: jpeg, tiff, mixed |
| `contact_sheet_saved` | sheet stored | `method`: import, attach, replace |
| `save_failed` | saving a roll or a contact sheet ended in an error the user sees | `operation`: stock, manual, import, attach; `reason`: validation, conflict, server, browser, network |
| `section_opened` | a page opened, also by Roll after a roll is created; `load`: a film of the Fridge chosen to load, on its card or in **Add roll**; `new`: the form for a film that is not there | `section` |
| `archive_searched` | typing stopped for 2 seconds, or a filter or group chosen | `tool`; `field`; `found` |
| `settings_menu_opened` | the menu **Settings** in the header opened, each time, by mouse, touch or keyboard | |

- `source` of `roll_created` arrives with the first release after 0.26.0: `fridge` when the film came from the stock, `new` when it did not. `stock` is always `fridge`, `manual` always `new`, `import` can be either. Older events have no `source`. That means **unknown**, never `new`: for them only `method` `stock` tells that the stock was used.
- An import that makes a roll sends `roll_created` and `contact_sheet_saved` with `method` `import`. Scans imported into a roll of the Fridge make no roll: they send `contact_sheet_saved` with `attach` or `replace` and the steps of the status, like a sheet added on the roll page. Repeating the request that created a roll, or the import into a roll of the Fridge, sends nothing. Saving the same sheet again for a roll in the archive counts as another `replace`. `too_large` comes at saving, after `ready`, and sends no `save_failed`.
- `roll_lifecycle_transition` is one step. A sheet added to a loaded roll passes two stages and sends two events, `loaded → processing` and `processing → archived`, both with `trigger` `sheet`. A repeated click, a refused step and an outdated page send nothing. A failed film from stock is `available → failed`, a restored one `failed → available`.
- Loading a film and importing a roll are **not** transitions: `roll_created` alone counts them. For `available → loaded` count `roll_created` with `method` `stock`; a roll of the method `import` starts as archived, also one with `source` `fridge`, which is no transition either.
- `film` in `fields` of `stock_edited` and `place` `fridge` of `roll_edited` arrive with the editor of the Fridge, in the first release after 0.29.0. A film corrected for all its uses is one event, of the card it was edited on.
- `exposure_index` in `fields` of `roll_edited` arrives with the first release after 0.31.0. Only this name is sent, never the number.
- Deleting a film or a roll sends nothing. `rolls_total` on the person goes down only with the next roll.
- What a user writes about a failed film is never sent, not even whether they wrote anything.
- Retired in 0.24.0: `roll_status_changed` (`to`: loaded, processed, failed; `trigger`). Its data stays in PostHog and is not comparable with the new event: `processed` covered both processing and archived.
- The start of a roll is `section_opened`: `load` for `stock`, `new` for `manual`, `import` for `import`.
- The moment of `load` and `new` in `section_opened` changed with the first release after 0.26.0. Before it, `new` was every visit to the page **Roll without stock**, and `load` only the form on a card of the Fridge. Now **Add roll → Load into camera** has both ways: it sends `load` when a film of the Fridge is chosen, `new` when the form for a new film is shown, and nothing until then. So **`new` may fall and `load` may rise after the release. That is the new definition, not lower engagement.** Do not compare either value across the release; compare `roll_created` with `method` `stock` and `manual` instead, which did not change.
- `settings_menu_opened` arrives with the first release after 0.30.0. Loading a page, closing the menu and **Sign out** in it send nothing. Until the menu has settings, most openings are on the way to **Sign out**, so the event does not show interest in settings yet.
- In the same release **＋ Add roll** moved from the header of every page to the Archive. The events of adding a roll keep their meaning, but `section_opened` with `load`, `new` and `import` may change because the way there did.
- `reason` of `save_failed`: `validation`: input refused; `conflict`: changed or used meanwhile, or another task holds the catalog; `server`: a failing disk, database or server; `browser`: the page could not make the sheet; `network`: no answer. The server names the reason with a fixed code, the text of the error is not sent. A required field left empty is stopped by the browser and not counted.
- Events of the browser are sent once, without a queue. When the connection is lost, some of them, `network` above all, never reach PostHog, so that count is too low.
- `rolls_total` counts rolls, not stock, and includes rolls made before the consent. It is also kept on the person.
- `distinct_id` is `analytics_id`, a random UUID made at the first consent. It is not the user's id.
- `EVENTS` lists every event and property; the last step before sending drops the rest, including the operating system and Python version the SDK adds. A new property must be added there and to the table.
- `$geoip_disable` is set on every event, and PostHog sees the address of the server only.
- Never sent: names, Telegram IDs, films, cameras, lenses, tags, notes, comments on failed films, dates of rolls, file names, search text, chosen filter values, addresses of pages, error texts.

The data is pseudonymous, not anonymous: with a few users the times alone can tell who it was. PostHog keeps events for a year on the free plan. The person profile (`analytics_id` and `rolls_total`) has no term: it stays, also after a refusal, until the owner [deletes it](#delete-a-users-data). The consent panel says both.

PostHog being slow or down does not delay Roll. Events wait in memory, are tried twice and then dropped. A stop waits for them up to 3 seconds.

## Check it with a test account

1. Leave the test account out of `ROLL_ANALYTICS_EXCLUDE`, sign in with it and choose **Allow**.
2. Use Roll and compare **Activity** in PostHog with the table above.
3. Delete that person with their events, add the Telegram ID to `ROLL_ANALYTICS_EXCLUDE` and restart the deployed version with it, in `/home/katrin/projects/roll`: `ROLL_TAG="$(cat .roll-current)" scripts/compose.sh up -d --no-build roll`.
4. Reload Roll: the footer no longer mentions analytics, and nothing new arrives.

## Ask again

After a change of the consent text, clear the answer of those who agreed to the old one. The panel comes back on their next page load and nothing is sent until they answer. The id stays, so a new consent sends no second `analytics_started`.

```sh
sqlite3 /srv/data/roll/auth.db "UPDATE users SET analytics_consent = NULL, analytics_consent_at = NULL WHERE analytics_consent = 1;"
```

## Delete a user's data

On the VPS, find the id, delete the person **with events** in PostHog, then forget the id. A deleted id must not be used again; a new consent makes a new one.

```sh
sqlite3 /srv/data/roll/auth.db "SELECT analytics_id FROM users WHERE username = '<name>';"
sqlite3 /srv/data/roll/auth.db "UPDATE users SET analytics_consent = 0, analytics_id = NULL WHERE username = '<name>';"
```

## Queries

With a handful of users, read the events of each person and absolute numbers, not percentages. For the SQL editor of PostHog:

```sql
-- People: the last visit, how often, how many rolls
SELECT person_id, max(timestamp) AS last_seen, countIf(event = 'visit_started') AS visits,
       argMax(event, timestamp) AS last_event, any(person.properties.rolls_total) AS rolls
FROM events GROUP BY person_id ORDER BY last_seen DESC
```

```sql
-- Visits in weeks 0, 1, 2, 4 and 8 after the consent
SELECT person_id, countIf(week = 0) AS w0, countIf(week = 1) AS w1, countIf(week = 2) AS w2,
       countIf(week = 4) AS w4, countIf(week = 8) AS w8
FROM (
  SELECT e.person_id AS person_id, intDiv(dateDiff('day', s.started, e.timestamp), 7) AS week
  FROM events AS e
  JOIN (SELECT person_id, min(timestamp) AS started FROM events
        WHERE event = 'analytics_started' GROUP BY person_id) AS s ON s.person_id = e.person_id
  WHERE e.event = 'visit_started'
) GROUP BY person_id
```

```sql
-- Use of features: people and times
SELECT event, uniq(person_id) AS people, count() AS times FROM events GROUP BY event ORDER BY people DESC, times DESC
```

```sql
-- The first time of each step, per person
SELECT person_id, event, min(timestamp) AS first_time FROM events
WHERE event IN ('analytics_started', 'equipment_added', 'film_stocked', 'roll_created', 'sheet_prepared', 'contact_sheet_saved')
GROUP BY person_id, event ORDER BY person_id, first_time
```

```sql
-- Film lifecycle: people and times for each step
SELECT properties.from_status AS from_status, properties.to_status AS to_status, properties.trigger AS trigger,
       uniq(person_id) AS people, count() AS times
FROM events WHERE event = 'roll_lifecycle_transition'
GROUP BY from_status, to_status, trigger ORDER BY times DESC
```

```sql
-- Imports by source; events before the property are unknown, not new
SELECT coalesce(properties.source, 'unknown') AS source, uniq(person_id) AS people, count() AS times
FROM events WHERE event = 'roll_created' AND properties.method = 'import'
GROUP BY source ORDER BY times DESC
```

```sql
-- Failed and restored films, per person
SELECT person_id, countIf(properties.to_status = 'failed') AS failed,
       countIf(properties.from_status = 'failed') AS restored
FROM events WHERE event = 'roll_lifecycle_transition'
GROUP BY person_id ORDER BY failed DESC
```

Charts of `roll_status_changed` end at the release of 0.24.0: add an annotation with its date, and build new ones on `roll_lifecycle_transition`.
