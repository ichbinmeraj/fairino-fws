# Every Fairino arm

Catalogue numbers, link lengths, link masses and a URDF for every Fairino FR
arm, with the source of each number and how far to trust it. FWS was built on an FR5 and
an FR20, but the FR range is one family: six joints, the same joint order
and the same chain structure, from 622 mm to 1900 mm reach. You do not need
a robot for anything on this page.

The data lives in `fws/arms.py`, `fws/arm_reference.py` and
`fws/arm_dynamics.py`. You can read it three ways:

```bash
fws --arms                                 # every model, one line each
curl -s localhost:8000/api/v1/arms         # the same, from a running gateway
curl -s localhost:8000/api/v1/arms/fr10    # one model, with its sources
```

and as a plain data file for projects that do not run the gateway:
[`docs/data/fairino-arms.json`](https://raw.githubusercontent.com/ichbinmeraj/fairino-fws/master/docs/data/fairino-arms.json).

The commands on this page need fairino-fws 0.1.0a16 or newer:
`pip install --pre fairino-fws`.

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

## Masses, centres of mass and inertia

A simulator, a gravity model or a payload check needs to know what each link
weighs and where that weight sits. FAIRINO publishes both for eleven models.
The numbers here are FAIRINO's. Before they go into a URDF they have to be
carried from one frame to another, a step FAIRINO's own URDF files leave
out. [Others reported that first](#who-reported-it-and-since-when). What
this project adds is the converted numbers as data for every model, and a
check anyone can run on a file.

<!-- arms-masses:begin (tools/gen_arm_data.py) -->
| Arm | Base | Link 1 | Link 2 | Link 3 | Link 4 | Link 5 | Link 6 | Links | With base | Catalogue weight | Difference | Trust |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| FR3 | 0.78393 | 2.24 | 4.94 | 2.29 | 1.56 | 1.56 | 0.36 | 12.95 | 13.73 | 15 | -8.5 % | published |
| FR3-C | 0.60007 | 1.69 | 3.73 | 1.84 | 1.2 | 1.2 | 0.53 | 10.19 | 10.79 | not catalogued |  | published |
| FR3-WML | 1.5602 | 1.54 | 3.49 | 2 | 1.17 | 1.17 | 0.28 | 9.65 | 11.21 | 11.25 | -0.4 % | conflict |
| FR3-WMS | 1.9336 | 1.66 | 3.68 | 1.81 | 1.18 | 1.18 | 0.28 | 9.79 | 11.72 | 10.5 | +11.6 % | published |
| FR5 | 1.6185 | 4.64 | 10.08 | 2.71 | 1.56 | 1.56 | 0.36 | 20.91 | 22.53 | 22 | +2.4 % | published |
| FR5-C | 0.60007 | 1.76 | 3.98 | 2.08 | 1.33 | 1.33 | 0.28 | 10.76 | 11.36 | not catalogued |  | conflict |
| FR5-WML | 4.3824 | 11.49 | 21.3 | 4.61 | 1.66 | 1.66 | 0.36 | 41.08 | 45.46 | 45 | +1.0 % | published |
| FR10 | 0.73775 | 11.97 | 19.59 | 3.7 | 1.69 | 1.69 | 0.35 | 38.99 | 39.73 | 40 | -0.7 % | published |
| FR16 | 1.6231 | 11.97 | 18.18 | 3.22 | 1.69 | 1.69 | 0.35 | 37.1 | 38.72 | 40 | -3.2 % | published |
| FR20 | 9.2502 | 20.79 | 42.84 | 9.88 | 4.64 | 4.64 | 0.6 | 83.39 | 92.64 | 85 | +9.0 % | published |
| FR30 | 9.2502 | 20.64 | 36.37 | 8.41 | 4.64 | 4.64 | 0.6 | 75.3 | 84.55 | 85 | -0.5 % | published |
<!-- arms-masses:end -->

Kilograms. The link masses are from the manual's tables 2.4-1 to 2.4-11. The
manual has no base link, so its mass is from FAIRINO's Gazebo package
([`fairino_gazebo`](https://github.com/FAIR-INNOVATION/fairino_gazebo),
commit `4dd54d3` of 25 Aug 2026), which also supplies the inertia tensors.
None of it was measured by this project. `published` means the manual and
the Gazebo package give the same masses and, to a few millimetres, the same
centres of mass. `conflict` means they do not: both sets are shown below and
no inertials are written for that model.

The centres of mass and tensors are per model, in
`GET /api/v1/arms/<arm>` under `dynamics` and in the
[data file](https://raw.githubusercontent.com/ichbinmeraj/fairino-fws/master/docs/data/fairino-arms.json).

### The frame the numbers are in

The manual prints each link's centre of mass in the same table as the link's
DH parameters, and does not say which frame it is in. Read in the link's DH
frame, every one of them lands inside its own link. Read in a URDF link
frame, almost none does. The table under
[What FAIRINO's URDF files do](#what-fairinos-urdf-files-do) counts both.

A DH frame sits at the **far** end of its link: the frame of the upper arm
is at the elbow. A URDF link frame sits at the **near** end, on the joint
the link turns about: for the upper arm, at the shoulder. So a number from
the manual has to be carried from one end of the link to the other before
it goes into a URDF:

```text
p_link = (a, 0, d) + Rx(alpha) p_dh
I_link = Rx(alpha) I_dh Rx(alpha)^T
```

with `a`, `d` and `alpha` from the link's own DH row. For the FR5:

<!-- arms-frames:begin (tools/gen_arm_data.py) -->
| Link | As FAIRINO prints it | In the URDF link frame | Apart |
|---|---|---|---|
| 1 | (-0.19, -18.28, 2.26) | (-0.19, -2.26, 133.72) | 132.4 mm |
| 2 | (212.47, 0, 121.2) | (-212.53, 0, 121.2) | 425 mm |
| 3 | (122.62, 0.17, 12.59) | (-272.38, 0.17, 12.59) | 395 mm |
| 4 | (0.05, -2.33, 14.68) | (0.05, -14.68, 99.67) | 85.9 mm |
| 5 | (-0.05, 2.33, 14.68) | (-0.05, 14.68, 99.67) | 85.9 mm |
| 6 | (0.93, 0.81, -20.05) | (0.93, 0.81, 79.95) | 100 mm |
<!-- arms-frames:end -->

Millimetres. The upper arm (link 2) runs 425 mm from the shoulder towards
-x. Its centre of mass is 212.53 mm along it, about halfway. The manual's
212.47 is the same point measured back from the elbow.

### What FAIRINO's URDF files do

FAIRINO's URDF files put the manual's numbers into the link frames as they
are printed, without that step. That places the centre of mass of each link
outside the link: on the FR5 the upper arm's is 212 mm on the wrong side of
the shoulder, and on the FR20 it is a whole metre from where it belongs. The
inertia tensors of links 1, 4 and 5, whose DH frame is turned a quarter
about x from the link frame, are a quarter turn off in the same way.

A body's centre of mass cannot lie outside the box that encloses the body,
so this does not depend on how the manual is read. Each file can be tested
against its own meshes:

| Files | Links | Centre of mass outside the link's own mesh, as written | Inside it, read in the DH frame and converted | Tensor agrees with the link's shape, as written | Read in the DH frame |
|---|---|---|---|---|---|
| `fairino_description`, the six `fairino*_v6.urdf` | 36 | 36 of 36 | 36 of 36 | 0 of 18 | 18 of 18 |
| `fairino_description`, `FR3WML`, `FR3WMS`, `FR5WML`, `fr3c`, `fr5c` | 30 | 29 of 30 | 30 of 30 | 0 of 15 | 13 of 15 |
| `fairino_gazebo`, all eleven packages | 66 | 65 of 66 | 66 of 66 | 0 of 33 | 31 of 33 |

Run on 22 Dec 2026 against `frcobot_ros2` at `37a337b` and `fairino_gazebo`
at `4dd54d3`. "The link's own mesh" is the bounding box of the STL the file
names for that link. "Agrees with the link's shape" compares the order of
the tensor's three moments with a uniform solid of that mesh, on links 1, 4
and 5, where a quarter turn changes the order. The link that is inside as
written, once in each repository, is the last link of `fr3c.urdf`, whose
frame that file puts at the flange. The two tensors per repository that
agree in neither reading are the first link's in `fr3c.urdf` and in
`FR3WML.urdf`.

One more sign that the numbers were typed in from the manual: the base link,
which the manual does not list, has an unrounded inertial in every file
(1.6185 kg at -0.00031896 m for the FR5), as a CAD export gives it, and it
lies inside the base. Links 1 to 6 carry two decimals, as the manual prints
them.

What it does to a simulation: with an FR5 stretched out level, holding its
own links takes 67.5 N·m at the shoulder joint. The same sum with the
files' numbers gives 15.0 N·m, because the 10 kg upper arm is counted on the
wrong side of the joint.

### Who reported it, and since when

This project did not find the error. Others did, and one team has already
fixed it in its own copy:

- [Issue 42](https://github.com/FAIR-INNOVATION/frcobot_ros2/issues/42) of
  `frcobot_ros2`, opened on 21 Oct 2026, showed in MuJoCo that the inertias
  of `FR3WML.urdf` sit in implausible places. A comment there of 7 Nov 2026
  showed that all six centres of mass of that file lie outside their
  collision meshes, named the commit that brought them in, and proposed the
  reading used on this page: the numbers are in the frame at the far joint.
- [Issue 46](https://github.com/FAIR-INNOVATION/frcobot_ros2/issues/46)
  reports the upper arm's and the forearm's centre of mass on the wrong
  side of the joint in the `v6` files of the FR3, FR5, FR10, FR16 and FR20.
- NREC's fork carried the inertials of nine files into the link frames on
  17 Nov 2026 ([pull 6](https://github.com/NREC/frcobot_ros2/pull/6)
  there).

The commit is `867cb32` of 29 Jul 2026, whose message reads "update the mass
of the URDF links". In the six `fairino*_v6.urdf` files before it, 36 of 36
centres of mass are inside their meshes. After it, none is. FAIRINO's files
were unchanged in this on 15 Dec 2026 (`37a337b`), and `fr3c.urdf` and
`fr5c.urdf`, added on 24 Nov 2026, came with the same kind of numbers.

What this page adds is the count over every file of both repositories, a
check anyone can run on a file of their own, and the converted numbers as
data. They agree with NREC's fork (`dev` at `8ea4544`): `fws --check-urdf`
has nothing to report on its six `fairino*_v6.urdf` files, and 34 of their
36 centres of mass are within 0.2 mm of this page's. The other two are the
FR16's upper arm, 4 mm apart because FAIRINO's file and the manual print
different numbers for it, and the FR5's last link, 0.9 mm apart because the
fork measures from the top of that link's mesh, at 99 mm, and the manual
from the flange, at 100 mm.

They differ on the FR5-WML. FAIRINO's file for it splits the manual's d4 of
159 mm into 45 mm at joint 3 and 114 mm at joint 5. The fork converts by
the file's joint frames and this page by the manual's DH table, so the
upper arm's and the forearm's centres of mass come out 45 mm apart along
the joint axis. Along that axis the forearm's own mesh, taken as a uniform
solid, is centred 2 mm from the link frame. This page puts the centre of
mass at 8 mm and the fork at 53 mm. The manual's own numbers point the same
way: its 52.76 mm for this forearm is close to the 54.21 and 55.58 it prints
for the FR10 and the FR16, which have the same d4 and d5 and whose files do
not split d4. That is a reading of the mesh and the manual, not a
measurement of the arm.

### Check a file yourself

```bash
git clone https://github.com/FAIR-INNOVATION/frcobot_ros2
fws --check-urdf frcobot_ros2/fairino_description/urdf/fairino5_v6.urdf --arm fr5
```

```text
Centres of mass, mm, each in the file's own link frame
  link  name           written                 reference                apart
  1     shoulder_link  (-0.19, -18.28, 2.26)   (-0.19, -2.26, 133.72)   132.4 mm  the manual's number; outside its mesh
  2     upperarm_link  (212.47, 0.00, 121.20)  (-212.53, 0.00, 121.20)  425.0 mm  the manual's number; outside its mesh
  3     forearm_link   (122.62, 0.17, 12.59)   (-272.38, 0.17, 12.59)   395.0 mm  the manual's number; outside its mesh
  ...
  As written, 6 of 6 are outside the bounding box of the link's own mesh.
  Read as DH-frame values and converted, 6 of 6 are inside it.
```

The check works on any URDF of an FR arm, whatever its link names and link
frames, as long as the base link's frame and the joint zeros are the usual
ones. It finds the arm inside a larger file: a world under it, a table
beside it and a gripper on it are left out. It compares the link lengths,
each centre of mass and each tensor with this page's numbers, and uses the
file's own meshes when it can read them. It exits 0 when the file agrees
and 1 when it does not, so it can guard a fork in CI. It reads the file and
its meshes and runs nothing from them.

It does not weigh anything. A file whose masses or tensors are its author's
own is shown next to the reference, not called wrong.

### A URDF with inertials

```bash
fws --urdf fr10 --dynamics published > fr10.urdf
curl -s 'localhost:8000/api/v1/arms/fr10/urdf?dynamics=published'
```

Each link then carries its mass, its centre of mass in the link frame and
its tensor turned into the link frame, the base link carries FAIRINO's
inertial, and each joint carries an effort limit. Without `--dynamics` the
document has none of that, as before.

Three models get no inertials. The FR3-MT has no table in the manual. For
the FR3-WML and the FR5-C, FAIRINO's two sources disagree on the masses, and
a simulator should not be handed a guess: the request is refused with the
reason, and `GET /api/v1/arms/<arm>` shows both sets.

### Effort limits

<!-- arms-effort:begin (tools/gen_arm_data.py) -->
| Arm | J1 | J2 | J3 | J4 | J5 | J6 |
|---|---|---|---|---|---|---|
| FR3 | 110 | 110 | 110 | 63 | 63 | 63 |
| FR3-C | 110 | 110 | 110 | 63 | 63 | 63 |
| FR3-WML | 110 | 110 | 110 | 63 | 63 | 63 |
| FR3-WMS | 110 | 110 | 110 | 63 | 63 | 63 |
| FR5 | 332 | 332 | 332 | 63 | 63 | 63 |
| FR5-C | 110 | 110 | 110 | 63 | 63 | 63 |
| FR5-WML | 635 | 635 | 635 | 110 | 110 | 110 |
| FR10 | 635 | 635 | 332 | 110 | 110 | 110 |
| FR16 | 635 | 635 | 332 | 110 | 110 | 110 |
| FR20 | 1400 | 1400 | 635 | 332 | 332 | 332 |
| FR30 | 1400 | 1400 | 635 | 332 | 332 | 332 |
<!-- arms-effort:end -->

N·m, from the joint limits in FAIRINO's Gazebo URDF files. The package does
not say what the figure stands for, and it is not a rated torque: take that
from FAIRINO. It is a better placeholder than the 150 / 28 N·m that
`fairino_description` gives every arm from 3 kg to 30 kg.

### What to know before relying on these numbers

Nothing in this section was measured by this project. The last column but
one of the masses table compares links plus base with the catalogue weight:
four models are within about 1 %, and the FR3, the FR20 and the FR3-WMS miss
it by 8 % to 12 %, in both directions. So the numbers are not exact for every arm.
Treat them as a starting point for simulation, not as an identified model
for control. For the FR5-WML, two conversions of the same numbers are 45 mm
apart on two links: see
[Who reported it, and since when](#who-reported-it-and-since-when).

<!-- arms-dynamics-open:begin (tools/gen_arm_data.py) -->
**FR3**

- Link 2's centre of mass: the manual prints 139.49 mm along x, the Gazebo URDF 139.39. The manual's is used.

**FR3-C**

- Link 6's centre of mass: the manual prints (1.48, 1.54) mm in x and y, the Gazebo URDF (-1.48, -1.54). The manual's is used.

**FR3-WML**

- **mass of links 1 and 2, kg: 1.54, 3.49 in the manual, 1.66, 3.74 in FAIRINO's Gazebo URDF.** The Gazebo URDF gives link 1 the FR3-WMS's mass and a centre of mass of (13.58, -0.06, 1.68) mm where the manual prints (-0.01, -14.27, 1.37). Four more centres of mass differ by a digit or a sign. With the manual's masses the arm adds up to 11.2 kg, and the catalogue says 11.25 kg, so the manual's are shown. The tensors below are the Gazebo URDF's and belong to its masses.

**FR5-C**

- **mass of links 1 to 5, kg: 1.76, 3.98, 2.08, 1.33, 1.33 in the manual, 2.19, 5.05, 2.29, 1.53, 1.53 in FAIRINO's Gazebo URDF.** The two sources describe arms of 11.4 kg and 13.5 kg. Every centre of mass differs too. Nothing here says which is the FR5-C as built; the manual's are shown. The tensors below are the Gazebo URDF's and belong to its masses.

**FR16**

- Link 2's centre of mass: the manual prints 364.4 mm along x, the Gazebo URDF 360.4. The manual's is used.

**FR20**

- The links and base add up to 92.6 kg; the catalogue says 85 kg.
<!-- arms-dynamics-open:end -->

## A URDF without a robot

```bash
pip install --pre fairino-fws
fws --urdf fr10 > fr10.urdf            # with stand-in cylinders, to look at
fws --urdf fr10 --visuals none         # pure kinematics, to compute with
```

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

What is in it only when asked for:

- Link masses, centres of mass, inertia tensors and effort limits, with
  `--dynamics published`. A simulator needs them; a viewer, a reach study
  and inverse kinematics do not. Without them every effort limit is written
  as 0, which some simulators read as "no torque allowed". See
  [A URDF with inertials](#a-urdf-with-inertials).

What is not in it yet:

- The real shape. The cylinders are a stand-in so that a viewer shows an
  arm. See [3D shapes](#3d-shapes).

## With a robot connected

A URDF from this page is made from published numbers. A connected gateway
does better: it asks the controller's own forward kinematics for twelve
joint sets (a calculation; the arm does not move), fits the link lengths to
the answers and serves that chain at `GET /api/v1/model/urdf`. A controller
that is off or still booting when the gateway starts is asked again every
15 seconds until it answers. So is one whose answers changed while it was
being asked, as when a program switches the active tool: the first joint
set is asked twice, and two answers to it settle nothing. And so is one
with a work frame active. What `GetForwardKin` answers under a work frame
has not been established on hardware, and answers in a shifted or turned
frame would read as another arm, so the arm is compared once no work frame
is active. The log says which of these it is waiting for.

The FR5 and the FR20 are asked too. Their chains are built in, measured on
the two arms this project runs (hardware generation V6.0), and a controller
with the same model name is not thereby the same arm. What the gateway
found is in its log and under `fit`:

```bash
curl -s localhost:8000/api/v1/model | jq .fit
```

| `fit.built_in` | What the controller's answers showed | What the gateway uses |
|---|---|---|
| `agrees` | Every fitted length is within 0.5 mm of the built-in one. | The built-in chain. |
| `replaced` | An FR chain with other lengths. `differs_in` names them. | The controller's own lengths. The [zone body](zones.md#the-body-and-how-far-to-trust-it) becomes an estimate. |
| `refused` | No FR chain of any lengths reproduces them. | No model, as for any arm without one: `/model` answers 404, and the zone check refuses motion while zones exist. The controller is asked again every 60 seconds. |
| `simulator` | The gateway's own simulator (it reports `FWS-SIMULATOR` where a controller names its QNX release). It moves the gateway's own chain for its arm, so its answers agree with it by construction, and `verdict` says that proves nothing about a real arm. `simulator: true` is in the record. | The built-in chain. |

`fit` is `null` until the controller has answered. Until then the FR5 and
the FR20 use their built-in chain unchecked.

`fit.verdict` is the finding in one sentence, word for word what the
gateway wrote to its log. On this project's FR20 it reads:

```bash
curl -s localhost:8000/api/v1/model | jq -r .fit.verdict
```

```text
the built-in chain agrees with this controller (12 GetForwardKin answers, 0.00024 mm RMS; largest difference in a length 0.0 mm; flange 120.0 mm, the active tool taken off)
```

The rest of `GET /api/v1/model` describes the chain that is served.
`fitted_against` and `verification` say which arm it was measured on and
how it was checked there. For a built-in chain that is the FR5 or the FR20
this project runs, not the controller connected now; `fit` is the only part
that is about the connected controller.

A refusal is not final. Answers that no FR chain reproduces need not be
about the arm: a controller setting that changes what `GetForwardKin` means
reads the same. So the gateway asks again every 60 seconds, for the FR5 and
FR20 and for any other model alike, and serves the model as soon as the
answers fit. The log says `NO MODEL` once, and then what it found.

`GetForwardKin` answers for the tool the controller has active, and to the
fit a tool that points straight out of the flange looks the same as a
longer flange. On this project's FR20, with a 128 mm tool active, all
twelve answers were 248 mm from the last joint: the 120 mm flange plus the
tool (22 Dec 2026, robot software 3.9.8). So the gateway also reads the
active tool's offset (`GetTCPOffset`), before the twelve questions and
again after them, and takes it off the end point. What is left is the
controller's own flange distance. `fit.flange` says where the distance in
use came from:

| `fit.flange.from` | When | The flange distance in use |
|---|---|---|
| `controller` | The tool's offset was read both times, and it accounts for the end point. | The end point less the tool. On the FR5 and the FR20 it is compared like the other five lengths, as `d6`. |
| `built_in` | FR5 and FR20 only: the offset could not be read, or does not account for the end point. `why` says which. | The built-in one, not compared. |
| `published` | Any other model, in the same two cases. | The published one for the model. |
| `end_point` | The same, for a model with nothing published. | The end point itself, which includes any active tool. |

`fit.end_point_mm` is the point the controller answered for. A tool offset
"accounts for" it when the two are equally far off the last joint's axis,
within 0.5 mm; how the flange frame is turned about that axis is not
assumed. `fit.work_frame` is `none`, or `not read` on firmware with no call
for it.

For every other model the fit is compared with the published row:

```bash
curl -s localhost:8000/api/v1/arms/fr10 | jq .fit.published
```

`agrees` is true when every length is within 0.5 mm. The flange distance
is one of them when it came from the controller. When it is false,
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
    check uses a chain fitted to the connected controller, or a built-in
    chain, which is compared with the controller as soon as it answers. It
    refuses when it has neither.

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

The larger difference is in the inertials: see
[What FAIRINO's URDF files do](#what-fairinos-urdf-files-do).

The length differences are small, 0.01 mm to 0.1 mm, and the two controllers
this project measured agree with the manual, not with the files. The effort
limits are the same on a 3 kg arm and a 30 kg arm, and every joint of every
file has a velocity limit of 3.15 or 3.2 rad/s, so both are placeholders
rather than ratings. Take limits from your controller.

## 3D shapes

The URDF the gateway serves carries no vendor mesh: it draws cylinders.
The [console](console.md) draws eleven arms with their own bodies. Those
shapes are FAIRINO's visual meshes from `fairino_gazebo`, simplified, and
[NOTICE](https://github.com/ichbinmeraj/fairino-fws/blob/master/NOTICE)
names the source and what was changed.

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
ref.urdf("fr10", dynamics="published") # with inertials

from fws import arm_dynamics as dyn, urdf_check

dyn.DYNAMICS["fr10"].links[1].mass_kg  # 19.59
dyn.com_link_mm("fr10")[1]             # the upper arm's, in its link frame
urdf_check.check("my_fr10.urdf", "fr10").problems()
```

`fws.arm_reference`, `fws.arm_dynamics`, `fws.urdf_check` and `fws.arms`
import nothing outside the standard library except each other and
`fws.model`.

In another language, read
[`fairino-arms.json`](https://raw.githubusercontent.com/ichbinmeraj/fairino-fws/master/docs/data/fairino-arms.json).
Each arm carries `kinematics.dh`, six rows of `a_mm`, `d_mm` and
`alpha_rad`, ready to multiply out, and `dynamics.links`, six rows with the
mass, the centre of mass and the tensor in both frames. `dynamics` is null
for a model FAIRINO publishes none for. `schema` goes up only when a key is
renamed or removed.
