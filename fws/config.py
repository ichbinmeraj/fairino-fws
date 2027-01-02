"""FWS configuration. Precedence: CLI flags > environment > config file >
defaults. Defaults are the refusing/secure ones."""
from __future__ import annotations

import difflib
import ipaddress
import json
import os
import pathlib
import tomllib
import typing
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from . import request_log
from .finite_model import FiniteModel

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


class _Section(FiniteModel):
    """A model the settings are read into: a section, or a table inside one.

    It refuses a key it does not have. A model that takes any key takes a
    mistyped one too, and then `z_flor_mm = 120` under `[limits]` is a
    configuration that passes and a gateway with no floor. `Settings` has
    always refused a section it does not know; this makes the same true
    inside one. tests/test_a_setting_the_gateway_does_not_know.py asks
    every model the settings reach.

    Its refusals do not repeat what was typed: a setting can be a password.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class RobotSettings(_Section):
    """Robot connection settings."""

    ip: str = Field(
        default="192.168.57.2",
        description="Controller address. 192.168.57.2 is the default on the "
                    "user LAN port; plug into the teach port instead and it "
                    "is 192.168.58.2.",
    )
    rpc_port: int = Field(default=20003, ge=1, le=65535)
    telemetry_port: int = Field(default=8083, ge=1, le=65535)
    telemetry_source: Literal["8083", "cnde", "auto"] = Field(
        default="8083",
        description="Where live status comes from. 8083: the fixed status "
                    "frame, whose fields earn trust by evidence. cnde: the "
                    "vendor's CNDE channel on TCP 20005 (robot software "
                    "3.9.5 and later), where every field is asked for and "
                    "answered by name. auto: CNDE when the controller "
                    "offers it, and the 8083 frame until it does; "
                    "recommended from robot software 3.9.5. See "
                    "docs/cnde.md.",
    )
    cnde_port: int = Field(default=20005, ge=1, le=65535)
    cnde_period_ms: int = Field(
        default=50, ge=8, le=200,
        description="CNDE frame period. The manual allows 1 to 200 ms.")
    upload_port: int = Field(default=20010, ge=1, le=65535)
    download_port: int = Field(default=20011, ge=1, le=65535)
    rpc_timeout_s: float = Field(default=5.0, gt=0, le=120)
    rpc_connect_timeout_s: float = Field(
        default=1.0, gt=0, le=30,
        description="How long one attempt to connect to the RPC port may "
                    "take. The controller closes the port after every reply, "
                    "so every call connects anew; while a program runs a "
                    "3.9.8 controller was seen ignoring connects, and the "
                    "kernel's own retries then took past rpc_timeout_s.",
    )
    rpc_connect_attempts: int = Field(
        default=2, ge=1, le=5,
        description="Fresh connect attempts per call before it fails. "
                    "Nothing has been sent when a connect fails, so a retry "
                    "cannot repeat a command.",
    )
    offline_after_failures: int = Field(
        default=3, ge=0, le=100,
        description="Consecutive transport failures before the driver stops "
                    "dialling for a moment. Without this, an unreachable "
                    "controller makes every caller wait out its own socket "
                    "timeout behind one lock until the gateway stops "
                    "answering HTTP at all. Set 0 to disable -- appropriate "
                    "against a simulator being hammered in-process, where a "
                    "burst of failures means load rather than an absent robot.",
    )
    trust_unlisted_firmware: bool = Field(
        default=False,
        description="On a firmware outside FWS's table (newer than the "
                    "newest release it knows, or older than the oldest), "
                    "send motion calls whose shape has changed between "
                    "releases anyway, in the newest known shape. Off by "
                    "default: such a call is refused and "
                    "GET /api/v1/system/firmware says why. Turn on only "
                    "after checking the vendor's notes for that release.",
    )
    ask_payload_during_program: bool = Field(
        default=False,
        description="Send GetTargetPayload and GetTargetPayloadCog while a "
                    "program runs or is paused as well. Off by default: on "
                    "an FR20 on robot software 3.9.8 the controller took 2 "
                    "to 5 s over each of them then, with the one link to it "
                    "held, so the gateway answers from the last answer "
                    "instead. For one measurement on an arm: how long a "
                    "stop takes while the controller owes the answer to "
                    "such a read. GET /api/v1/system/health carries a "
                    "warning for as long as it is on.",
    )
    telemetry_reconnect_s: float = Field(
        default=2.0, gt=0, le=60,
        description="Backoff before reconnecting the telemetry stream. Keep "
                    "this LONGER than any keepalive detection window "
                    "configured on the controller, or FWS races the "
                    "controller for its own single-client slot.",
    )

    @field_validator("ip")
    @classmethod
    def _valid_ip(cls, v: str) -> str:
        try:
            ipaddress.ip_address(v)
        except ValueError as e:
            raise ValueError(f"robot.ip must be an IP address, got {v!r}") from e
        return v


class ServerSettings(_Section):
    bind_host: str = Field(
        default="127.0.0.1",
        description="Loopback by default. Reach FWS from elsewhere with an "
                    "SSH tunnel rather than by binding wider.",
    )
    port: int = Field(default=8000, ge=1, le=65535)
    data_dir: pathlib.Path = Field(
        default=pathlib.Path("."),
        description="Where site-specific state (taught points) is kept.",
    )
    read_only: bool = Field(
        default=False,
        description="Refuse every operation that could change controller "
                    "state: only GET, HEAD, OPTIONS and the telemetry "
                    "WebSocket are served. This includes POST /motion/stop "
                    "-- a gateway that can stop a program someone else "
                    "started is not read-only. Use the physical E-stop.",
    )

    state_stream_max_hz: float = Field(
        default=50.0, ge=1.0, le=125.0,
        description="The fastest a client may ask /ws/state to push "
                    "(?hz=N; 10 when not asked). Up to 125, the fastest "
                    "CNDE rate (robot.cnde_period_ms 8), so a client can get "
                    "every frame. Each push is a JSON document; measure the "
                    "Pi's CPU before going above 50.",
    )
    recorder_hz: float = Field(
        default=10.0, ge=1.0, le=125.0,
        description="Flight recorder sample rate, up to the fastest CNDE "
                    "rate (125). The rolling buffer holds "
                    "60 s at this rate; at 100 Hz an explicit recording "
                    "writes about 2 MB a minute.",
    )
    access_log: Literal["all", "changes", "off"] = Field(
        default="all",
        description="Which requests get a line in the gateway's log "
                    "(fws/request_log.py). all: every request. changes: a "
                    "request that can change something, and one that was "
                    "refused or failed. off: none. A cell's own programs "
                    "read the gateway many times a second; with a line for "
                    "each, a small journal holds a few hours, and what the "
                    "gateway wrote itself goes with them. Set changes only "
                    "where no program reads request lines out of the log.",
    )

    @property
    def is_loopback(self) -> bool:
        return self.bind_host in LOOPBACK_HOSTS


class LimitSettings(_Section):
    """Motion caps enforced server-side, on top of the controller's own soft
    limits (never replacing them)."""

    jog_max_deg: float = Field(default=15.0, gt=0, le=90)
    jog_max_mm: float = Field(default=50.0, gt=0, le=500)
    rotation_max_deg: float = Field(default=15.0, gt=0, le=90)
    jog_max_vel_pct: float = Field(default=30.0, gt=0, le=100)
    limit_margin_deg: float = Field(
        default=0.5, ge=0, le=10,
        description="Standoff kept from every joint soft limit.",
    )
    z_floor_mm: float | None = Field(
        default=None,
        description="Refuse any commanded pose below this TCP height. Unset "
                    "means no floor, which is only sensible if nothing is "
                    "mounted below the robot.",
    )


class ZoneSettings(_Section):
    """Keep-out and keep-in zones (fws/zones.py). An operational guard in the
    gateway, never a safety function; the zones themselves are data, edited
    through /api/v1/zones and kept in server.data_dir/zones.json."""

    enabled: bool = Field(
        default=True,
        description="Check typed motion against the stored zones. With no "
                    "zones stored this costs nothing and changes nothing.")
    model: Literal["auto", "fr5", "fr20"] = Field(
        default="auto",
        description="Which arm's geometry to check with. 'auto' reads the "
                    "controller's model string; an arm the gateway has no "
                    "geometry for refuses motion while zones exist.")
    margin_mm: float = Field(
        default=30.0, ge=0, le=500,
        description="Standoff kept between the arm's body and every zone.")
    tool_radius_mm: float = Field(
        default=60.0, ge=0, le=1000,
        description="Radius of the capsule drawn from the flange to the "
                    "TCP. Set it to cover the widest part of the tool.")
    body_padding_mm: float | None = Field(
        default=None, ge=0, le=300,
        description="Extra radius on every link. Unset means 0 for a body "
                    "fitted to the real shell and 30 for an estimated one.")
    stale_after_s: float = Field(
        default=1.0, gt=0, le=10,
        description="Joint angles older than this cannot start a check.")
    monitor: bool = Field(
        default=True,
        description="Watch the live arm against the zones and publish "
                    "zone.entered / zone.left events.")
    monitor_period_s: float = Field(default=0.2, ge=0.05, le=5)
    stop_on_entry: bool = Field(
        default=False,
        description="When the monitor sees the moving arm cross into a zone, "
                    "issue the gateway's functional stop. Late by design "
                    "(the arm is already inside) and NOT a protective stop.")


class SafeOutput(_Section):
    """One output that must be driven to a safe value when everything stops.

    A robot arm coming to rest is only half of a stop. Whatever the tool was
    doing -- spraying, welding, dispensing, gripping -- is usually still doing
    it, and on a spray application an arm halted with the gun open over one
    spot is a worse outcome than the arm finishing its stroke. So the outputs
    named here are driven to `safe_value` FIRST, before any motion command.

    Note for anyone relying on this: on firmware v3.8.5.1 the controller has no
    output readback at all (GetDO and GetAO are absent), so FWS can command an
    output off and can never confirm it went off. An output that must be off
    for safety belongs on a hardware interlock as well as here.
    """

    # tool_digital is an output on the tool flange (index 0 or 1), switched
    # with SetToolDO: where a sander or gun valve is often wired.
    kind: Literal["digital", "analog", "tool_digital"] = "digital"
    index: int = Field(ge=0, le=15)
    safe_value: float = Field(
        default=0.0,
        description="digital: 0 or 1. analog: percent, 0-100. Usually 0, but a "
                    "normally-closed valve may need 1 to be safe.",
    )
    name: str = Field(default="", description="what this output drives, for the log")


class SafetySettings(_Section):
    """What a stop does beyond stopping motion."""

    safe_outputs: tuple[SafeOutput, ...] = Field(
        default=(),
        description="Outputs driven to their safe value by every stop (the "
                    "open /motion/stop, /safety/stop, the lease watchdog and a "
                    "lease break): first, before the program and motion are "
                    "touched, and again once the program is stopped. Empty by "
                    "default: FWS will not guess which output on your cell is "
                    "dangerous, and /system/health warns while it is empty. "
                    "On a spray cell, name the gun, the paint valve and the "
                    "atomising air here.",
    )
    require_lease_for_writes: bool = Field(
        default=True,
        description="Every state-changing route needs a lease on its domain "
                    "(428 without one), so the watchdog covers every writer. "
                    "False restores the old behaviour, where a write with no "
                    "lease passed whenever nobody held the domain; only for "
                    "a client that has not been updated to take a lease yet.",
    )
    telemetry_max_age_s: float = Field(
        default=0.5, gt=0, le=5.0,
        description="A status frame older than this is the past, not the "
                    "present: its values are reported as unknown and a jog "
                    "is refused rather than checked against them. Frames "
                    "arrive every 0.1 s by default.",
    )
    refuse_motion_on_mode_mismatch: bool = Field(
        default=True,
        description="Refuse to start motion when the controller reports a "
                    "mode the gateway did not set (someone switched it at "
                    "the pendant), drag mode, or an active E-stop. "
                    "Applies only once the field's position in the status "
                    "frame is trusted on this firmware; until then the "
                    "gateway does not know the mode and says so.",
    )
    stop_on_shutdown: bool = Field(
        default=True,
        description="When the gateway shuts down while a client holds a "
                    "motion or program lease, run the stop routine first. "
                    "A gateway that is going away cannot keep its promise "
                    "to stop the cell if that client disappears.",
    )
    cross_check_s: float = Field(
        default=10.0, ge=0, le=3600,
        description="How often to compare the joints and TCP in the status "
                    "frame with the controller's RPC answers, in seconds, "
                    "and a joint torque nothing has confirmed yet. Three "
                    "mismatches in a row and the position is treated as "
                    "unknown. 0 switches the comparisons off.",
    )


class ModbusDevice(_Section):
    """One Modbus TCP device the gateway may talk to: a machine being tended,
    a screwdriver controller, a vacuum unit.

    Devices are named here, in the file, and nowhere else. The API can map
    signals onto a device but cannot add a host, so a key holder cannot point
    the gateway at an address of their choosing.
    """

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$",
                      description="how signals refer to this device")
    host: str
    port: int = Field(default=502, ge=1, le=65535)
    unit_id: int = Field(default=1, ge=0, le=255)
    timeout_s: float = Field(default=1.0, gt=0, le=10)
    read_only: bool = Field(
        default=True,
        description="True (the default) refuses every write to this device. "
                    "Set false only for a device whose coils and registers "
                    "the gateway is meant to drive.",
    )

    @field_validator("name")
    @classmethod
    def _not_reserved(cls, v: str) -> str:
        if v == "controller":
            raise ValueError("'controller' is the robot controller's own I/O "
                             "and cannot name a Modbus device")
        return v

    @field_validator("host")
    @classmethod
    def _valid_host(cls, v: str) -> str:
        try:
            ipaddress.ip_address(v)
        except ValueError as e:
            raise ValueError(
                f"modbus host must be an IP address, got {v!r}") from e
        return v


class ModbusSettings(_Section):
    """Modbus TCP devices for machine and tool signals. None by default."""

    devices: tuple[ModbusDevice, ...] = ()

    @model_validator(mode="after")
    def _unique_names(self) -> ModbusSettings:
        names = [d.name for d in self.devices]
        if len(names) != len(set(names)):
            raise ValueError("modbus device names must be unique")
        return self


class AuditSettings(_Section):
    """Where the audit trail is kept.

    In memory it is a bounded deque, so a restart -- or 2000 events -- loses
    it, and an incident review the next morning has nothing to read. Naming a
    file makes the trail durable; write failures are counted and surfaced in
    health rather than swallowed.
    """

    file: pathlib.Path | None = Field(
        default=None,
        description="Append every audit event here as JSON lines. Unset "
                    "keeps the trail in memory only, where a restart loses "
                    "it. Relative paths resolve against server.data_dir.",
    )


class RecordsSettings(_Section):
    """The durable history in server.data_dir/records.sqlite3: every audited
    command and state change, and one row per latched fault."""

    max_events: int = Field(
        default=200_000, ge=1000, le=5_000_000,
        description="Events kept; the oldest are dropped past this. Alarm "
                    "rows are never dropped. 200 000 rows is a few tens of "
                    "megabytes.",
    )


class FaultLogSettings(_Section):
    """The controller's own log, fetched after every fault
    (fws/fault_evidence.py). A read; it changes nothing on the controller."""

    fetch_on_fault: bool = Field(
        default=True,
        description="Fetch rblog.tar.gz a few seconds after each fault's "
                    "rising edge and keep it in data_dir/fault_logs. It "
                    "takes the gateway's one file-transfer slot for a few "
                    "seconds, so an upload at that moment waits.")
    delay_s: float = Field(
        default=5.0, ge=1.0, le=60.0,
        description="Wait after the fault before fetching, so the "
                    "controller has written its records.")
    keep: int = Field(default=20, ge=1, le=500,
                      description="Fault logs kept; the oldest go first.")


class BackupSettings(_Section):
    """Kept backups in server.data_dir/backups. Taking one only reads the
    controller."""

    enabled: bool = Field(
        default=False,
        description="Take a backup on a schedule. Off by default: the "
                    "gateway does not start loading a controller it was not "
                    "asked to. A scheduled backup starts only when the "
                    "controller says that no program is running; otherwise "
                    "the pass is skipped and it asks again a minute later.",
    )
    every_hours: float = Field(
        default=24.0, ge=1.0, le=24.0 * 31,
        description="Hours between scheduled backups. Counted from the last "
                    "attempt, so a cell that is powered down overnight "
                    "catches up when it is switched on.",
    )
    keep: int = Field(
        default=30, ge=2, le=1000,
        description="Backups kept. Only a backup that differs from the one "
                    "before is stored, so this is 30 versions of the "
                    "controller, not 30 nights. Pinned backups do not count.",
    )
    ignore_changes_in: tuple[str, ...] = Field(
        default=("*.log", "*/log/*", "*/logs/*", "*.tmp"),
        description="Glob patterns for files inside the controller's "
                    "archives that it rewrites by itself. They are still "
                    "backed up; they just do not make a backup count as "
                    "changed.",
    )
    restore_enabled: bool = Field(
        default=True,
        description="Allow programs and point tables to be written back "
                    "from a backup. Every restore still needs a plan, the "
                    "one-time approval code written on this host, both "
                    "control locks and a confirmation.",
    )


class FeatureSettings(_Section):
    """Optional features, all off by default."""

    full_access: bool = Field(
        default=False,
        description="DEVELOPER FULL ACCESS. Turns off every software guard at "
                    "once: no control lease, no confirmations, no jog bounds "
                    "or soft-limit pre-flight, every command callable raw "
                    "including the refused ones, the flags below forced on, "
                    "and the startup safety refusals downgraded to warnings. A "
                    "wrong command can then power off or brick the controller "
                    "with no remote recovery, and a runaway move is stopped "
                    "only by the physical E-stop. Only on a cell you control "
                    "physically. See fws/access.py and SAFETY.md.",
    )
    enable_movel: bool = Field(
        default=False,
        description="MoveL's argument layout produced an unintended ~300 mm "
                    "motion and a controller fault on software v3.8.5.1. Do "
                    "not enable without verifying on a simulator first.",
    )
    enable_command_passthrough: bool = Field(
        default=False,
        description="Exposes the generated registry's directly-callable "
                    "commands. Refused commands stay refused regardless.",
    )
    enable_unverified_commands: bool = Field(
        default=False,
        description="Allows passthrough of commands never exercised on "
                    "hardware. Requires enable_command_passthrough.",
    )
    enable_shutdown: bool = Field(
        default=False,
        description="Allows POST /system/shutdown. ONE-WAY on Fairino "
                    "hardware: the vendor API has ShutDownRobotOS and no "
                    "reboot, so the controller cannot be brought back "
                    "without physical access or switched power. Leave this "
                    "off unless you can power the cell on remotely.",
    )
    enable_controller_updates: bool = Field(
        default=False,
        description="Allows POST /system/updates/install: installing a "
                    "robot software package (which carries QNX on QNX "
                    "boxes) on the controller, behind the config lease, a "
                    "typed confirmation and a backup. A failed install can "
                    "leave the controller needing Fairino's recovery. Joint "
                    "drive firmware stays refused either way.",
    )
    warn_insecure_robot_ports: bool = Field(
        default=True,
        description="Report FTP/telnet/qconn exposure on the robot LAN in "
                    "the health endpoint.",
    )


class PromptSettings(_Section):
    """Programs from a prompt (fws/prompt_api.py). Off by default.

    A local model turns a request in plain words into template parameters or
    a flat plan. It never writes Lua: the template build checks the plan and
    writes the program, and a person approves it before it can run.
    """

    enabled: bool = Field(
        default=False,
        description="Turns on POST /api/v1/prompt. Needs llm_url and "
                    "llm_model.",
    )
    llm_url: str | None = Field(
        default=None,
        description="Base URL of an OpenAI-compatible chat API, for example "
                    "http://127.0.0.1:11434/v1 for Ollama on this machine.",
    )
    llm_model: str = Field(default="", description="Model name sent to it.")
    llm_api_key_file: pathlib.Path | None = Field(
        default=None,
        description="File holding a bearer token, if the model server wants "
                    "one. Never put the token in this config.",
    )
    llm_timeout_s: float = Field(default=120.0, gt=0, le=900)
    allow_remote_llm: bool = Field(
        default=False,
        description="The prompt carries the cell's poses, zones and signal "
                    "names. By default it may only go to this machine or a "
                    "private address. Turn this on to send it elsewhere.",
    )
    max_repairs: int = Field(
        default=2, ge=0, le=5,
        description="How many times failed checks are sent back to the model "
                    "for a corrected plan before the draft is kept as failed.",
    )
    max_prompt_chars: int = Field(default=4000, ge=100, le=20000)
    keep_drafts: int = Field(
        default=200, ge=10, le=5000,
        description="Oldest drafts beyond this count are removed. Deployed "
                    "drafts are kept.",
    )

    @field_validator("llm_url")
    @classmethod
    def _http_url(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from urllib.parse import urlsplit
        u = urlsplit(v)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("llm_url must be an http:// or https:// address")
        if u.username or u.password:
            raise ValueError("no user name or password in llm_url; use "
                             "llm_api_key_file")
        return v.rstrip("/")

    def llm_host_is_local(self) -> bool:
        """Loopback or a private (RFC 1918) address, by literal address only.

        A name is not resolved here: 'localhost' is accepted, any other name
        counts as remote, because what it resolves to can change.
        """
        if not self.llm_url:
            return False
        from urllib.parse import urlsplit
        host = urlsplit(self.llm_url).hostname or ""
        if host == "localhost":
            return True
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
        return ip.is_loopback or ip.is_private


class ControllerServicesSettings(_Section):
    """QNX base services the controller exposes on the robot LAN (FTP, telnet,
    qconn, Lua validator). All off by default; FWS gates them behind its own
    auth and audit."""

    ftp_enabled: bool = Field(
        default=False,
        description="Enable FTP-backed file operations (port 21): a true, "
                    "instant controller directory listing and raw file "
                    "get/put. Reads are low-risk; writes bypass the "
                    "controller's compile-and-register step, so a Lua file "
                    "put this way lands on disk without the verdict that "
                    "tells you it compiled.",
    )
    ftp_port: int = Field(default=21, ge=1, le=65535)
    ftp_user: str = Field(default="", description="FTP username, if the "
                          "controller requires one. Blank tries anonymous.")
    ftp_password: str = Field(default="", description="FTP password. Held in "
                              "memory only; never written to the audit log.")

    shell_enabled: bool = Field(
        default=False,
        description="Enable telnet-backed shell command execution (port 23). "
                    "This is a ROOT SHELL on the controller reached over the "
                    "network: it powers remote restart, process control and "
                    "recovery. The blast radius is the whole machine, so it "
                    "requires authentication configured (FWS refuses to start "
                    "with shell on and no api_keys_file) and every call is "
                    "audited.",
    )
    shell_port: int = Field(default=23, ge=1, le=65535)
    shell_user: str = Field(default="root")
    shell_password: str = Field(default="")
    shell_prompt: str = Field(
        default="#",
        description="The shell prompt to read command output up to. QNX root "
                    "is '#'. Calibrate against the real controller if it "
                    "differs; a wrong prompt means output is read until "
                    "timeout rather than framed.",
    )
    shell_allowlist: tuple[str, ...] = Field(
        default=(),
        description="If non-empty, only commands whose first token is in this "
                    "set may run. Empty means any command -- appropriate only "
                    "for an operator who accepts a full root shell over HTTP.",
    )
    shell_restart_command: str = Field(
        default="",
        description="The command that restarts the controller's ROBOT "
                    "APPLICATION (not the OS). FWS does not guess it: the "
                    "process name to signal is firmware-specific and killing "
                    "the wrong thing on a live controller is how this project "
                    "is risky to get wrong. POST /controller/restart refuses "
                    "until you set this to the verified command for your "
                    "controller.",
    )
    shell_reboot_command: str = Field(
        default="",
        description="The command that reboots the whole controller OS. Empty "
                    "means POST /controller/reboot refuses. A reboot drops "
                    "the arm's power; only set this if the cell is safe to "
                    "de-energise remotely.",
    )

    qconn_enabled: bool = Field(
        default=False,
        description="Enable qconn process inspection (port 8000, QNX target "
                    "agent, unauthenticated root by design). Used to see and "
                    "signal controller processes without a shell. Gated like "
                    "the shell.",
    )
    qconn_port: int = Field(default=8000, ge=1, le=65535)

    lua_validate_enabled: bool = Field(
        default=False,
        description="Enable Lua validation via the controller's internal "
                    "validator (port 8060) -- compile-check a program WITHOUT "
                    "uploading it. Off by default: a dead client on 8060 can "
                    "wedge the upload service, so this path is the least "
                    "proven of the controller services.",
    )
    lua_validate_port: int = Field(default=8060, ge=1, le=65535)

    connect_timeout_s: float = Field(default=8.0, gt=0, le=60)
    command_timeout_s: float = Field(default=20.0, gt=0, le=300)
    liveness_timeout_s: float = Field(
        default=5.0, gt=0, le=60,
        description="Socket timeout for the status-page liveness probes only "
                    "(GET /controller/services). A probe is meant to fail "
                    "fast: it never changes a health verdict -- a refused or "
                    "accepted connection is decided instantly -- it only bounds "
                    "how long the 'unreachable' verdict waits. Kept separate "
                    "from connect_timeout_s, which may be tuned high for real "
                    "FTP transfers (e.g. a controller whose ftpd greets after a "
                    "reverse-DNS timeout) without making the status page hang.",
    )

    @property
    def any_privileged_enabled(self) -> bool:
        """Shell and qconn reach a root-equivalent path; must not run without
        auth even on loopback. FTP is excluded: like jog, it follows the
        ordinary loopback/auth rule, not the root-equivalent one."""
        return self.shell_enabled or self.qconn_enabled

    @property
    def any_enabled(self) -> bool:
        return (self.ftp_enabled or self.shell_enabled or self.qconn_enabled
                or self.lua_validate_enabled)


class AuthSettings(_Section):
    api_keys_file: pathlib.Path | None = Field(
        default=None,
        description="One API key per line. Required for any non-loopback "
                    "bind; FWS refuses to start otherwise.",
    )

    @property
    def enabled(self) -> bool:
        return self.api_keys_file is not None


class _FileSource(PydanticBaseSettingsSource):
    """Supplies config-file data as a settings source ranked BELOW env vars,
    so precedence is the documented CLI > env > file > defaults. The file
    dict is handed in per call via load()'s `_file_data` init argument, not a
    class global, so concurrent loads don't clobber each other."""

    def get_field_value(self, field, field_name):  # pragma: no cover - unused
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        return getattr(self.settings_cls, "_pending_file_data", {}) or {}


