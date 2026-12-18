# Updates: robot software, QNX and drive firmware

FWS reads every version the controller reports, plans the path to a new
release, and can install a robot software package. Joint drive firmware is
never installed from FWS.

## What is installed where

| Part | Read | Installed by FWS |
|---|---|---|
| Robot software (and QNX on QNX control boxes) | `GET /system/updates` | yes, opt-in: `POST /system/updates/install` |
| Control box, joint drives, end board firmware | `GET /system/updates` | **no**: boot mode (`SetSysServoBootMode`) and `SlaveFileWrite` stay refused. Use Fairino's own tool |

## Plan

```bash
curl -s localhost:8000/api/v1/system/updates?target=3.9.8
```

The answer has:

- every version: model, robot software, QNX, and the firmware and hardware
  of the control box, each joint drive and the end board;
- the path: from 3.7.8–3.8.1, Fairino requires stepping to 3.8.2 first;
- what each release on the way changes for FWS;
- checks before the upgrade and after it. The after-checks come from the
  FR20's 3.9.8 upgrade, which reset the tool table and the force sensor.

## Install

Off by default. Turn it on only on a gateway whose operators may upgrade the
robot:

```yaml
features:
  enable_controller_updates: true
```

1. Take the config lease: `POST /api/v1/control` with `domains: ["config"]`.
2. Stage the package on the gateway. The request body is the file:
   `PUT /api/v1/system/updates/packages/<name>` (500 MB at most).
3. Disable the arm on the pendant or in the web app.
4. Install:

   ```json
   POST /api/v1/system/updates/install
   {"package": "<name>", "sha256": "<published sha256>",
    "confirm_text": "install <name>", "arm_disabled": true,
    "reason": "planned upgrade to 3.9.9"}
   ```

5. Follow it: `GET /api/v1/system/updates/install`.

FWS refuses unless:

- the feature is on and a named client holds the config lease;
- the sha256 matches the staged file;
- the confirmation is typed exactly;
- the arm is disabled, no program runs or is paused, no fault is latched,
  and the arm is still;
- the CNDE status channel is live, because it carries the install's
  progress (robot software 3.9.5 and later).

Then, in order, and stopping at the first failure:

1. It backs up the controller (`alldatasource.tar.gz` and
   `fr_user_data.tar.gz`) into `data_dir/updates/backups/<time>/`.
2. It uploads the package (fileType 1).
3. It calls `SoftwareUpgrade` once.
4. It watches `software_upgrade_state`: 1–100 is percent done; a negative
   value is the controller's failure code (checksum, version, unpacking,
   configuration).

Nothing is retried. When it reports done, restart the controller with a
power cycle, then run the after-upgrade checks in `GET /system/updates`.

## What has been checked

The install path follows the vendor's Python SDK 2.3.2 (`SoftwareUpgrade`,
`__FileUpLoad(1)`, `GetSoftwareUpgradeState`), and it is tested against the
simulator. It has **not yet installed a package on a real controller**. The
first real install should be done with someone at the cell and the
Fairino web app open as a fallback.
