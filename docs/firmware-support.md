# Firmware support

FWS talks to the controller in raw XML-RPC, and Fairino changes call shapes,
the status frame and Lua between robot software releases. This page says
which releases FWS supports and how that list is kept current.

The data lives in `fws/support_matrix.py`. The gateway serves it:

```bash
curl -s localhost:8000/api/v1/system/support    # whole matrix + this controller
curl -s localhost:8000/api/v1/system/profile | jq .support   # the short form
```

## Status levels

| Status | Meaning |
|---|---|
| `verified` | This exact build runs on one of our arms and FWS was measured against it (status frame, call shapes, Lua, faults). |
| `upgrade_target` | The release we plan to move to. Call shapes known from Fairino's SDK, nothing measured on a robot yet. |
| `documented` | Fairino published an SDK, so call shapes are known. Never run here: usable with care, not supported. |
| `unlisted` | Not in FWS's release table. Only calls that never changed shape are sent. |
| `unknown` | The controller did not report a readable version. |

## Today

| Robot software | Arm | Status | Controller comms-loss stop |
|---|---|---|---|
| 3.8.1.1 | FR20 (sanding) | verified | no |
| 3.8.5.1 | FR5 (painting) | verified | no |
| 3.9.8 | — | upgrade target | yes |
| 3.7.6 – 4.0.2 (others) | — | documented | from 3.9.4 |

Each release's entry lists only what it changes for FWS, the console or
generated programs. Fairino's
[change log](https://fairino-doc-en.readthedocs.io/latest/CobotsManual/version_intro.html)
has the rest.

## Per-firmware facts other code switches on

`support_matrix.facts(version)` and `this_controller.facts` in the route:

- `comms_loss_stop`: the controller can stop the arm by itself when a
  connection drops (`SetRobotStopOnComDisc`, from 3.9.4).
- `program_load`: `full_path` (`/fruser/x.lua`, measured on 3.8) or
  `name_only` (from 3.9.7, per Fairino's change log, not measured).

## Robot software 4.0 and command encryption

Robot software 4.0.0 can encrypt the command protocol. It uses mutual TLS on port 8080 and DTLS on UDP port 20007, both with client certificates. The vendor's 4.0.2 SDK still reaches XML-RPC on 20003 and CNDE on 20005 in plain text. It reads `GetTLSEnableState` and refuses to connect when its own setting disagrees, with error -22.

FWS uses neither 8080 nor 20007, so encryption does not block it. `GET /api/v1/system/firmware` reports the state under `command_encryption`. On 4.0 and later it holds `applies` and `enabled`. Older releases are never asked. A failed read is reported in the response and does not fail the request.

## Keeping it current

1. **The weekly release watch** (`.github/workflows/fairino-watch.yml`,
   Mondays, or run it by hand) reads Fairino's SDK tags, change log and the
   distributor's download list. For each release FWS does not describe, it
   opens an issue labelled `fairino-release` with the call shapes that
   changed, calls FWS sends listed first.
2. Regenerate the call table: `python -I tools/gen_firmware_wire.py <sdk>
   > fws/protocol/firmware_wire.py`.
3. The test suite then fails until `fws/support_matrix.py` has an entry for
   the new release. Write what it changes for FWS and decide whether it
   moves the upgrade target.
4. When an arm runs a new build, add it to `firmware.SITE_VERIFIED` only
   after the status frame, the Lua shapes FWS generates and a stop have been
   checked on that arm.
