# Safety

FWS sits between a network and a machine that can move and can injure someone.
Read this before connecting it to a robot.

## FWS is not a safety device

No endpoint in FWS is an emergency stop. The only emergency stop is the
physical button wired per ISO 13850. FWS carries no safety-rated function and
is **not** certified to ISO 10218, ISO/TS 15066, IEC 61508 or ISO 13849.

The stop endpoints are software-implemented **functional** stops. They depend
on a network link, a host, a Python process and controller firmware — any of
which can fail at the moment you need them. They are a convenience, not a
protective measure. Keep the physical E-stop within reach.

## The stop path

`POST /api/v1/motion/stop` is never authenticated, never gated, and always
returns 200. A client whose key is wrong, expired or fumbled must still be able
to stop the arm; a stop that can fail teaches people to retry instead of
reaching for the physical button.

Its span of control is the motion FWS itself started — jogs, program-space
moves, and its own path runners. It does **not** stop motion started from the
teach pendant, a Lua program already running on the controller, or another
client on the robot network. That limit is a property of the system, not a bug.

Every call FWS makes to the controller goes through one connection, one at a
time, and so does a stop. A stop goes to the front of that queue. A read that
is on the wire it ends; a command that is on the wire it waits for, up to the
call timeout. Before 0.1.0a25 it waited for a read as well, and on one arm
the `ProgramStop` of a stop went out 5.1 s after the stop was asked for.
Whether a controller serves a stop at once while it still owes the answer to
a read that was ended early has not been measured (`docs/field-notes.md`).

A stop request also needs a thread of the gateway's web server to run on.
Since 0.1.0a25 stops have threads that nothing else uses. Before, a stop
shared them with every other request, and on the simulator it waited 9.9 s
for one while 45 requests were waiting for the controller. A stop that has
reached the gateway is sent even when its client hangs up before the answer.

What a request to the gateway asked for before a stop is not carried out
after it. Since 0.1.0a25 only a stop's calls are sent while a stop routine
runs, and a command that a request asked for before the routine had ended
is not sent: the request is answered `409` with `detail.code`
`overtaken_by_stop`. Before, whatever waited for the link was sent as soon
as the stop was through, and on the simulator a request to start a program
started it after the stop. This holds for requests to this gateway. It does
not hold for a command that was already on the wire, which the stop waits
for, or for the pendant and other clients of the controller
(`docs/control-and-safety.md`).

It holds as well for the commands that do not go over that link: the start
of a sander that is switched over the network, a write to an output on a
Modbus device, and what changes something through the controller's shell or
file service where those are turned on. The sander's box takes its commands
in the order they reach it, and the gateway cannot hold that order. Where a
stop and a start cross on their way to the box, the gateway tells the box
to stop once more and says in its answer whether the box took that.

Switching a sander off (`POST /api/v1/sanding/sander/off`) is not a stop:
it switches the sander and touches nothing else. Since 0.1.0a25 it has the
last word for the sander: an "on" that was asked for before it is not
carried out after it, and is answered `409` with `detail.code`
`overtaken_by_off`.

The physical stop depends on none of this.

## Signals, grippers and other machines

FWS can read and write the cell's inputs and outputs by name, drive a gripper
and talk Modbus TCP to a machine or a tool controller (`docs/io.md`). None of
that is a safety function:

- A door switch, light curtain or enabling signal that protects a person must
  be wired to the controller's safety inputs or a safety relay. Reading it
  through FWS shows it; it does not protect anyone.
- Every stop drives the outputs that carry a safe value, including tool and
  Modbus outputs. They are commanded, never confirmed, and a Modbus device
  that does not answer is reported as failed without delaying the motion
  stop. An output that must be off for a person to be safe needs a hardwired
  interlock as well.
- A stop does not open the gripper. A gripper that must release, or must not
  release, on loss of power or air is a property of the gripper and its valve,
  not of this software.
- "Grip confirmed" is a sensor reading taken over a network a few times a
  second. A program that carries a part checks the sensor itself.
- Writes go by name, to signals marked writable, on devices named in the
  config file. FWS will not write a Modbus address chosen through the API and
  will not treat the controller's own address as a Modbus device.

