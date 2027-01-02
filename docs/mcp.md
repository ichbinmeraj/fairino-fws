# The MCP server

The FWS MCP server, `fws-mcp`, connects an AI assistant (Claude Desktop, Claude Code, Cursor, VS Code
and any other MCP client) to a Fairino robot through FWS. The assistant can read
the robot, explain its faults, check Lua and draft programs. **It cannot move
the arm.**

## Install and run

```bash
pip install "fairino-fws[mcp]"
fws --simulator            # or a gateway in front of a real controller
fws-mcp                    # speaks MCP over stdio
```

It reads two environment variables:

| Variable | Default | |
|---|---|---|
| `FWS_URL` | `http://127.0.0.1:8000` | the gateway to talk to |
| `FWS_API_KEY` | none | a key, when the gateway requires one |

### Claude Desktop, Cursor and other JSON-configured clients

```json
{
  "mcpServers": {
    "fws": {
      "command": "uvx",
      "args": ["--from", "fairino-fws[mcp]", "--prerelease", "allow", "fws-mcp"],
      "env": { "FWS_URL": "http://127.0.0.1:8000" }
    }
  }
}
```

Or, with FWS installed in a virtual environment, use the full path to that
environment's `fws-mcp` as `command` and no `args`.

### Claude Code

```bash
claude mcp add fws --env FWS_URL=http://127.0.0.1:8000 -- fws-mcp
```

## What it can do

| Tool | What it does |
|---|---|
| `fws_overview` | Start here: health, version, robot identity, mode, who holds control. |
| `fws_robot_state` | What the arm is doing: joints, TCP, force/torque, program and fault state, mode and motion, each with its age and how far it is trusted. |
| `fws_firmware_support` | This controller's firmware and what FWS knows about it. |
| `fws_capabilities` | What this controller answers to. |
| `fws_current_faults`, `fws_explain_fault`, `fws_explain_error_code`, `fws_alarm_history` | Faults in plain words. |
| `fws_arm_model` | This arm's link lengths, joint ranges and reach, and where the numbers come from. |
| `fws_frames_and_payload`, `fws_list_poses`, `fws_io` | Tool and work frames, payload, limits, named poses, named I/O. |
| `fws_list_programs`, `fws_read_program` | Programs on the controller. |
| `fws_lint_lua`, `fws_lua_function` | Check Lua for this controller's robot software, or for one you name (`firmware`); how a Lua function is called, and the argument counts measured for it on each robot software. |
| `fws_validate_program` | Check a program's motion targets against kinematics and soft limits, without running it. |
| `fws_forward_kinematics` | TCP pose for given joints. Pure computation. |
| `fws_draft_program`, `fws_list_drafts` | Draft a program from plain words ([Programs from a prompt](prompt.md)). A person reviews and deploys it in FWS. |
| `fws_get` | Any other GET route under `/api/v1`. |

To see these answer on a simulated cell in five minutes, run the
[MCP demo](mcp-demo.md).

Two resources come with it: `fws://rules` (the rules an assistant must follow,
also sent as the server's instructions) and `fws://openapi` (the full API).

## What it will not do

No tool jogs, moves, enables, loads, runs, stops, switches an output, resets a
fault or changes configuration. The server talks only to the gateway's HTTP
API, so authentication, [read-only mode](control-and-safety.md) and the audit
trail apply unchanged. Its requests carry the name `fws-mcp`
(`X-FWS-Client`), under which the gateway lists
[what an assistant asked](events-and-observability.md#get-apiv1systemclients-who-is-asking). Its only write is a program draft, which cannot run
until a person approves and deploys it. A test fails if any tool sends a
request outside that list.

On a [read-only](control-and-safety.md) gateway every request that is not a
`GET` is refused, so the four tools that send a `POST` (`fws_lint_lua`,
`fws_validate_program`, `fws_forward_kinematics`, `fws_draft_program`) answer
with that refusal. The reading tools are unaffected.

That is deliberate. An assistant is good at reading state, explaining faults
and writing programs; deciding when a machine moves stays with the person at
the cell. If command tools are ever added, they will go through the same
lease, confirmation and audit as the HTTP routes and be off unless the
operator turns them on.

FWS is not a safety device, and neither is this server. Read [Safety](safety.md).
