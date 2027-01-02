# Testing your code against FWS

You can run your cell logic against a fake robot, in CI, with no hardware. FWS ships a test harness (`fws.testing`) that starts the *whole* gateway — fake controller, driver, telemetry, the FastAPI app — on ephemeral ports, hands you a client, and tears it all down again. Your code talks to a real FWS over real HTTP; only the arm is simulated.

The fake is faithful to the quirks that actually bite on controller software **v3.8.5.1** — StartJOG's wire argument order, the jog start latency, `error 14` while faulted, the 433-byte telemetry frame, the Lua compiler's verdicts — so the bugs it catches are the bugs you would otherwise find on hardware. Where it departs from the real controller, it does so on purpose; those departures are listed at the bottom of this page.

## The one call: `fws.testing.gateway()`

`gateway()` is a context manager. It starts a `FakeController` on ephemeral ports, builds the app against it, serves it on an ephemeral HTTP port, and yields a `Gateway`. On exit it stops the server and (if it created the controller) the controller too.

```python
from fws.testing import gateway


def test_my_cell_logic():
    with gateway() as g:
        assert g.get("/api/v1/state").status_code == 200
        g.controller.trip_fault()          # now make your code handle it
```

Everything is ephemeral and self-contained: each block gets a free HTTP port, a fresh fake robot, a temporary `data_dir` (so a test never litters the directory it ran from), and a clean control lock. The control lease is a module global, so the harness clears it on every entry — a lease you took in one `gateway()` block will not read as "held by someone else" in the next.

### What the `Gateway` gives you

| Attribute | What it is |
|---|---|
| `g.url` | Base URL, e.g. `http://127.0.0.1:54321` |
| `g.controller` | The `FakeController` — the scenario API lives here |
| `g.get` / `g.post` / `g.put` / `g.delete` | HTTP helpers over `urllib`, so the harness adds no dependency to your suite |
| `g.settings` | The resolved `Settings`, if you need to assert on them |

The HTTP helpers take `json=`, `headers=`, and `timeout=` (default `10.0`) and return a small `Response` with `.status_code`, `.body`, `.headers`, `.json()`, and `.text`. A 4xx is returned as a `Response`, **not** raised — FWS says a great deal through its refusals, and a harness that raised on them would make the interesting assertions awkward.

Two convenience helpers save you the handshake boilerplate:

```python
# Acquire a control lease and get the header to send with commanding calls.
headers = g.take_control(domains=("motion",))
# -> {"X-FWS-Control-Token": "..."}   send this with every commanding request

# Block until the 8083 stream has delivered a pose. Returns False on timeout
# (so you can assert on it) rather than raising.
assert g.wait_for_telemetry(timeout=5.0)
```

`take_control()` POSTs to `/api/v1/control` and raises `RuntimeError` if the lease is refused. Getting the header name wrong (`X-FWS-Control-Token`) is the most common first mistake against FWS, which is why the helper hands it to you.

### Configuring the gateway

`gateway()` takes dotted config keys as keyword arguments, exactly as the CLI takes them. Because Python keywords cannot contain dots, pass them unpacked:

```python
with gateway(**{"limits.jog_max_deg": 90}) as g:
    ...
```

Robot addressing (`robot.ip`, the RPC/telemetry/transfer ports) is always filled in from the fake and **cannot** be overridden — pointing this at a real robot is precisely what it exists to avoid.

Pass `wait_for_telemetry=False` when the test is *about* the stream being absent; otherwise the harness waits briefly for the first pose so `/api/v1/state` is populated before your test runs.

### Testing against the true jog latency

By default `gateway()` builds a *fast* fake (a 0.05 s jog start latency) so suites run quickly. The real controller's start latency is over 270 ms, and a `FakeController()` constructed on its own reproduces that (its default is 0.30 s). To exercise your code against the real latency, build the controller yourself and pass it in:

```python
from fws.testing import FakeController, gateway


def test_client_does_not_stack_jog_commands():
    with FakeController() as fake:          # start/stop it yourself
        with gateway(controller=fake) as g: # the real >270 ms latency
            ...
```

!!! warning
    When you pass your own `controller`, the harness does **not** start or stop it — the caller owns what the caller made. Use it as a context manager (`with FakeController() as fake:`) or call `fake.start()` / `fake.stop()` yourself. The default `gateway()` (no `controller=`) manages its own, and its fast latency will let a client that assumes the arm moves the instant `StartJOG` returns pass a test it would fail on hardware.

