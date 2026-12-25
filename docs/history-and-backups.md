# History & backups

Two things a cell needs the morning after something went wrong: a record of
what happened, and a copy of what the controller held before it did.

| Surface | Route | What it is |
|---|---|---|
| Alarm history | `GET /api/v1/alarms` | one row per latched fault, kept across restarts |
| Fault Pareto | `GET /api/v1/alarms/summary` | faults by code over a period |
| Command history | `GET /api/v1/history` | every command and state change, by cursor |
| Motion history | `GET /api/v1/history/motion` | only what moved the arm, with the pose it started from |
| Backups | `GET /api/v1/backups` | kept, hashed copies of the controller |
| Restore | `POST /api/v1/backups/{id}/restore/plan`, `.../restore` | put programs and point tables back, approved each time |

!!! danger "None of this is a safety function"
    A history is written after the fact by a process that can itself stop, and
    a backup protects data, not people. Nothing here is an emergency stop. The
    only emergency stop is the physical button wired per ISO 13850. See
    [`SAFETY.md`](safety.md).

---

## The durable history

Everything below is kept in one SQLite file, `records.sqlite3`, in
`server.data_dir`. Nothing has to be switched on.

### Alarms

A fault used to exist only as an edge on the event stream: if nobody was
subscribed, it was gone. Now every latched fault becomes one row:

```json
{
  "id": 12, "code": "1/22", "main": 1, "sub": 22,
  "text": "…the meaning from the code table…", "known": true,
  "raised_at": 1765408000.2, "cleared_at": 1765408031.9, "duration_s": 31.7,
  "active": false,
  "how_seen": "latched",
  "how_cleared": "reset through the gateway by panel",
  "recording": "fault-20261210-230640.jsonl",
  "context": {
    "joints": [...], "tcp": [...],
    "program_state": 2, "loaded_program": "paint_rows",
    "commands_before": [
      {"event": 412, "seconds_before": 1.8, "kind": "motion.jog", "actor": "panel"}
    ]
  }
}
```

- `context` is the arm's pose and program at the moment the fault latched, and
  the commands of the 30 seconds before it. `recording` is the flight-recorder
  dump taken for it (the last minute of 10 Hz telemetry).
- `how_cleared` tells a reset sent through the gateway apart from one made at
  the pendant.
- A fault that is already latched when the gateway starts is recorded
  (`how_seen` says so). One that cleared while the gateway was down is closed
  with that reason rather than left open forever.
- `known: false` means the code is not in the table FWS ships. The row is
  still kept with its raw numbers; a newer firmware's codes are recorded
  before anyone has documented them.

`GET /api/v1/alarms/summary?days=30` ranks codes by how often they latched and
adds the total time each one held the cell. Alarm rows are never trimmed.

### Command and motion history

`GET /api/v1/history` is the audit trail (`source: "command"`) and the state
changes the gateway notices (`source: "edge"`: fault latched and cleared,
program state, telemetry up and down) in one sequence. It does not depend on
`[audit] file`.

Read it with a cursor: pass the largest `id` you have seen as `after` and you
get only newer rows. Ids never repeat and never go backwards across a restart,
so a consumer that stores one integer cannot miss or double-read a row.

```bash
curl -s 'localhost:8000/api/v1/history?after=412&limit=500'
curl -s 'localhost:8000/api/v1/history?kind=program'      # one family
```

`GET /api/v1/history/motion` keeps only what could move the arm — jogs, moves,
program runs, stops, enable, mode and speed changes. Each of those rows carries
`data.at`, the joints and TCP the arm was in when the command was accepted, so
a jog reads as "from here, by this much, asked by this client".

The history records what the gateway accepted and sent. It does not record
reads, and it does not see motion commanded from the pendant.

`[records] max_events` (default 200 000) bounds the event table; the oldest
events go first. Writes never slow a command: they are queued and written by
one thread, and rows lost to a failing disk are counted in
`GET /api/v1/system/health` under `records`.

---

## Backups

A backup is a directory in `server.data_dir/backups/`:

```
20261210-231921/
  manifest.json                        what it is, and a hash of everything
  controller/fr_user_data.tar.gz       programs, point tables, user files
  controller/alldatasource.tar.gz      the controller's configuration
  gateway/poses.json  programs.json  settings.json
```

**Taking a backup only reads the controller.** It makes the same two
prepare-and-download calls `GET /api/v1/backup/{kind}` has always made, and
writes nothing back. Firmware, the OS, API keys and passwords are never
included.

The manifest lists every program and point table with its own sha256, so
"what changed since Tuesday" is a comparison of two small files:

