"""Prometheus metrics, from the counters FWS already keeps.

A cell gateway on a Pi is exactly the thing a plant scrapes, and every
number here already existed -- in `/system/health`, in the control lock's
watchdog, in the telemetry reader. What was missing was a format anything
could read without writing a bespoke exporter first.

Deliberately hand-rendered rather than pulling in `prometheus_client`. The
gateway has four runtime dependencies and the protocol layer imports nothing
outside the standard library; a metrics endpoint is not worth spending that
on, and the text format is a dozen lines.

NAMING follows the Prometheus convention -- `fws_` prefix, base units,
`_total` on counters -- because a dashboard someone else wrote should work
against this without translation.
"""
from __future__ import annotations

import time
from typing import Any

_STARTED = time.time()


def _line(name: str, value: Any, labels: str = "") -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        value = int(value)
    return f"{name}{labels} {value}\n"


def _label(value: Any) -> str:
    """A label value: the text format escapes the backslash, the quote and
    the line feed."""
    return (str(value).replace("\\", "\\\\").replace('"', '\\"')
            .replace("\n", "\\n"))


def render(*, telemetry_snapshot: dict[str, Any], errors: dict[str, Any],
           watchdog: dict[str, Any], audit_health: dict[str, Any],
           bus_health: dict[str, Any], recorder_health: dict[str, Any],
           capabilities: dict[str, Any] | None,
           lock_holders: dict[str, Any],
           status_link: tuple[str, int] | None = None,
           loop_stalls: dict[str, Any] | None = None,
           slow_calls: dict[str, Any] | None = None,
           connect_stalls: dict[str, Any] | None = None,
           watchdog_stops: dict[str, Any] | None = None) -> str:
    """The whole exposition, as text.

    Every argument is a plain value the caller already has, so this module
    imports nothing from the rest of the gateway and can be tested alone.
    `status_link` is the reader's `link()`: the source and the number of the
    status connection the gateway has now, or None without one. The three
    stall counts are the dicts /system/health shows, and so is
    `watchdog_stops`. A caller that leaves one out gets no series for it:
    a count nobody kept is not a zero.
    """
    out: list[str] = []
    add = out.append

    add("# HELP fws_up 1 when the gateway is serving.\n")
    add("# TYPE fws_up gauge\n")
    add(_line("fws_up", 1))

    add("# HELP fws_uptime_seconds Seconds since this process started.\n")
    add("# TYPE fws_uptime_seconds gauge\n")
    add(_line("fws_uptime_seconds", round(time.time() - _STARTED, 1)))

    # -- the robot link ----------------------------------------------------
    add("# HELP fws_telemetry_connected 1 when the status stream is up.\n")
    add("# TYPE fws_telemetry_connected gauge\n")
    add(_line("fws_telemetry_connected",
              bool(telemetry_snapshot.get("connected"))))

    # Which stream that is. A reader that names no source reads the 8083
    # frame, as /system/health says it.
    add("# HELP fws_telemetry_source Where live status is read from: the "
        "8083 frame or cnde.\n")
    add("# TYPE fws_telemetry_source gauge\n")
    add(_line("fws_telemetry_source", 1,
              f'{{source="{_label(telemetry_snapshot.get("source", "8083"))}"}}'))

    # A controller that restarts cannot keep its status connection, so a
    # number that has changed is a stream that was made again. Source and
    # number come from one read of the reader (link()), so the pair is one
    # connection even at the instant the source changes.
    if status_link is not None:
        add("# HELP fws_telemetry_connection_number The status connection "
            "the gateway has now, counted from 1 since it started. Absent "
            "without one.\n")
        add("# TYPE fws_telemetry_connection_number gauge\n")
        add(_line("fws_telemetry_connection_number", status_link[1],
                  f'{{source="{_label(status_link[0])}"}}'))

    add("# HELP fws_telemetry_frames_total Frames parsed from the stream.\n")
    add("# TYPE fws_telemetry_frames_total counter\n")
    add(_line("fws_telemetry_frames_total", telemetry_snapshot.get("frames")))

    # A rising bad_checksum with a flat frames count is a wire problem; the
    # two together are what make either number meaningful.
    add("# HELP fws_telemetry_bad_checksum_total Frames dropped as corrupt.\n")
    add("# TYPE fws_telemetry_bad_checksum_total counter\n")
    add(_line("fws_telemetry_bad_checksum_total",
              telemetry_snapshot.get("bad_checksum")))

    # A frame that parsed but carried NaN or an infinity where a reading
    # belongs (the FR20's force block during a fault). The reading is
    # withheld, and counted here.
    add("# HELP fws_telemetry_not_finite_frames_total Frames with a reading "
        "withheld because it was not a finite number.\n")
    add("# TYPE fws_telemetry_not_finite_frames_total counter\n")
    add(_line("fws_telemetry_not_finite_frames_total",
              telemetry_snapshot.get("not_finite_frames") or 0))

    ts = telemetry_snapshot.get("ts")
    if ts:
        add("# HELP fws_telemetry_age_seconds Age of the newest frame.\n")
        add("# TYPE fws_telemetry_age_seconds gauge\n")
        add(_line("fws_telemetry_age_seconds", round(time.time() - ts, 3)))

    # -- the robot itself --------------------------------------------------
    add("# HELP fws_robot_faulted 1 when a fault is latched.\n")
    add("# TYPE fws_robot_faulted gauge\n")
    add(_line("fws_robot_faulted",
              bool(errors.get("main")) or bool(errors.get("sub"))))

    add("# HELP fws_robot_error_code The latched main fault code, 0 if none.\n")
    add("# TYPE fws_robot_error_code gauge\n")
    add(_line("fws_robot_error_code", errors.get("main") or 0))

    joints = telemetry_snapshot.get("joints") or []
    if joints:
        add("# HELP fws_joint_position_degrees Live joint positions.\n")
        add("# TYPE fws_joint_position_degrees gauge\n")
        for i, v in enumerate(joints, start=1):
            add(_line("fws_joint_position_degrees", v, f'{{joint="j{i}"}}'))

    # Two names for joint torque. _nm is filled only by a reading a person
    # confirmed to be N·m at the joint. _reported is the controller's
    # number either way, for a dashboard that plots what the arm says:
    # an alert that needs N·m must not read it (docs/joint-torque.md).
    torques = telemetry_snapshot.get("joint_torque") or []
    if torques:
        add("# HELP fws_joint_torque_nm Live joint torques, once a person "
            "has confirmed the reading.\n")
        add("# TYPE fws_joint_torque_nm gauge\n")
        for i, v in enumerate(torques, start=1):
            add(_line("fws_joint_torque_nm", v, f'{{joint="j{i}"}}'))
    reported = (torques
                or telemetry_snapshot.get("joint_torque_unconfirmed") or [])
    if reported:
        add("# HELP fws_joint_torque_reported Joint torque as the "
            "controller reports it: no unit until a person has confirmed "
            "one.\n")
        add("# TYPE fws_joint_torque_reported gauge\n")
        for i, v in enumerate(reported, start=1):
            add(_line("fws_joint_torque_reported", v, f'{{joint="j{i}"}}'))

    # -- the safety layer --------------------------------------------------
    # The watchdog being unhealthy means a client that disconnects mid-move
    # may NOT trigger a stop, and that is worth paging someone about.
    add("# HELP fws_control_watchdog_healthy 1 when the lease reaper runs.\n")
    add("# TYPE fws_control_watchdog_healthy gauge\n")
    add(_line("fws_control_watchdog_healthy", bool(watchdog.get("healthy"))))

    add("# HELP fws_control_watchdog_errors_total Reap/callback failures.\n")
    add("# TYPE fws_control_watchdog_errors_total counter\n")
    add(_line("fws_control_watchdog_errors_total",
              (watchdog.get("reap_errors") or 0)
              + (watchdog.get("lapse_callback_errors") or 0)))

    # The watchdog's stop, run again when it did not go through
    # (fws/stop_again.py). A stop that is owed now is worth a look, and
    # one the gateway gave up on is worth paging someone about: what the
    # client that went away left running may still run.
    if watchdog_stops is not None:
        add("# HELP fws_watchdog_stops_owed Stops of the lease watchdog "
            "that did not go through and are being run again now.\n")
        add("# TYPE fws_watchdog_stops_owed gauge\n")
        add(_line("fws_watchdog_stops_owed",
                  len(watchdog_stops.get("owed") or [])))
        add("# HELP fws_watchdog_stop_tries_total Further runs of a stop "
            "of the lease watchdog that had not gone through.\n")
        add("# TYPE fws_watchdog_stop_tries_total counter\n")
        add(_line("fws_watchdog_stop_tries_total",
                  watchdog_stops.get("tries") or 0))
        add("# HELP fws_watchdog_stops_not_through_total Stops of the "
            "lease watchdog that the gateway gave up on.\n")
        add("# TYPE fws_watchdog_stops_not_through_total counter\n")
        add(_line("fws_watchdog_stops_not_through_total",
                  watchdog_stops.get("not_through") or 0))

    add("# HELP fws_control_lock_held 1 when a domain is leased.\n")
    add("# TYPE fws_control_lock_held gauge\n")
    for domain in ("motion", "config", "program"):
        add(_line("fws_control_lock_held",
                  bool(lock_holders.get(domain)), f'{{domain="{domain}"}}'))

    # -- what makes a stop wait ---------------------------------------------
    # While the event loop is blocked no request is handled. While one call
    # holds the controller connection, or a connect is not accepted, every
    # other call waits behind it. A stop waits with them.
    if loop_stalls is not None:
        add("# HELP fws_event_loop_stalls_total Times the event loop did "
            "not run for the stall threshold or longer.\n")
        add("# TYPE fws_event_loop_stalls_total counter\n")
        add(_line("fws_event_loop_stalls_total", loop_stalls.get("count") or 0))
        add("# HELP fws_event_loop_stall_worst_seconds The longest such "
            "stall since the gateway started.\n")
        add("# TYPE fws_event_loop_stall_worst_seconds gauge\n")
        add(_line("fws_event_loop_stall_worst_seconds",
                  loop_stalls.get("worst_s") or 0.0))

    if slow_calls is not None:
        add("# HELP fws_controller_slow_calls_total Controller calls that "
            "held the one connection longer than the slow-call threshold.\n")
        add("# TYPE fws_controller_slow_calls_total counter\n")
        add(_line("fws_controller_slow_calls_total",
                  slow_calls.get("count") or 0))
        add("# HELP fws_controller_slow_call_worst_seconds The longest such "
            "call since the gateway started.\n")
        add("# TYPE fws_controller_slow_call_worst_seconds gauge\n")
        add(_line("fws_controller_slow_call_worst_seconds",
                  slow_calls.get("worst_s") or 0.0))

    if connect_stalls is not None:
        add("# HELP fws_controller_connect_stalls_total Connects to the "
            "command port the controller did not accept in time.\n")
        add("# TYPE fws_controller_connect_stalls_total counter\n")
        add(_line("fws_controller_connect_stalls_total",
                  connect_stalls.get("count") or 0))
        add("# HELP fws_controller_connect_failed_total Calls given up "
            "after every connect attempt.\n")
        add("# TYPE fws_controller_connect_failed_total counter\n")
        add(_line("fws_controller_connect_failed_total",
                  connect_stalls.get("failed") or 0))

    # -- the record --------------------------------------------------------
    add("# HELP fws_audit_events_total Audit events recorded in memory.\n")
    add("# TYPE fws_audit_events_total gauge\n")
    add(_line("fws_audit_events_total", audit_health.get("in_memory")))

    add("# HELP fws_audit_durable 1 when the trail survives a restart.\n")
    add("# TYPE fws_audit_durable gauge\n")
    add(_line("fws_audit_durable", bool(audit_health.get("durable"))))

    add("# HELP fws_audit_sink_errors_total Failed writes to the audit file.\n")
    add("# TYPE fws_audit_sink_errors_total counter\n")
    add(_line("fws_audit_sink_errors_total",
              audit_health.get("sink_errors") or 0))

    add("# HELP fws_events_published_total Events pushed to subscribers.\n")
    add("# TYPE fws_events_published_total counter\n")
    add(_line("fws_events_published_total", bus_health.get("published") or 0))

    add("# HELP fws_event_subscribers Current event-stream subscribers.\n")
    add("# TYPE fws_event_subscribers gauge\n")
    add(_line("fws_event_subscribers", bus_health.get("subscribers") or 0))

    add("# HELP fws_recorder_dumps_total Flight-recorder dumps on fault.\n")
    add("# TYPE fws_recorder_dumps_total counter\n")
    add(_line("fws_recorder_dumps_total",
              recorder_health.get("fault_dumps") or 0))

    add("# HELP fws_recorder_recording 1 while an explicit recording runs.\n")
    add("# TYPE fws_recorder_recording gauge\n")
    add(_line("fws_recorder_recording",
              bool(recorder_health.get("recording"))))

    # -- what this controller can do ---------------------------------------
    if capabilities:
        add("# HELP fws_capabilities Probed features by state.\n")
        add("# TYPE fws_capabilities gauge\n")
        for state in ("available", "absent", "unknown"):
            add(_line("fws_capabilities", capabilities.get(state) or 0,
                      f'{{state="{state}"}}'))

    return "".join(out)