## The pytest plugin

For pytest, enable the plugin in your `conftest.py`:

```python
pytest_plugins = ["fws.testing.pytest_plugin"]
```

That gives you two fixtures:

- **`fws_gateway`** — function-scoped. Each test gets a running gateway and a fresh fake robot, torn down afterward. A fault or a taught frame leaking between tests is the kind of bug that costs an afternoon, so this is the default.
- **`fws_gateway_session`** — session-scoped. One gateway for the whole run. Faster, but state carries between tests, and you are responsible for resetting what you change.

```python
def test_my_cell_logic(fws_gateway):
    assert fws_gateway.get("/api/v1/state").status_code == 200
    fws_gateway.controller.trip_fault()
    ...
```

## The scenario API (a frozen surface)

The interesting part of a test is driving the robot into the state you want to handle. Five methods on `g.controller` do that:

| Method | Effect |
|---|---|
| `trip_fault(main=1, sub=22)` | Latch a fault. Defaults to the soft-limit violation the arm raises (`main=1`, `sub=22`). While faulted, position getters answer `error 14` (see below); telemetry keeps flowing. |
| `clear_fault()` | Clear the latched fault. The getters start answering again. |
| `set_joints(joints)` | Place the arm — six joint angles in degrees. The TCP follows through forward kinematics, so telemetry and the position getters stay consistent. |
| `set_force(ft)` | Set the wrist force/torque reading: `[fx, fy, fz, tx, ty, tz]`. |
| `corrupt_next_frame(count=1)` | Send `count` telemetry frames with a deliberately wrong checksum. |

!!! note "This is the stable surface"
    These five names are a **frozen** API: a customer's CI suite is allowed to depend on them, and they will not change. Everything else on `FakeController` is an implementation detail of FWS's protocol work and may change without notice — do not build tests on it.

### A worked example

```python
from fws.testing import gateway


def test_cell_survives_a_fault_and_recovers():
    with gateway() as g:
        # A clean fake robot is already streaming telemetry.
        assert g.get("/api/v1/state").status_code == 200

        # Place the arm somewhere specific; telemetry follows.
        g.controller.set_joints([10, -80, 80, -90, -90, 0])

        # Trip the soft-limit fault the arm latches (main=1, sub=22).
        g.controller.trip_fault()

        # While faulted, the controller's position getters answer error 14,
        # but the 8083 stream keeps flowing, so /state still responds.
        # Assert that YOUR logic notices the fault and does the right thing.
        assert g.get("/api/v1/state").status_code == 200

        # Recover. A fault latches until it is cleared (ResetAllError on
        # hardware); clear_fault() is that reset.
        g.controller.clear_fault()
        assert g.get("/api/v1/state").status_code == 200
```

!!! warning "Corrupt frames carry a *plausible* pose"
    `corrupt_next_frame()` flips the checksum but leaves believable joint angles in the frame body — a client that ignores the checksum reads a pose that looks fine. That is the failure worth testing: your code must **drop** these frames, not read them. FWS itself counts them in its `bad_checksum` metric.

## What the simulator faithfully reproduces

On controller software **v3.8.5.1**, the fake reproduces the behaviours that catch clients out:

- **`StartJOG` wire argument order** — `(ref, nb, dir, vel, acc, max_dis)`, which is *not* the SDK's documented Python order. `max_dis` is a hard bound on the jog.
- **Jog start latency** — the arm does not move the instant `StartJOG` returns (over 270 ms on hardware; see the note above about the harness default).
- **`error 14` while faulted** — position getters (`GetActualJointPosDegree`, `GetActualTCPPose`, and the flange pose) return `error 14` *as a return value*, not as an XML-RPC fault, while telemetry keeps streaming. This makes "absent" and "suppressed by a fault" indistinguishable — worth testing precisely because it is easy to get wrong.
- **The 433-byte telemetry frame** — the exact v3.8.5.1 frame layout, with the header, correct checksum, and units. Joint torque in the frame is **1000 times the number `GetJointTorques` answers**; a parser that forgets to divide fails here. Over CNDE the simulator sends that number as torque, as current and as driver torque, as an FR20 on 3.9.8 did. Its torque numbers are fixed and follow no load ([Joint torque](joint-torque.md)).
- **Port 8083 serves exactly one client** — a second connection is accepted at the TCP level but never receives a frame.
- **The Lua compiler's verdicts** — see below.
- **Assorted RPC facts** — `GetDO` faults `-506` (missing method), `FT_GetForceTorqueRCS` requires an argument despite its docstring, `FT_GetForceTorqueOrigin` answers `error 3` at every arity, an unreachable IK target returns `error 112`, and a soft-limit violation latches `main=1 sub=22` until it is reset.