## What FWS refuses to do

These refusals are enforced in code, in the driver, below the API:

1. **XML-RPC introspection** (`system.listMethods` and friends), which can put
   the controller into a bad state.
2. **Firmware and OS writes** — the firmware-upgrade paths, the joint-parameter
   upgrade, the EtherCAT slave boot mode and the raw slave-file write. The
   refusal is derived and tested so it cannot drift from the command registry
   it backstops. One opt-in exception, off by default
   (`features.enable_controller_updates`): `POST /system/updates/install`
   installs a robot software package (`SoftwareUpgrade`), behind the config
   lease held by a named client, the package's sha256, a typed confirmation,
   a disabled arm, an idle controller with no fault, and a backup taken
   first. It runs once and is never retried. Joint drive firmware (boot mode,
   `SetSysServoBootMode`, `SlaveFileWrite`) stays refused with no exception:
   a failed drive flash can leave a joint dead. See `docs/updates.md`.
3. **Controller shutdown**, by default. `ShutDownRobotOS` switches the
   controller off with no API to switch it back on, so it stays on the refusal
   list. A single opt-in endpoint (`POST /system/shutdown`, disabled by
   default) exists behind the control lock and two explicit confirmations;
   recovery still requires a person at the machine.
4. **Raw byte writes to robot ports.** Liveness probes connect and close only.

Apart from these four, the driver never writes a number XML-RPC cannot
carry: not-a-number, an infinity, or an integer beyond 32 bits. Python reads
the first two from a request body and its XML-RPC library would send them as
text; what a controller does with that in a move is not known. This is a
rule of the protocol and not a guard, so full access does not lift it. The
stop path is not checked: its arguments are the gateway's own, and a stop
that is refused is the worse mistake.

## Tool, frame and payload setup

Setup data is safety-relevant without being a safety function: a wrong tool
point moves every later target, and a wrong payload weakens collision
detection. So teaching and saving never touch the controller, and writing an
entry to it (`POST /api/v1/cell/.../apply`) needs the `config` lease held by
the caller, `confirm`, and a recorded reason, and is refused while a program
runs. The setup routes send no motion command. See `docs/setup.md`.

## Developer full access

`features.full_access` (`--full-access`) turns **every software guard above
off at once**, including all four refusals in the previous section. It exists
because a developer working on their own cell should not have to fight their
own tooling: with it on there is no control lease, no confirmation, no jog
bound, no soft-limit pre-flight, and every command in the registry goes
through to the controller.

It is off by default and announces itself loudly when on (startup banner,
`GET /`, config summary).

Understand precisely what you give up:

- **A wrong argument can end the controller.** The firmware-write commands
  become callable. `ShutDownRobotOS` becomes callable, and there is no API to
  power the controller back on — recovery needs a person at the machine.
- **`system.listMethods` becomes callable**, and it can put the controller
  into a state that needs a restart.
- **Nothing pre-checks a move.** No jog ceiling, no soft-limit standoff, no
  IK pre-flight. The physical E-stop is the only thing between a wrong number
  and the arm.
- **No lease means no watchdog.** If your client dies mid-move, nothing
  notices and nothing stops.

Use it on a cell you control physically, standing where you can reach the
E-stop. Do not run it on a shared or remote cell, and do not leave it on in
anything resembling production.

## The robot network is hostile by design

A Fairino controller exposes FTP, telnet and an unauthenticated `qconn` on the
same network as the arm. FWS cannot change that. The practical consequence:
**anyone who can reach the robot network already controls the robot
completely, with or without FWS.**

FWS defends the boundary between *your* network and the robot network. That is
why it binds to loopback by default and refuses to start on a non-loopback
address without authentication configured. It does not expose the robot network
and does not proxy it.

## Deployment expectations

FWS assumes:

- it runs on a host with the robot network on one interface and your network on
  another;
- that host is the only thing on the robot network besides the controller;
- it binds to `127.0.0.1` and is reached over an SSH tunnel, **or** binds
  elsewhere with authentication enabled — it refuses the unsafe combination
  rather than warning about it.

If you put the robot network on your office network, no configuration of FWS
makes that safe.