```bash
curl -s -X POST localhost:8000/api/v1/backups          # take one now
curl -s localhost:8000/api/v1/backups                  # what is kept
curl -s localhost:8000/api/v1/backups/20261210-231921/diff
curl -s localhost:8000/api/v1/backups/20261210-231921/programs/paint_rows.lua
curl -s localhost:8000/api/v1/backups/20261210-231921/verify
```

**Only changes are stored.** The archive bytes differ on every download (tar
and gzip stamp the time), so FWS compares the files inside. If nothing
differs from the last complete backup, no new copy is written and the existing
one is marked verified again. `[backup] ignore_changes_in` names files the
controller rewrites by itself (logs); they are backed up but do not count as a
change. What these archives contain is not documented by the vendor and can
differ by firmware — `GET /api/v1/backups/{id}?tree=true` shows every member,
so the list can be tuned to what your controller actually rewrites.

**A firmware that will not produce one of the two archives still gets the
other.** The backup is stored, marked `complete: false`, and says what is
missing and why.

### On a schedule

```toml
[backup]
enabled = true
every_hours = 24
keep = 30
```

- Counted from the last attempt, so a cell that is powered down overnight
  catches up when it is switched on.
- **Started only when the controller says that no program is running.**
  Building the archive loads the controller for several seconds; whether
  that can disturb a running program has not been measured. So a pass is
  skipped while a program is running or paused, and also when the
  controller did not say: no answer, an answer that cannot be read, or a
  state FWS does not know. A fresh status frame that says running or paused
  skips the pass without asking. The question is asked with the short
  background timeout (0.4 s), and again a minute later.
- A skipped pass is neither an attempt nor a failure. `status.skipped` in
  `GET /api/v1/backups` says why, since when, how many passes in a row, and
  when the controller is asked again. It is `null` once a backup was tried.
- A failed attempt is retried within the hour. `GET /api/v1/system/health`
  warns when the last good backup is more than twice the schedule old, and
  when no backup was made yet and passes were skipped for that long.
- A backup asked for with `POST /api/v1/backups` is not bound by this. It
  is refused while a program is running or paused unless `while_running` is
  set, and it is made when the state could not be read.
- `keep` counts stored versions, not nights. Pinned backups never count and
  are never dropped (`PUT /api/v1/backups/{id}/pin`).

Copy the directory off the Pi as well. A backup that lives only on the SD card
next to the robot protects against a dead controller, not a dead Pi; every
file can be fetched with `GET /api/v1/backups/{id}/files/{path}` and checked
against the sha256 in the manifest.

---

## Restore

Restore is narrow and slow on purpose.

- **Only Lua programs and point tables go back**, through the transfer paths
  the gateway already uses and reads back. The archives themselves are never
  uploaded: on upload, those file types mean firmware.
- **Nothing is ever deleted.** A restore writes the files it lists and leaves
  everything else on the controller alone.
- **Every restore is approved separately.**

It takes two calls.

**1. Plan.** Compares the backup with the controller as it is now and changes
nothing:

```bash
curl -s -X POST localhost:8000/api/v1/backups/20261210-231921/restore/plan \
     -H 'content-type: application/json' \
     -d '{"programs": ["paint_rows.lua"]}'
```

The answer lists each file with what the controller holds now and what would
happen: `nothing: already identical`, `create`, or `OVERWRITE`. It also warns
when a file looks like the loaded program or is a point table.

Making a plan writes a 6-digit approval code **on the gateway host only**: in
its log, and in `backups/restore-approval.json` (mode 0600) in the data
directory. The API never returns it. Reading it takes access to the cell's own
computer, and that is the approval.

**2. Apply.** Within 10 minutes, with the `config` and `program` control locks:

```bash
curl -s -X POST localhost:8000/api/v1/backups/20261210-231921/restore \
     -H 'content-type: application/json' -H "X-FWS-Control-Token: $TOKEN" \
     -d '{"plan_id": "…", "approval_code": "123456",
          "approved_by": "Alex", "reason": "bad edit on the pendant",
          "confirm": true}'
```

Before anything is written, FWS:

1. refuses if a program is running or paused, or if the program state cannot
   be read;
2. checks the code — three wrong codes cancel the plan, and a plan is used
   once;
3. takes a fresh backup of the controller's current state and pins it, so what
   is about to be overwritten can itself be restored;
4. refuses if the controller changed after the plan was made.

Then it writes each file, downloads the controller's files again, and compares
hashes. `read_back: "confirmed"` means the bytes on the controller match the
backup; anything else is reported as a failure, with which files were written
and which were not. The restore is in the audit trail and the durable history
with who approved it and why.

A restore changes what the arm will do the next time a program runs. Validate
the restored program and run it slowly the first time.

Set `[backup] restore_enabled = false` to switch restore off entirely. A
read-only gateway (`server.read_only`) never restores and cannot take a
backup on request, but its schedule still runs, because a backup commands
nothing.
