## What

<!-- What changes, in a sentence or two. Name the routes, settings or pages a user would notice. -->

## Why

<!-- What was wrong or missing, and how it was found. If a robot showed it, name the arm and its robot software. -->

## Safety note

<!-- Needed when the change touches the driver's refusal list or forbidden calls, the invoker's gating or typed-route ownership, anything named stop, or SAFETY.md. CONTRIBUTING.md has the list under "Safety review". Say what you considered. If none of that is touched, write "Not needed" and why. -->

## Not in this change

<!-- What a reader might expect to find here and will not. -->

## Checks

<!-- What you ran and what it said. Say which of it ran on the simulator only and which on a real arm, and name that arm. -->

- [ ] `pytest -q -n 4`
- [ ] `ruff check fws fws_console tools tests`
- [ ] `mypy fws/protocol fws/driver.py fws/telemetry.py fws/files.py fws/firmware.py fws/frames.py fws/trust.py fws/access.py fws/finite.py fws/status_loss.py`
- [ ] If a route changed: `openapi.json` is regenerated, and "Why" says what changed in it
- [ ] If a user would notice the change: `CHANGELOG.md` has a line for it