class HeartbeatSettings(_Section):
    """A heartbeat inside the programs FWS generates (fws/heartbeat.py).

    Off until the bench test in docs/heartbeat.md has passed on the arm."""

    enabled: bool = Field(
        default=False,
        description="Write the heartbeat and add the watcher to generated "
                    "programs (go-to, sequences, sanding). The Lua parts are "
                    "not yet proven on robot software 3.8: see "
                    "docs/heartbeat.md before switching this on.")
    counter_var: int = Field(
        default=19, ge=1, le=20,
        description="System variable the gateway changes every period_s.")
    lost_var: int = Field(
        default=20, ge=1, le=20,
        description="System variable the program's watcher sets to 1 when "
                    "the counter stops changing.")
    period_s: float = Field(default=0.5, ge=0.1, le=2.0)
    timeout_ms: int = Field(
        default=3000, ge=500, le=30000,
        description="How long the counter may stand still before the program "
                    "stops. Above the FR20's 1.22 s stall with "
                    "margin.")


class MqttSettings(_Section):
    """Publish state, faults and events to an MQTT broker (fws/mqtt.py).

    Off by default. Publish only: the gateway subscribes to nothing, so no
    command can reach it this way. It dials out to the broker and opens no
    port."""

    enabled: bool = Field(
        default=False,
        description="Publish to the broker below. Needs robot_id.")
    host: str = Field(
        default="127.0.0.1",
        description="The broker. Anything but this machine needs tls and "
                    "either a user name with password_file or a client "
                    "certificate.")
    port: int | None = Field(
        default=None, ge=1, le=65535,
        description="Default 1883, or 8883 with tls.")
    tls: bool = Field(default=False)
    ca_file: pathlib.Path | None = Field(
        default=None,
        description="The CA that signed the broker's certificate. Unset "
                    "uses the system's. The certificate and the host name "
                    "are always checked; there is no switch for that.")
    cert_file: pathlib.Path | None = Field(
        default=None, description="Client certificate, if the broker "
                                  "identifies clients by one.")
    key_file: pathlib.Path | None = Field(
        default=None, description="Its key, when not in cert_file.")
    username: str = Field(default="", max_length=256)
    password_file: pathlib.Path | None = Field(
        default=None,
        description="A file holding the password and nothing else. The "
                    "password itself has no setting, so it is in no config "
                    "file and no environment listing.")
    allow_public_broker: bool = Field(
        default=False,
        description="Let the broker be a public address. Off, a connection "
                    "that reached anything but a loopback, private or "
                    "link-local address is closed before a byte is sent.")
    topic_prefix: str = Field(
        default="fws",
        description="What every topic starts with, the same on every robot "
                    "of a fleet: e.g. plant/hall2.")
    robot_id: str = Field(
        default="",
        description="This robot's own topic level, unique at the broker: "
                    "topics are <topic_prefix>/<robot_id>/...")
    state_period_s: float = Field(
        default=1.0, ge=0.2, le=60,
        description="How often the state message is published.")
    keepalive_s: int = Field(
        default=30, ge=5, le=600,
        description="After 1.5 times this without a word from the gateway "
                    "the broker publishes its last will: online false.")
    events: tuple[str, ...] = Field(
        default=(),
        description="Only these event families or kinds, named as for "
                    "/ws/events (fault, program, motion, watchdog). Empty "
                    "publishes every event.")

    @field_validator("topic_prefix")
    @classmethod
    def _prefix_is_topic_levels(cls, v: str) -> str:
        from .mqtt import PREFIX
        if not PREFIX.match(v):
            raise ValueError(
                "one to eight levels of letters, digits, _ and -, joined "
                "by /: no wildcard, no space, no leading or trailing /")
        return v

    @field_validator("robot_id")
    @classmethod
    def _robot_id_is_one_level(cls, v: str) -> str:
        from .mqtt import ROBOT_ID
        if v and not ROBOT_ID.match(v):
            raise ValueError(
                "one topic level: letters, digits, _ and -, at most 64")
        return v

    @property
    def broker_is_this_machine(self) -> bool:
        from .mqtt import host_is_loopback
        return host_is_loopback(self.host)

    @property
    def identifies_itself(self) -> bool:
        return bool((self.username and self.password_file) or self.cert_file)


