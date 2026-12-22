# Every Fairino arm

Catalogue numbers, link lengths and a URDF for every Fairino FR arm, with the
source of each number and how far to trust it. FWS was built on an FR5 and
an FR20, but the FR range is one family: six joints, the same joint order
and the same chain structure, from 622 mm to 1900 mm reach. You do not need
a robot for anything on this page.

The data lives in `fws/arms.py` and `fws/arm_reference.py`. You can read it
three ways:

```bash
fws --arms                                 # every model, one line each
curl -s localhost:8000/api/v1/arms         # the same, from a running gateway
curl -s localhost:8000/api/v1/arms/fr10    # one model, with its sources
```

and as a plain data file for projects that do not run the gateway:
[`docs/data/fairino-arms.json`](https://raw.githubusercontent.com/ichbinmeraj/fairino-fws/master/docs/data/fairino-arms.json).

## The models

<!-- arms-models:begin (tools/gen_arm_data.py) -->
| Arm | Payload (rated / max) | Reach | Weight | Repeatability | J1 to J3 speed | Notes |
|---|---|---|---|---|---|---|
| FR3 | 3 kg / 5 kg | 622 mm | 15 kg | ±0.02 mm | 180 / 180 / 180 °/s | J6 optionally +-360 deg |
| FR3-C | not catalogued here | | | | | |
| FR3-MT | not catalogued here | | | | | |
| FR3-WML | 3 kg / 3 kg | 922 mm | 11.25 kg | ±0.05 mm | 150 / 150 / 150 °/s | lightweight long-reach variant |
| FR3-WMS | 3 kg / 3 kg | 622 mm | 10.5 kg | ±0.02 mm | 150 / 150 / 150 °/s | lightweight variant |
| FR5 | 5 kg / 7 kg | 922 mm | 22 kg | ±0.02 mm | 180 / 180 / 180 °/s | J6 optionally +-360 deg |
| FR5-C | not catalogued here | | | | | |
| FR5-WML | 5 kg / 5 kg | 1900 mm | 45 kg | ±0.1 mm | 120 / 120 / 180 °/s | long-reach variant |
| FR10 | 10 kg / 14 kg | 1400 mm | 40 kg | ±0.05 mm | 120 / 120 / 180 °/s | J6 optionally +-360 deg |
| FR16 | 16 kg / 20 kg | 1034 mm | 40 kg | ±0.03 mm | 120 / 120 / 180 °/s | J6 optionally +-360 deg |
| FR20 | 20 kg / 25 kg | 1854 mm | 85 kg | ±0.1 mm | 120 / 120 / 120 °/s |  |
| FR30 | 30 kg / 35 kg | 1403 mm | 85 kg | ±0.1 mm | 120 / 120 / 120 °/s |  |
<!-- arms-models:end -->

These are catalogue numbers from the Benelux distributor's
[comparison page](https://www.fairino.be/cobot-comparison), read on
16 Dec 2026. They were not checked against FAIRINO's own datasheets. FWS uses
them to label and to warn, never to override what a controller says.

## Link lengths

Six lengths describe an FR arm, in millimetres:

| | |
|---|---|
| `d1` | base to the shoulder axis |
| `a2` | upper arm, shoulder axis to elbow axis |
| `a3` | forearm, elbow axis to the first wrist axis |
| `d4` | offset of wrist 1 |
| `d5` | offset of wrist 2 |
| `d6` | wrist 3 to the flange face |

<!-- arms-lengths:begin (tools/gen_arm_data.py) -->
| Arm | d1 | a2 | a3 | d4 | d5 | d6 | Trust |
|---|---|---|---|---|---|---|---|
| FR3 | 140 | 280 | 240 | 102 | 102 | 100 | published |
| FR3-C | 140 | 280 | 240 | 102 | 102 | 100 | published |
| FR3-MT | 140 | 280 | 240 | 102 | 102 | 100 | single source |
| FR3-WML | 140 | 425 | 395 | 102 | 102 | 100 | published |
| FR3-WMS | 140 | 280 | 240 | 102 | 102 | 100 | published |
| FR5 | 152 | 425 | 395 | 102 | 102 | 100 | **measured** |
| FR5-C | 140 | 425 | 395 | 102 | 102 | 100 | conflict |
| FR5-WML | 180 | 970 | 816 | 159 | 114 | 106 | conflict |
| FR10 | 180 | 700 | 586 | 159 | 114 | 106 | published |
| FR16 | 180 | 520 | 400 | 159 | 114 | 106 | published |
| FR20 | 215 | 1000 | 716 | 166 | 138 | 120 | **measured** |
| FR30 | 215 | 700 | 536 | 166 | 138 | 120 | published |
<!-- arms-lengths:end -->

The convention is the one in FAIRINO's manual: standard Denavit-Hartenberg,
one transform per joint of `Rz(theta) Tz(d) Tx(a) Rx(alpha)`, with
`alpha = (π/2, 0, 0, π/2, −π/2, 0)`, `a2` and `a3` entered as negative
numbers, and `theta` the joint angle exactly as the controller reports it.
The base frame sits at the mounting face with z up.

A quick check you can do by hand: with every joint at zero the flange is at
`(−(a2 + a3), −(d4 + d6), d1 − d5)`. For the FR10 that is
`(−1286, −265, 66)` mm.

### How far to trust a row

| Trust | Meaning |
|---|---|
| **measured** | Fitted to the controller of an arm this project runs, from its own `GetForwardKin` answers. The FR5 fit used 59 joint sets and the FR20 fit 63; both reproduce the controller to better than 0.0001 mm, and both equal FAIRINO's manual. |
| published | FAIRINO's manual and FAIRINO's URDF give the same lengths. Not measured by this project. |
| conflict | FAIRINO's own sources disagree. The entry shows both values, which one was taken and why. Measure before relying on it. |
| single source | One FAIRINO source only. Not measured by this project. |

On eight of the nine catalogued models the catalogue reach is exactly
`a2 + a3 + d5`. The FR30 is the exception, and it is listed below.

### What to know before relying on a row

<!-- arms-open:begin (tools/gen_arm_data.py) -->
**FR3**

- The URDF says 240.01 for a3.

**FR3-C**

- In the manual's table for this model the a and d values sit under each other's headers (as read on 2026-12-21). The numbers themselves agree with FAIRINO's URDF.
- The URDF carries stray offsets of up to 0.033 mm.

**FR3-MT**

- Not in the manual's tables. The URDF gives it the FR3-C's lengths.

**FR3-WML**

- In the manual's table for this model the a and d values sit under each other's headers (as read on 2026-12-21). The numbers themselves agree with FAIRINO's URDF.
- The URDF adds a stray offset of (0.111, -1.049) mm at joint 2.

**FR3-WMS**

- In the manual's table for this model the a and d values sit under each other's headers (as read on 2026-12-21). The numbers themselves agree with FAIRINO's URDF.
- The URDF adds a stray offset of (0.653, 0.56) mm at joint 2.

**FR5**

- The URDF says 395.01 for a3 and 102.1 for d4. The controller's own answers fit 395 and 102, as the manual prints.

**FR5-C**

- **a2, a3: 425, 395 taken, not 280, 240.** The manual's FR5-C table prints the FR3's link lengths. The same table puts link 2's centre of mass 211 mm along the link, which fits a 425 mm link and not a 280 mm one, and FAIRINO's URDF says 425 and 395.

**FR5-WML**

- **d6: 106 taken, not 160.** The manual prints 160. The wrist is the FR10's and FR16's (d4 159, d5 114), whose d6 is 106, and FAIRINO's own mesh of this arm's last link ends 106 mm from joint 6.
- In the manual's table for this model the a and d values sit under each other's headers (as read on 2026-12-21). The first five lengths agree with FAIRINO's URDF.
- The URDF splits d4 into 45 mm and 114 mm and has no flange frame, so it says nothing about d6.

**FR20**

- The URDF says 166.01 for d4. The controller's own answers fit 166, as the manual prints.

**FR30**

- The URDF says 166.01 for d4.
- Open question: these lengths give a2 + a3 + d5 = 1374 mm, and the catalogue reach is 1403 mm. On every other model that sum is the catalogue reach exactly. Not resolved; an FR30 controller's GetForwardKin would settle it.
<!-- arms-open:end -->

The sources are FAIRINO's
[user manual 4.0.2](https://manual.fairino.support/latest/CobotsManual/robot_brief_introduction.html)
(tables 2.4-1 to 2.4-11, read on 21 Dec 2026) and the URDF files in
[`frcobot_ros2`](https://github.com/FAIR-INNOVATION/frcobot_ros2)
(`fairino_description`, commit `37a337b` of 15 Dec 2026).

## A URDF without a robot

```bash
pip install --pre fairino-fws
fws --urdf fr10 > fr10.urdf            # with stand-in cylinders, to look at
fws --urdf fr10 --visuals none         # pure kinematics, to compute with
```

This needs a fairino-fws newer than 0.1.0a15. Until one is on PyPI, install
from the repository:
`pip install git+https://github.com/ichbinmeraj/fairino-fws`.

A running gateway serves the same document at
`GET /api/v1/arms/fr10/urdf`, whichever arm it is connected to, and from
Python it is `fws.arm_reference.urdf("fr10")`.

What is in it:

- The chain: six revolute joints about z, then a fixed `flange` joint out
  to the flange face.
- Joint ranges and speeds from the catalogue, where the model is catalogued.
  A model with no catalogued ranges gets a full turn per joint, because an
  invented tight limit makes a planner refuse poses the arm can reach.
- A comment at the top that says where the lengths come from, and whether
  they were measured.

What is not in it yet:

- Link masses and inertia. A simulator needs them; a viewer, a reach study
  and inverse kinematics do not.
- The real shape. The cylinders are a stand-in so that a viewer shows an
  arm. See [3D shapes](#3d-shapes).
- Effort limits. They are written as 0, which some simulators read as "no
  torque allowed".

## With a robot connected

A URDF from this page is made from published numbers. A connected gateway
does better: at startup it asks the controller's own forward kinematics for
twelve joint sets (a calculation; the arm does not move), fits the link
lengths to the answers and serves that chain at `GET /api/v1/model/urdf`.
The FR5 and the FR20 skip the fit and use the chains this project measured,
on hardware generation V6.0.

The fit is then compared with the published row:

```bash
curl -s localhost:8000/api/v1/arms/fr10 | jq .fit.published
```

`agrees` is true when every length is within 0.5 mm. When it is false,
`differs_in` names the lengths, the gateway log says so at startup, and the
controller's own lengths are the ones used. A difference is not always an
error. FAIRINO's ROS 1 package describes two FR5s: `fr5v6.urdf` with the
lengths above, and `fr5_robot.urdf` with 155 mm to the shoulder and a 130 mm
wrist offset. An arm of an earlier hardware generation may well have other
lengths than this table.

When the fit could not run, for example because the controller was off when
the gateway started, `/model` and `/model/urdf` answer 404 for that arm and
name its published URDF under `/arms`. They never answer with another
model's lengths.

If you run a model this project has not measured, that answer is worth an
[issue](https://github.com/ichbinmeraj/fairino-fws/issues). It is how a
published row becomes a measured one.

!!! note "Not used for zone checks"
    A published chain is for drawing and planning without a robot. The zone
    check only ever uses a chain measured on, or fitted to, the connected
    controller, and refuses when it has none.

## What FAIRINO's URDF files say differently

Read from `fairino_description` at commit `37a337b`:

| File | Lengths that differ from the manual | J3 range (catalogue) | Effort limit, J1 to J3 / J4 to J6 |
|---|---|---|---|
| `fairino3_v6.urdf` | a3 240.01 | ±162° (±150°) | 150 / 28 N·m |
| `fairino5_v6.urdf` | a3 395.01, d4 102.1 | ±162° (±160°) | 150 / 28 N·m |
| `fairino10_v6.urdf` | none | ±162° (±160°) | 150 / 28 N·m |
| `fairino16_v6.urdf` | none | ±162° (±160°) | 150 / 28 N·m |
| `fairino20_v6.urdf` | d4 166.01 | ±160° (±160°) | 150 / 28 N·m |
| `fairino30_v6.urdf` | d4 166.01 | ±162° (±160°) | 150 / 28 N·m |

The length differences are small, 0.01 mm to 0.1 mm, and the two controllers
this project measured agree with the manual, not with the files. The effort
limits are the same on a 3 kg arm and a 30 kg arm, and every joint of every
file has a velocity limit of 3.15 or 3.2 rad/s, so both are placeholders
rather than ratings. Take limits from your controller.

## 3D shapes

The gateway ships no vendor meshes: its URDF draws cylinders.
`fairino-fws-console` draws the FR5 from FAIRINO's collision meshes.

FAIRINO publishes meshes in three repositories. What each one states about
its licence, as read on 22 Dec 2026:

| Repository | Models | Licence stated |
|---|---|---|
| [`frcobot_ros`](https://github.com/FAIR-INNOVATION/frcobot_ros), `frcobot_description` | FR3, FR5, FR10 | "Apache 2.0" in the package manifest. No licence file in the repository. |
| [`frcobot_ros2`](https://github.com/FAIR-INNOVATION/frcobot_ros2), `fairino_description` | twelve | "TODO: License declaration" in the package manifest. No licence file. [Issue 40](https://github.com/FAIR-INNOVATION/frcobot_ros2/issues/40) asks for one. |
| [`fairino_gazebo`](https://github.com/FAIR-INNOVATION/fairino_gazebo), one package per model | eleven | "Apache-2.0" in each package manifest. No licence file in the repository. |

## From another project

```python
from fws import arm_reference as ref

ref.REFERENCE["fr10"].lengths_mm       # (180.0, 700.0, 586.0, 159.0, 114.0, 106.0)
ref.REFERENCE["fr10"].trust            # 'published'
ref.describe("fr5-c")["kinematics"]["conflicts"]
ref.urdf("fr10", visuals="none")       # the document, as a string
```

`fws.arm_reference` and `fws.arms` import nothing outside the standard
library except each other and `fws.model`.

In another language, read
[`fairino-arms.json`](https://raw.githubusercontent.com/ichbinmeraj/fairino-fws/master/docs/data/fairino-arms.json).
Each arm carries `kinematics.dh`, six rows of `a_mm`, `d_mm` and
`alpha_rad`, ready to multiply out. `schema` goes up only when a key is
renamed or removed.