## The Lua compiler

FWS validates a whole program before it will run it, and the fake reproduces how the real controller answers. `LuaUpLoadUpdate` returns **only `0` or `-1`** — the actual verdict goes to the controller log, whose filenames and mtimes do **not** reliably order it (the controller clock runs backwards across reboots, so an older log can look newer). The fake seeds that ordering trap on purpose: a client that picks the log by filename or mtime gets stale verdicts about the wrong program.

The compiler on this firmware produces one of four verdicts:

| Verdict | When |
|---|---|
| `success` | Every call is known and well-formed |
| `attempt to call global <fn> (a nil value)` | The function is not on this firmware |
| `bad argument #N to <fn> (Error number of parameters)` | The function exists but the argument count is wrong |
| `failed to query the database (the data does not exist)` | A call that looks a taught name up (`Lin`, `ARC`, `Circle` and 34 more) on a cell where nothing is taught |

Sixteen calls are kept by hand on v3.8.5.1 (`LUA_BUILTINS`), with the range of argument counts each one takes. For some of them more than one count was tried on the controller, which the probe below did not do:

| Function | Arity | Notes |
|---|---|---|
| `WaitMs` | 1 | `0` and higher counts rejected |
| `MoveJ` | 29 | |
| `MoveL` | 32–33 | 34 rejected |
| `PTP` | 1–20 | |
| `SetDO` / `SetToolDO` | 2–4 | |
| `SetAO` / `SetToolAO` | 2–3 | |
| `LoadTPD` / `MoveTPD` | 1 / 3 | |
| `FT_Control` | 24 | The manual says 21; the firmware wants 24 |
| `FT_Guard` | 26 | |
| `FT_Click` | 6 | |
| `Lin` / `ARC` / `Circle` | 11 / 1–40 / 1–40 | Present, but fail the point-name lookup on a cell with no taught points |

Every other name is answered as the upload-check probe of v3.8.5.1 measured it (`fws/protocol/lua_firmware.py`, served at `GET /api/v1/lua/firmware`). The probe uploaded one line per name, 282 names in all: at the argument count of FAIRINO's manual, or with one argument for the eight names with no documented count. Nothing was loaded or run.

| The probe's answer | Names | The fake |
|---|---|---|
| Compiled | 173 | Compiles at that count, and is refused at any other |
| Refused for its argument count | 21 | Refused at every count: no count is known to compile |
| "failed to query the database": the name it was given is not taught | 37 | Fails the same lookup at that count, and is refused at any other |
| Not on this robot software | 51 | "a nil value", as is a name the probe never asked |

The sixteen hand-kept calls are among the 282 (11 compiled, 2 were refused for their count, 3 failed the lookup). For those the hand-kept range decides.

