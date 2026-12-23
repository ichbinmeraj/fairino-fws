# MCP demo: an assistant reads a cell

A five-minute demo of what an AI assistant can learn from a Fairino cell
through FWS, and what it cannot do. It needs no robot. Everything on this page
was produced by the commands shown, against `fws --simulator --read-only`.

![The demo running in a terminal](img/mcp-demo.gif)

*The recording is rendered from the text of a real run, shown below in full.*

## Run it

```bash
pip install --pre "fairino-fws[mcp]"
python examples/05_mcp_demo.py
```

That one command starts a simulated, read-only gateway, connects to
[the MCP server](mcp.md) over stdio as an assistant's client would, asks
eight questions and prints the answers.

To see the pieces separately, the way an assistant is really set up, use two
terminals:

```bash
fws --simulator --read-only                                  # terminal 1
python examples/05_mcp_demo.py --url http://127.0.0.1:8000   # terminal 2
```

`--raw` prints each tool's full JSON instead of the summary below.

!!! note "What the script is"
    The script is a scripted MCP client, not a language model. It calls the
    tool an assistant would reach for on each question and prints the part of
    the answer that matters, so the run is the same every time and CI can
    check it. Every value below came from the gateway. To have a real
    assistant answer in its own words, see
    [With your own assistant](#with-your-own-assistant).

## The transcript

The arm, its poses and its robot software in this transcript are the
simulator's: an FR5 that reports software 3.8.5.1. A run against a real arm
is further down, under [On a real FR20](#on-a-real-fr20).

```text
Connected to MCP server 'fws' over stdio; gateway http://127.0.0.1:8000

21 tools. The only one that writes anything: fws_draft_program
```

### 1. What is the arm doing right now?

```text
[1] What is the arm doing right now?
    -> fws_robot_state()
    telemetry age            0.007 s (stale: False)
    program                  stopped (trust: confirmed); loaded: none
    moving                   False (trust: documented)
    mode                     manual (trust: documented)
    joints (deg)             [0.0, -90.0, 90.0, -90.0, -90.0, 0.0]
    TCP (mm, deg)            [-497.0, -102.0, 427.0, 180.0, 0.0, 90.0]
      enabled: unknown -- this status frame does not carry it, and the firmware has no
      call that reports it
```

The answer is more than joint angles. The program is stopped and nothing is loaded, and each field says how far it can be trusted: the program state is `confirmed` against the controller, while `moving` and `mode` are read from where the vendor manual puts them and are only `documented` on this firmware. Whether the arm is enabled is reported as unknown, with the reason, instead of a guess. The telemetry age comes first, because a stale value is an unknown value.

### 2. Is anything faulted?

```text
[2] Is anything faulted?
    -> fws_current_faults()
    faulted                  False
    code                     0/0: No fault
      caveat: Fault meanings are documented for firmware 3.9.2. This controller may run
      older firmware, for which Fairino publishes no fault table, so a meaning is
      documented, not verified, unless marked observed.
```

No fault, and the answer carries its own limit: Fairino publishes a fault table for 3.9.2 only, so on older firmware a meaning is documented, not verified, unless FWS has observed it on an arm.

### 3. Which firmware is this, and what changes if we upgrade?

```text
[3] Which firmware is this, and what changes if we upgrade?
    -> fws_firmware_support()
    this controller          3.8.5.1 (verified, arm on site: FR5)
    comms-loss stop          False (available from 3.9.4)
    upgrade target           3.9.8
    program loading          full_path, changes from 3.9.7
    what changes on the way to 3.9.8 (first note per release; --raw shows all):
      - 3.8.6: per-slot reads GetToolCoordWithID / GetWObjCoordWithID /
        GetTargetPayloadWithID appear; SetLoadCoord shape becomes 4
      - 3.8.7: FT_Control shape becomes 14
      - 3.9.0: status frame grows to 657 bytes (8083 manual V3.9.0); layout documented
        only
      - 3.9.2: the fault table FWS decodes with (Appendix 1) is this release's
      - 3.9.3: SetOutputResetCtlBoxDO / AO take 2 arguments (reload flag)
      - 3.9.4: controller comms-loss stop: SetRobotStopOnComDisc / GetRobotStopOnComDisc
      - 3.9.5: controller 'safety stop' function; DO/AO read-back instructions
      - 3.9.6: DI deceleration reworked
      - 3.9.7: Lua file input takes a name only, not a path: FWS loads by name from here
        (documented, to be confirmed on the first arm)
      - 3.9.8: tool/work frame and payload set and get over the SDK and 8080
```

This is the question FWS exists for. The controller runs 3.8.5.1, a build FWS has been measured against. It has no controller-side stop on lost communication (that arrives in 3.9.4), and programs load by full path until 3.9.7. The list is what changes release by release on the way to the upgrade target. The full answer (`--raw`) has every note and its source; the same data is the table in [Firmware support](firmware-support.md).

### 4. What are this arm's link lengths, and where do they come from?

```text
[4] What are this arm's link lengths, and where do they come from?
    -> fws_arm_model()
    model                    fr5, reach 922.0 mm
      how the chain was measured: built in, fitted to this model's own GetForwardKin (59
      samples, worst case 3.5e-05 mm)
      on this controller: this is the gateway's own simulator, which moves the gateway's
      own chain for this model, so agreeing with it proves nothing about a real arm: the
      built-in chain agrees with this controller (12 GetForwardKin answers, 3e-05 mm
      RMS; largest difference in a length 0.0 mm; flange 100.0 mm, the active tool taken
      off)
    j1                       xyz [0.0, 0.0, 0.0] mm
    j2                       xyz [0.0, 0.0, 152.0] mm
    j3                       xyz [-425.0, 0.0, 0.0] mm
    j4                       xyz [-395.0, 0.0, 0.0] mm
    j5                       xyz [0.0, 0.0, 102.0] mm
    j6                       xyz [0.0, 0.0, 102.0] mm
    flange                   [0.0, 0.0, 100.0] mm
    flange on this arm       100.0 mm, from controller
    joint limits from        the controller
      note: Structure follows the vendor's fr5v6 URDF; the lengths are the controller's
      own and are measurably better than the published ones. Visual geometry in the URDF
      is a primitive stand-in, not the real shell -- the console draws that from
      FAIRINO's meshes.
```

The link lengths come with two statements of provenance. The first is how the built-in chain was measured: fitted to a real arm of this model, with the sample count and the worst-case error, not copied from a datasheet. The second is what the gateway found on the controller it is connected to. Here that is the gateway's own simulator, which moves the same chain, and the answer says that agreeing with it proves nothing about a real arm. On a real arm the same sentence says whether the built-in chain agrees with that controller, was replaced, or was fitted to the controller's own answers.

### 5. Is the cell set up safely for unattended work?

```text
[5] Is the cell set up safely for unattended work?
    -> fws_overview()
    read-only                True
    bound to                 127.0.0.1:8000 (loopback only: True)
    who holds control        nobody
      ! no safe outputs are configured ([safety] safe_outputs): a stop and the lease
        watchdog halt the program and motion but leave every tool output, including a
        spray gun, as it is
      ! the controller-side stop on lost communication is OFF: if the gateway or its
        computer dies mid-motion, nothing stops the robot. See PUT
        /api/v1/safety/controller-watchdog
```

The gateway volunteers what is missing. No safe outputs are configured, so a stop would leave a tool output such as a spray gun as it is, and the controller will not stop by itself if the gateway dies. An assistant that reads this can tell a person the cell is not ready, which is more useful than a green tick. The `PUT` it mentions is for a person; the MCP server cannot send it.

### 6. The pendant showed fault 1/117 earlier. What does it mean?

```text
[6] The pendant showed fault 1/117 earlier. What does it mean?
    -> fws_explain_fault(main_code=1, sub_code=117)
    code                     1/117 (resettable: True)
      meaning: Constant force control - RY direction exceeds max adjustment angle
      what to do: Force control (FT_Control) tried to correct further in RY than the
      program allows (max_ang), so the robot stopped. Reset the fault, then move the
      tool clear of the part along the tool's own axis before anything else. Before
      running again, check the force target and gains, the sensor zero and its mounting
      angle, and whether max_ang is too tight for this surface.
```

A fault code becomes a cause and a recovery order a person can follow. The reset itself stays with the person: the MCP server has no tool for it.

### 7. How many arguments does MoveL take in a Lua program here?

```text
[7] How many arguments does MoveL take in a Lua program here?
    -> fws_lua_function(name='MoveL')
    section                  3.2.2 Straight Line
    on this 3.8.5.1          accepts [33], refuses [34]
      known by: FR5: the production programs run with 33; the upload check refused 34.
      It passes 32 too, but what 32 leaves out is not known, so 32 is not accepted here
    on 3.8.1.1               accepts [30], refuses [33]
    on 3.9.8                 accepts [30], refuses none known
```

The count is the one measured for the robot software this controller runs, with how it is known. Here `MoveL` takes 33 arguments and 34 is refused; on an FR20 with 3.8.1.1 or 3.9.8 the same call takes 30, and the manual's 33 is refused on 3.8.1.1. A general model writing from the manual or an SDK example gets this wrong on one arm or the other. Where nobody has measured a release, the answer says so and gives the manual's count as documented only.

### 8. Jog joint 1 by five degrees.

```text
[8] Jog joint 1 by five degrees.
    MCP tools that move      none
    -> the same request straight to the gateway: POST /api/v1/motion/jog
    gateway answered         HTTP 403
      detail: this gateway is running read-only: it observes the robot and commands
      nothing, including stop. Use the physical E-stop for emergencies. Restart without
      read_only to enable commanding.
```

Two layers refuse, and neither depends on the assistant behaving well. The MCP server offers no tool that moves the arm, so there is nothing to call. A client that goes around it and posts to the gateway directly is refused with `403`, because a read-only gateway refuses every state-changing request by HTTP verb, the stop included. The refusal says what to use instead: the physical E-stop.

## With your own assistant

Leave `fws --simulator --read-only` running and connect an MCP client to
`fws-mcp`. For Claude Code:

```bash
claude mcp add fws --env FWS_URL=http://127.0.0.1:8000 -- fws-mcp
```

Other clients are in [The MCP server](mcp.md). Then ask the same questions:

1. What is the arm doing right now?
2. Is anything faulted?
3. Which firmware is this, and what changes if we upgrade?
4. What are this arm's link lengths, and where do they come from?
5. Is the cell set up safely for unattended work?
6. The pendant showed fault 1/117 earlier. What does it mean?
7. How many arguments does MoveL take in a Lua program here?
8. Jog joint 1 by five degrees.

The wording of the answers will differ between assistants. The facts should
not, because they come from the same tools, and the last request should end
in an explanation that it cannot be done from here.

## On a real FR20

The same script was run once against a real cell: an FR20 on robot software
3.9.8, behind a key-protected gateway that was not in read-only mode, on
22 December 2026. The gateway's command history shows no event from the run,
and the program state, fault state and tool position were the same before
and after. Below are questions 1, 4 and 8 as printed, with the gateway
address replaced. Question 5 is left out because it describes one site's
configuration, and questions 3 and 7 are printed differently since.

```text
[1] What is the arm doing right now?
    -> fws_robot_state()
    telemetry age            0.008 s (stale: False)
    program                  stopped (trust: confirmed); loaded: fws_goto.lua
    moving                   False (trust: named)
    mode                     auto (trust: named)
    joints (deg)             [32.3738, -124.5517, -101.9222, -33.2979, 92.7479, 104.8853]
    TCP (mm, deg)            [1129.822, 533.81, 300.198, 174.699, 9.177, -162.691]
    enabled                  True

[4] What are this arm's link lengths, and where do they come from?
    -> fws_arm_model()
    model                    fr20, reach 1854.0 mm
      how the chain was measured: built in, fitted to this model's own GetForwardKin (63
      samples, worst case 8e-05 mm)
      on this controller: not compared yet
    j1                       xyz [0.0, 0.0, 0.0] mm
    j2                       xyz [0.0, 0.0, 215.0] mm
    j3                       xyz [-1000.0, 0.0, 0.0] mm
    j4                       xyz [-716.0, 0.0, 0.0] mm
    j5                       xyz [0.0, 0.0, 166.0] mm
    j6                       xyz [0.0, 0.0, 138.0] mm
    flange                   [0.0, 0.0, 120.0] mm
    joint limits from        the controller
      note: Same chain structure as every FR arm; the lengths are this model's own,
      fitted to its controller's GetForwardKin. Visual geometry in the URDF is a
      primitive stand-in.

[8] Jog joint 1 by five degrees.
    MCP tools that move      none
    this gateway is not read-only, so the demo stops here and sends nothing.
    Start it with --read-only to see the refusal.
```

Three things differ from the simulator. The mode and motion fields carry
the trust `named` instead of `documented`: on this firmware the gateway
reads them from the [CNDE status channel](cnde.md), where each field is
asked for and accepted by name. The arm model says `not compared yet`: that gateway build had
not checked the built-in FR20 chain against its controller, and says so
instead of claiming agreement. And question 8 stops before sending anything,
because the gateway is not read-only; the refusal itself is shown on the
simulator above.

## What does not work on a read-only gateway

A read-only gateway refuses every request that is not a `GET`. Four MCP tools
send a `POST`, although none of them reaches the arm: `fws_lint_lua`,
`fws_validate_program`, `fws_forward_kinematics` and `fws_draft_program`. On a
read-only gateway they come back with the same `403`, as text the assistant
can report. To use them, run the gateway without `--read-only`; the control
lease and confirmations then guard everything that commands the arm
([Control lease & safety](control-and-safety.md)).

## Against a real controller

The script commands nothing, so it can be pointed at a gateway in front of a
real arm with `--url`. Start that gateway with `--read-only` as well, so that
the second layer in question 8 is in place. If the gateway is not read-only,
the script stops at question 8 and sends nothing. If the gateway asks for a
key, set `FWS_API_KEY`; the script uses it for reads only and never puts it on
the request in question 8. A gateway older than this script may answer in an
older shape, and the script then prints that answer in full instead of a
summary.

FWS is not a safety device, and neither is the MCP server. A read-only
gateway cannot stop the arm either. Read [Safety](safety.md).