class Settings(BaseSettings):
    """Complete FWS configuration."""

    model_config = SettingsConfigDict(
        env_prefix="FWS_",
        env_nested_delimiter="__",
        extra="forbid",
        # pydantic's text for a refused value repeats the value. A setting
        # can be a password, and the text goes to the journal.
        hide_input_in_errors=True,
    )

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings,
        dotenv_settings, file_secret_settings,
    ):
        # Highest first: CLI overrides (init) > env > config file > defaults.
        # The stock order puts init above env, which silently discarded an
        # env var whenever the file also set that key.
        return (init_settings, env_settings, _FileSource(settings_cls),
                file_secret_settings)

    robot: RobotSettings = Field(default_factory=RobotSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    limits: LimitSettings = Field(default_factory=LimitSettings)
    safety: SafetySettings = Field(default_factory=SafetySettings)
    zones: ZoneSettings = Field(default_factory=ZoneSettings)
    features: FeatureSettings = Field(default_factory=FeatureSettings)
    services: ControllerServicesSettings = Field(
        default_factory=ControllerServicesSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    audit: AuditSettings = Field(default_factory=AuditSettings)
    modbus: ModbusSettings = Field(default_factory=ModbusSettings)
    records: RecordsSettings = Field(default_factory=RecordsSettings)
    backup: BackupSettings = Field(default_factory=BackupSettings)
    prompt: PromptSettings = Field(default_factory=PromptSettings)
    heartbeat: HeartbeatSettings = Field(default_factory=HeartbeatSettings)
    fault_logs: FaultLogSettings = Field(default_factory=FaultLogSettings)
    mqtt: MqttSettings = Field(default_factory=MqttSettings)

    def audit_file(self) -> pathlib.Path | None:
        """The resolved audit path: relative names sit in server.data_dir."""
        f = self.audit.file
        if f is None:
            return None
        return f if f.is_absolute() else self.server.data_dir / f

    @model_validator(mode="after")
    def _full_access_forces_flags_on(self) -> Settings:
        """Full access is one switch, so make it flip everything.

        The dependent flags are turned on here, once, so existing read-sites
        need no change. The command-level guards (lease, confirm, refused, jog
        bounds) lift separately via fws/access.py, because those live in
        request handlers rather than config.
        """
        if self.features.full_access:
            self.features.enable_movel = True
            self.features.enable_command_passthrough = True
            self.features.enable_unverified_commands = True
            self.features.enable_shutdown = True
            self.services.ftp_enabled = True
            self.services.shell_enabled = True
            self.services.qconn_enabled = True
            self.services.lua_validate_enabled = True
        return self

    def check_safe_to_start(self) -> list[str]:
        """Refusal reasons; empty list means safe to start."""
        problems: list[str] = []
        if not self.server.is_loopback and not self.auth.enabled:
            problems.append(
                f"refusing to bind {self.server.bind_host} with no "
                f"authentication configured. Either bind 127.0.0.1 and use an "
                f"SSH tunnel, or set auth.api_keys_file."
            )
        if self.auth.api_keys_file and not self.auth.api_keys_file.exists():
            problems.append(
                f"auth.api_keys_file does not exist: {self.auth.api_keys_file}"
            )
        elif self.auth.api_keys_file:
            # Existence is not enough: a file that parses to zero usable keys
            # (emptied, truncated, all lines commented) must be refused, not
            # treated as "no auth configured", which on a non-loopback bind
            # would be an authentication bypass.
            from .auth import parse_key_file
            try:
                n = len(parse_key_file(self.auth.api_keys_file))
            except OSError as e:
                problems.append(
                    f"auth.api_keys_file cannot be read: {e}")
                n = -1
            if n == 0:
                problems.append(
                    f"auth.api_keys_file has no usable keys: "
                    f"{self.auth.api_keys_file}. Every line is blank or "
                    f"commented. FWS will refuse every request rather than "
                    f"serve them unauthenticated, so this is a refusal, not "
                    f"a warning.")
        if (self.features.enable_unverified_commands
                and not self.features.enable_command_passthrough):
            problems.append(
                "features.enable_unverified_commands requires "
                "features.enable_command_passthrough"
            )
        # Root shell or process control over the network without auth is
        # refused, same as a non-loopback bind with no auth. FTP and the Lua
        # validator are excluded: they cannot execute code or kill a process,
        # so they follow the ordinary loopback/auth rule via the bind check
        # above.
        if self.services.any_privileged_enabled and not self.auth.enabled:
            enabled = [n for n, on in (("shell", self.services.shell_enabled),
                                       ("qconn", self.services.qconn_enabled))
                       if on]
            problems.append(
                f"controller service(s) {', '.join(enabled)} are enabled with "
                f"no authentication configured. These reach a root-equivalent "
                f"path on the controller; FWS will not expose them without an "
                f"api_keys_file, on loopback or otherwise. Set auth.api_keys_"
                f"file, or turn them off.")
        for dev in self.modbus.devices:
            # SAFETY.md refusal 4: no raw writes to robot ports. The
            # controller's own Modbus server is the controller, not a device.
            # A simulator shares 127.0.0.1 with a simulated device, so on
            # loopback only the robot's own ports are refused.
            robot_ports = (self.robot.rpc_port, self.robot.telemetry_port,
                           self.robot.upload_port, self.robot.download_port)
            if dev.host == self.robot.ip and (
                    dev.host not in LOOPBACK_HOSTS
                    or dev.port in robot_ports):
                problems.append(
                    f"modbus device {dev.name!r} points at the robot "
                    f"controller ({dev.host}). The gateway reaches the "
                    f"controller's I/O through its command interface only.")
        if self.prompt.enabled:
            if not self.prompt.llm_url or not self.prompt.llm_model:
                problems.append(
                    "prompt.enabled needs prompt.llm_url and prompt.llm_model")
            elif (not self.prompt.llm_host_is_local()
                    and not self.prompt.allow_remote_llm):
                problems.append(
                    f"prompt.llm_url ({self.prompt.llm_url}) is not this "
                    f"machine or a private address. The prompt carries the "
                    f"cell's poses, zones and signal names; set "
                    f"prompt.allow_remote_llm = true if that is intended.")
        problems += self._mqtt_problems()
        if problems and self.features.full_access:
            # The startup gate is one of the guards full access takes off. The
            # reasons are still returned by startup_warnings() and printed.
            return []
        return problems

    def _mqtt_problems(self) -> list[str]:
        m = self.mqtt
        if not m.enabled:
            return []
        problems: list[str] = []
        if not m.robot_id:
            problems.append(
                "mqtt.enabled needs mqtt.robot_id: the topic level that "
                "tells this robot from the others at the broker.")
        if not m.broker_is_this_machine and not m.tls:
            problems.append(
                f"mqtt.host ({m.host}) is not this machine and mqtt.tls is "
                f"false. The robot's state would cross the network in the "
                f"clear, and so would the password. Set mqtt.tls = true.")
        if not m.broker_is_this_machine and not m.identifies_itself:
            problems.append(
                f"mqtt.host ({m.host}) is not this machine and the gateway "
                f"has nothing to identify itself with. Set mqtt.username "
                f"and mqtt.password_file, or mqtt.cert_file.")
        for name in ("password_file", "ca_file", "cert_file", "key_file"):
            f = getattr(m, name)
            if f is not None and not f.is_file():
                problems.append(f"mqtt.{name} does not exist: {f}")
        if m.username and m.password_file is None and not m.cert_file:
            problems.append(
                "mqtt.username is set and mqtt.password_file is not.")
        return problems

    def startup_warnings(self) -> list[str]:
        """What check_safe_to_start() WOULD have refused, under full access."""
        if not self.features.full_access:
            return []
        keep = self.features.full_access
        try:
            self.features.full_access = False
            return self.check_safe_to_start()
        finally:
            self.features.full_access = keep

    def limits_text(self) -> str:
        """The motion limits in one line, as `fws --check` and the lines at
        a start show them.

        Full access lifts every one of them (fws/access.py), so the line
        says that first instead of listing limits that hold nothing.
        """
        lim = self.limits
        floor = ("no floor (limits.z_floor_mm is not set)"
                 if lim.z_floor_mm is None
                 else f"floor z {_number(lim.z_floor_mm)} mm")
        text = (f"jog step {_number(lim.jog_max_deg)} deg (joint), "
                f"{_number(lim.jog_max_mm)} mm (linear), "
                f"{_number(lim.rotation_max_deg)} deg (rotation); "
                f"speed up to {_number(lim.jog_max_vel_pct)} %; "
                f"{_number(lim.limit_margin_deg)} deg inside the joint "
                f"limits; {floor}")
        if self.features.full_access:
            return "NOT IN FORCE under full access: " + text
        return text

    def summary_lines(self) -> list[tuple[str, str]]:
        """summary() as a person reads it: a name and one line of text."""
        return [(key, self.limits_text() if key == "limits" else str(value))
                for key, value in self.summary().items()]

    def summary(self) -> dict[str, Any]:
        """Startup banner content. Never includes secrets."""
        return {
            "robot": f"{self.robot.ip}:{self.robot.rpc_port}",
            "telemetry": f"{self.robot.ip}:{self.robot.telemetry_port}",
            "bind": f"{self.server.bind_host}:{self.server.port}",
            "loopback_only": self.server.is_loopback,
            "read_only": self.server.read_only,
            "auth": "enabled" if self.auth.enabled else "DISABLED (loopback)",
            "full_access": ("ON -- every software guard is off"
                            if self.features.full_access else False),
            "movel": self.features.enable_movel,
            "passthrough": self.features.enable_command_passthrough,
            "controller_services": [
                n for n, on in (
                    ("ftp", self.services.ftp_enabled),
                    ("shell", self.services.shell_enabled),
                    ("qconn", self.services.qconn_enabled),
                    ("lua_validate", self.services.lua_validate_enabled),
                ) if on] or "none",
            "mqtt": (f"publishing to {self.mqtt.host} as "
                     f"{self.mqtt.topic_prefix}/{self.mqtt.robot_id}/ "
                     f"(publish only)" if self.mqtt.enabled else False),
            # Which requests get a line in the log. With no line for a read
            # that went well, a log can look as if nobody asked the gateway;
            # the lines at a start stand in that same log.
            "access_log": request_log.SAYS[self.server.access_log],
            # Off, the two payload reads are held back during a program
            # (driver.NOT_WHILE_A_PROGRAM_RUNS). On is for a measurement, and
            # every place that shows the configuration says so.
            "ask_payload_during_program": (
                "ON -- the arm's payload is asked for while a program runs "
                "too: for a measurement only"
                if self.robot.ask_payload_during_program else False),
            # The limits a request is held to, as the routes read them. No
            # line of --check and no field of health named one, so a floor
            # of 12 where 120 was meant could be seen only in the file.
            "limits": {"in_force": not self.features.full_access,
                       **self.limits.model_dump()},
        }


def _number(value: float) -> str:
    """A number as a person writes it: 120 for 120.0, and every digit of
    1234.5678."""
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _read_toml(path: pathlib.Path) -> dict[str, Any]:
    with path.open("rb") as fh:
        return tomllib.load(fh)


class UnknownSetting(ValueError):
    """The settings name something the gateway does not know.

    `names` holds what was not known: dotted names (`limits.z_flor_mm`) and,
    for a variable that names no section, the variable. `str()` is what a
    person reads. It never repeats a value: pydantic's own message does, and
    the value of a mistyped `ftp_pasword` is a password.
    """

    def __init__(self, text: str, names: list[str]) -> None:
        super().__init__(text)
        self.names = names


#: Why the gateway does not start, said once above the names.
_WHY_NOT = ("The gateway does not start with a setting it does not know: a "
            "limit that was mistyped would be a limit that is not in force.")


def _models_in(annotation: Any) -> list[type[BaseModel]]:
    """The models an annotation names, however it wraps them."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    found: list[type[BaseModel]] = []
    for arg in typing.get_args(annotation):
        found += _models_in(arg)
    return found


def _model_holding(loc: tuple[Any, ...]) -> type[BaseModel] | None:
    """The settings model the last name of `loc` was looked for in."""
    model: type[BaseModel] = Settings
    for part in loc[:-1]:
        if isinstance(part, int):
            continue  # an entry of a list: the same model as its neighbours
        field = model.model_fields.get(part)
        inner = _models_in(field.annotation) if field is not None else []
        if not inner:
            return None
        model = inner[0]
    return model


def _dotted(loc: tuple[Any, ...]) -> str:
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out


def _unknown_locs(error: ValidationError) -> list[tuple[Any, ...]]:
    return [tuple(e["loc"]) for e in error.errors()
            if e["type"] == "extra_forbidden"]


def unknown_settings(data: Mapping[str, Any]) -> list[str]:
    """The settings in `data` the gateway does not know, as dotted names.

    `data` is what a settings file holds. Only the names are judged: a
    value that would be refused for another reason is not this question,
    and neither the environment nor a file is read.
    """
    try:
        Settings.model_validate(dict(data))
    except ValidationError as e:
        return [_dotted(loc) for loc in _unknown_locs(e)]
    return []


def _nearest(name: str, known: list[str]) -> str | None:
    near = difflib.get_close_matches(name, known, n=1)
    return near[0] if near else None


def _holds(data: Any, loc: tuple[Any, ...]) -> bool:
    """Whether the nested `data` has something at `loc`."""
    for part in loc:
        if isinstance(part, int):
            if not isinstance(data, (list, tuple)) or part >= len(data):
                return False
        elif not isinstance(data, Mapping) or part not in data:
            return False
        data = data[part]
    return True


def _held_in(value: str) -> Any:
    """What a variable's value holds when it is read as JSON, or None.

    A table is how a whole section stands in one variable:
    `FWS_LIMITS='{"z_floor_mm": 120}'`.
    """
    try:
        return json.loads(value)
    except ValueError:
        return None


def _variable_for(loc: tuple[Any, ...]) -> str | None:
    """The environment variable that set `loc`, spelt as it is set: the one
    of that very name, or one whose table holds the rest of the name."""
    spelt = {name.lower(): name for name in os.environ}
    parts = [str(part) for part in loc]
    for cut in range(len(parts), 0, -1):
        name = spelt.get("fws_" + "__".join(parts[:cut]))
        if name is None:
            continue
        if cut == len(parts) or _holds(_held_in(os.environ[name]), loc[cut:]):
            return name
    return None


def _variables_for_no_section() -> list[str]:
    """Variables that give a setting in a section that is none of ours.

    pydantic-settings looks a variable up by the section it belongs to, so
    one whose section is mistyped is never looked at. `FWS_LIMTS__Z_FLOOR_MM`
    would be a floor that is not in force, the same as a mistyped key, and
    so would `FWS_LIMTS='{"z_floor_mm": 120}'`.

    A setting's variable has a double underscore, or holds a table. Any
    other name under the prefix is not a setting (`FWS_CONFIG`, `FWS_URL`,
    `FWS_API_KEY`) and is left alone.
    """
    stray = []
    for name, value in os.environ.items():
        lower = name.lower()
        if not lower.startswith("fws_"):
            continue
        section, joined, _ = lower[4:].partition("__")
        if not joined and not isinstance(_held_in(value), dict):
            continue
        if section not in Settings.model_fields:
            stray.append(name)
    return sorted(stray)


def _refusal(error: ValidationError | None, config_path: pathlib.Path | None,
             file_data: Mapping[str, Any], cli_data: Mapping[str, Any]
             ) -> UnknownSetting | None:
    """What to say when the settings name something unknown, or None."""
    locs = _unknown_locs(error) if error is not None else []
    stray = _variables_for_no_section()
    if not locs and not stray:
        return None

    sections = list(Settings.model_fields)
    lines = [_WHY_NOT]
    for loc in locs:
        places = []
        if _holds(file_data, loc):
            places.append(f"in {config_path}")
        variable = _variable_for(loc)
        if variable:
            places.append(f"in the environment variable {variable}")
        if _holds(cli_data, loc):
            places.append("given on the command line or to load()")
        came = f" ({', and '.join(places)})" if places else ""

        name = str(loc[-1])
        if len(loc) == 1:
            near = _nearest(name, sections)
            hint = (f"Did you mean [{near}]?" if near else
                    f"The sections are: {', '.join(sorted(sections))}.")
            lines.append(f"  [{name}] is not a section{came}. {hint}")
            continue
        model = _model_holding(loc)
        known = list(model.model_fields) if model is not None else []
        where = f"[{loc[0]}]"
        for part in loc[1:-1]:
            where += (f", entry {part + 1}," if isinstance(part, int)
                      else f" {part}")
        near = _nearest(name, known)
        hint = (f"Did you mean {near}?" if near else
                f"Its settings are: {', '.join(known)}." if known else "")
        lines.append(f"  {where} has no setting {name}{came}. {hint}".rstrip())
    for variable in stray:
        section, joined, rest = variable[4:].partition("__")
        near = _nearest(section.lower(), sections)
        hint = (f"Did you mean FWS_{near.upper()}{joined}{rest}?" if near else
                f"The sections are: {', '.join(sorted(sections))}.")
        lines.append(f"  The environment variable {variable} names no "
                     f"section. {hint}")

    others = [e for e in error.errors() if e["type"] != "extra_forbidden"
              ] if error is not None else []
    if others:
        lines.append("Also refused, for another reason:")
        lines += [f"  {_dotted(tuple(e['loc']))}: {e['msg']}" for e in others]
    return UnknownSetting("\n".join(lines),
                          [_dotted(loc) for loc in locs] + stray)


def load(config_path: pathlib.Path | None = None,
         **overrides: Any) -> Settings:
    """Build Settings from file, environment and explicit overrides (dotted
    keys, e.g. "robot.ip").

    Raises UnknownSetting when any of the three names a section or a setting
    the gateway does not have."""
    file_data: dict[str, Any] = {}
    if config_path is not None:
        if not config_path.exists():
            raise FileNotFoundError(f"config file not found: {config_path}")
        file_data = _read_toml(config_path)

    # CLI overrides (dotted keys) become init kwargs -- the highest source.
    # The config file goes through _FileSource, ranked below env, so the
    # precedence is CLI > env > file > defaults (see settings_customise_sources).
    cli_data: dict[str, Any] = {}
    for dotted, value in overrides.items():
        if value is None:
            continue
        section, _, key = dotted.partition(".")
        if key:
            cli_data.setdefault(section, {})[key] = value
        else:
            cli_data[section] = value

    Settings._pending_file_data = file_data
    settings: Settings | None = None
    problem: ValidationError | None = None
    try:
        settings = Settings(**cli_data)
    except ValidationError as e:
        problem = e
    finally:
        Settings._pending_file_data = {}

    # A setting the gateway does not know is told in words of its own, and
    # first: the stock text says neither where the name stands nor which
    # name was meant.
    refusal = _refusal(problem, config_path, file_data, cli_data)
    if refusal is not None:
        raise refusal from None
    if problem is not None:
        raise problem
    assert settings is not None
    return settings