A fake of another release (`FakeController.for_release("v3.9.8")`) lays the calls that were measured on an arm with that release over this table: `MoveL` takes 30 arguments on a fake of 3.8.1.1 or 3.9.8, and a fake of 3.9.8 knows `Pause`, `FT_FindSurface`, `FT_ComplianceStop` and the reads of pose and kinematics at the counts an FR20 accepted. The measured counts are in [Firmware support](firmware-support.md#lua-argument-counts). A script can add a call of its own: `fake.lua_builtins["Name"] = (min_args, max_args)`.

`PrintMsg` is documented in the manual but **absent** on this firmware — a program that calls it is rejected. The fake also models the wedged validator (a dead web socket returns `-1` at a fixed ~4.09 s with nothing written to the log), but that knob is part of the implementation detail, not the frozen scenario API.

### The static check before an upload

The gateway also checks a program's text without the controller
(`POST /api/v1/lua/lint`, the release check, program templates, and the MCP
tool `fws_lint_lua`). That check holds argument counts to what was measured
on the robot software the program is for: `MoveL` takes 30 arguments on the
FR20's 3.8.1.1 and 3.9.8, and 33 on the FR5's 3.8.5.1. The measured counts,
and what happens on a robot software nobody has measured, are in
[Firmware support](firmware-support.md#lua-argument-counts).

## A sander on the network

The simulator has no sander of its own. `FakeSanderBox` is a stand-in for the
box that a sander on the network is switched through, an OnRobot Compute Box
with one Sander: it takes the start and the stop, and it sends the sander's
feed. Give the gateway its address in the hardware profile, and the
[sanding routes](sanding.md#a-sander-behind-an-onrobot-compute-box) have a
sander to start, stop and read.

```python
import time

from fws.sanding import SandingHardware
from fws.testing import FakeSanderBox, gateway

with gateway() as g, FakeSanderBox() as box:
    held = g.take_control(("config", "motion"))
    hardware = SandingHardware(
        compliance="robot_ft", device="OnRobot Sander",
        force_min_n=5, force_max_n=100, tool_mass_kg=3,
        pad_diameter_mm=127, orbit_mm=5,
        speed_min_rpm=1000, speed_max_rpm=10000,
        sander_link={"host": box.host, "port": box.port})
    g.put("/api/v1/sanding/hardware", headers=held, json={
        "hardware": hardware.model_dump(), "confirm": True,
        "reason": "a sander for this test"})
    for _ in range(100):        # the gateway starts no sander it cannot see
        if (g.get("/api/v1/sanding/sander").json()["live"] or {}).get("fresh"):
            break
        time.sleep(0.05)

    on = g.post("/api/v1/sanding/sander/on", headers=held,
                json={"speed_rpm": 4000, "confirm": True})
    assert on.json()["confirmed"] and box.running and box.rpm == 4000

    off = g.post("/api/v1/sanding/sander/off")      # needs no lease
    assert off.json()["confirmed"] and not box.running
    assert box.calls == ["/api/dc/sdr/start/0/4000", "/api/dc/sdr/stop/0"]
```

What a test reads from it and sets on it:

| Attribute | What it is |
|---|---|
| `box.host`, `box.port` | Its address, on 127.0.0.1 and a free port |
| `box.calls` | The path of every command it got, in order |
| `box.running`, `box.rpm` | Whether the sander is switched on, and the speed its pad turns at now |
| `box.set_rpm` | The speed it was last given. The feed's `target_rpm` is this one, also after a stop |
| `box.answer_commands = False` | Every command is answered with HTTP 503 and changes nothing |
| `box.feed_paused = True` | The feed keeps its connection and sends nothing. After five seconds of that the gateway takes its feed for lost ([When the feed is lost](sanding.md#when-the-feed-is-lost)) |
| `box.error_flags`, `box.warning` | The fault flags and the warning number in the feed |
| `box.run_down_s = 0.8` | The pad turns on for that long after a stop: the feed says stopped at once, and its speed falls to 0 |
| `box.close()` | The box drops off the network |
| `FakeSanderBox(feed_interval_s=0.03)` | A faster feed than a real box's ten messages a second, for short waits in a test |
| `FakeSanderBox(device_id=2)` | The sander is the box's device 2, not its device 0 |

It has no `start()` and no `stop()`, because those are the sander's words:
it serves from the moment it is made until `close()`, or until the `with`
block ends.

What it has from a real box (web client 6.6.1, Compute Box firmware 150,
Sander firmware 2.0.2): the two command paths, the feed's frames and field
names, and a `target_rpm` that stays at the speed last set after a stop. In
five recordings of a Sander that had been set to 4000 rpm, the feed's
`target_rpm` read 4000 in every row, while the sander ran, at the stop and
minutes after it (18 and 19 Dec 2026).

And its flags after a stop. With `run_down_s` set, the feed says
`motor_stopped`, not running and neither ramping flag from the stop on,
while its speed still falls: `motor_stopped` is the box's word that it took
the stop, and no speed. The answers to two "off"s that met the Sander of
that cell at 4000 rpm, with the pad in the air, read so at 1939 rpm (28 Dec
2026) and at 3689 rpm (31 Dec 2026), each 0.07 s after the request. What the
gateway makes of it is in
[Switched off is not at rest](sanding.md#switched-off-is-not-at-rest).

Where it is weaker, or only a choice:

- **It stands at once.** A real Sander at 4000 rpm took about half a second
  with the pad in the air: a recording with a reading every 0.2 s read 14
  and 33 rpm 0.3 s after those two stops and 0 rpm 0.5 s after them. In the
  recordings of 18 and 19 Dec, one row every 0.21 s, the first row that was
  not running had a speed of 45 to 504 rpm, the next 0 to 3 rpm, and the one
  after 0 rpm. `run_down_s` models that, and the speed then falls in a
  straight line, which is a choice: how the speed of a real sander falls
  between two readings was not recorded, nor how long a pad turns that is
  pressed on work or that ran at another speed.
- **It reaches a new speed at once**, and never sets a ramping flag. The
  answer to an "on" on that cell read running and ramping at 0 rpm, and
  3996 to 4001 rpm eleven seconds later (28 Dec 2026). How long a real
  sander takes to run up was not recorded.
- **It takes any whole number as a speed.** What a real box does with one
  outside 1000 to 10000 rpm is not known, and the gateway never sends one.
- **Its answers to a command are a choice.** The body `ok`, and 404 for a
  path it does not know or a command for another device than its own. None
  of the three was recorded from a real box. The gateway reads only the
  status.
- **Its feed is thin.** It sends the sander alone and never pings, and the
  temperature, power and vibration in it are fixed numbers. `warning` is 0
  until a test sets it; a real Sander read 32 there while it was off, with
  no fault flag set.

`fws --simulator` does not start one. A sander's address is part of the
hardware profile, which is set through the API as above.

## Where it is deliberately stricter or weaker

Faithful does not mean identical. Known, intentional departures:

- **Stricter on argument counts.** The fake validates RPC arity where the real controller is looser — `MoveL` insists on a 33-element array, tool frame ids on `1–15`, work-object ids on `0–14`, and so on. A malformed call fails in CI rather than moving a real arm.
- **Weaker Lua parsing.** The compiler only recognises a call that is a whole statement on its own line (matched by a simple regex). Calls nested in expressions or control flow, and calls through a table (`RB.MoveL = MoveL`), are not analysed, so a program the fake calls `success` is not a guarantee the real compiler agrees. A function that the file defines may be called anywhere in it: the fake keeps no scopes.
- **The Lua compiler follows the release only where an arm was measured.** A fake of 3.8.1.1 or 3.9.8 takes the measured calls from the lowest to the highest count the arm accepted, and refuses every other count of them, though nobody gave the arm most of those. What was not measured on that release it answers as v3.8.5.1 does, which is a guess, and so does a fake of a release with nothing measured.
- **Two hand-kept calls differ from the probe.** `PTP` compiles in the fake with 1 to 20 arguments; in the probe its point name was not taught and the lookup failed. `Circle` takes up to 40 arguments in the fake and fails the point lookup; the probe compiled it with the manual's 51.
- **Stricter on the counts of a probed call.** The probe gave each name one argument count. The fake refuses every other count of it, though nothing is known about those on the controller. A call that the probe saw refused for its count (`NewSpiral`, `ServoCart` and 17 more) is refused at every count, the right one included, because nobody found the right one. A script that knows it can set it: `fake.lua_builtins["NewSpiral"] = (n, n)`.
- **It runs nothing.** The upload check of 3.9.8 runs the script against stub functions, and can refuse a valid script that uses what a call returns (measured on an FR20, 17 Dec 2026). The fake reads the text only and passes such a script.
- **The default jog latency is fast.** As above, `gateway()` uses a 0.05 s start latency for speed; construct your own `FakeController()` for the real >270 ms.
- **File-transfer ports stay bound.** On hardware the transfer ports appear roughly 250 ms *after* the matching `FileUpload`/`FileDownload` RPC, so a client must retry the connect. The fake keeps them bound throughout — a client cannot discover an ephemeral port that does not exist yet — so it does **not** exercise that retry path.

!!! danger "The fake is a test double, never a safety check"
    Passing every test against the simulator tells you your client is well-formed. It tells you nothing about the physical cell. FWS is not a safety device; none of its stops are emergency stops. The only emergency stop is the physical button wired per ISO 13850. Read [Safety](safety.md) before you point any of this at a real arm.