"""Sanding as data: the hardware on the flange, the recipe, and what follows.

WHAT THIS IS. The part of a sanding cell that can be decided, checked and
stored before any hardware answers: which compliance device is fitted, what a
recipe asks for, what that recipe means physically, how a panel is covered,
how long a disc lasts, and whether a recorded force trace held its set-point.

WHAT THIS IS NOT. Nothing here moves the arm, switches the sander, or
generates a force-control call. Constant-force motion belongs in the Lua
program next to its moves (see fws/force_api.py), and FT_Control stays on the
refuse-to-generate list until someone proves it by hand on their firmware.
The coverage plan is geometry for a preview and a time estimate, not a
program.

THE MODEL. Removal follows the Preston relation: depth is proportional to
contact pressure x abrasive speed x time under the pad. Force alone does not
set it, which is why a recipe carries force, sander speed, feed, overlap and
passes together. The proportionality constant depends on abrasive, grit,
coating and wear, and is not published anywhere usable; it is None until a
measured test pass calibrates it. Until then the index compares recipes and
predicts nothing in micrometres.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import pathlib
import re
import statistics
import tempfile
import threading
import time
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from .finite_model import FiniteModel

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")
STORE_FILENAME = "sanding.json"
G = 9.80665

# Arm force control loses its set-point as the tool speeds up: a cobot's own
# force mode left a +/-10 N band at 0.10 m/s in the one peer-reviewed
# comparison available (Mechanical Sciences 13, 361, 2022). These are the
# thresholds for a warning, not limits.
ARM_FT_ERROR_BAND_N = 10.0
ARM_FT_FEED_WARN_MM_S = 100.0

MAX_STROKES = 2000

Compliance = Literal["undecided", "passive", "active_flange", "robot_ft"]


class SandingError(ValueError):
    """A refusal with a reason the caller can show a human."""


def validate_name(name: str) -> str:
    if not NAME_RE.match(name or ""):
        raise SandingError(
            f"invalid recipe name {name!r}: start with a letter, then "
            f"letters, digits, dot, dash or underscore, up to 64 characters")
    return name


# ------------------------------------------------------------------ models
class OutputRef(FiniteModel):
    """One controller output, named the way [safety] safe_outputs names it."""

    kind: Literal["digital", "analog"] = "digital"
    index: int = Field(ge=0, le=15)


class SanderLink(FiniteModel):
    """A sander switched over the network instead of by a controller output.

    onrobot_http: an OnRobot Compute Box, through the interface its own web
    client uses (fws/onrobot.py). The box takes a target speed in rpm and
    reports the sander's state back.
    """

    kind: Literal["onrobot_http"] = "onrobot_http"
    host: str = Field(max_length=15,
                      description="the box's private IPv4 address")
    port: int = Field(default=80, ge=1, le=65535)
    device_id: int = Field(default=0, ge=0, le=7,
                           description="the sander's device number on the box")

    @field_validator("host")
    @classmethod
    def _private_ipv4(cls, v: str) -> str:
        from .onrobot import check_host
        return check_host(v)


class ProvenForceProgram(FiniteModel):
    """A record that the constant-force call was proven by hand.

    The gateway cannot verify this; it stores who said so, on which firmware,
    so readiness can show it and a firmware change can invalidate it.
    """

    by: str = Field(min_length=1, max_length=80)
    firmware: str = Field(min_length=1, max_length=40)
    program: str = Field(min_length=1, max_length=120,
                         description="the Lua program that was run")
    max_force_n: float = Field(gt=0, le=200,
                               description="highest set-point proven")
    note: str = Field(default="", max_length=400)
    at: float = Field(default_factory=time.time)


class SandingHardware(FiniteModel):
    """What hangs on the flange and how it is wired.

    Everything a recipe is checked against. `undecided` is the honest default:
    every recipe check then blocks instead of assuming a device.
    """

    compliance: Compliance = Field(
        default="undecided",
        description="passive: spring or air cylinder with a manual "
                    "regulator. active_flange: a closed-loop contact flange "
                    "that holds the force itself while the arm runs a "
                    "position path. robot_ft: a flange force/torque sensor "
                    "in the arm's own force control.")
    device: str = Field(default="", max_length=120,
                        description="make and model, for the record")
    force_min_n: float = Field(default=0.0, ge=0, le=500)
    force_max_n: float = Field(default=0.0, ge=0, le=500,
                               description="upper end of the device's "
                                           "controllable force")
    stroke_mm: float = Field(default=0.0, ge=0, le=200,
                             description="compliant travel; 0 for robot_ft")
    force_axis: Literal["x", "y", "z"] = Field(
        default="z", description="sensor axis normal to the pad")
    tool_mass_kg: float = Field(default=0.0, ge=0, le=50,
                                description="everything bolted to the flange")
    robot_payload_kg: float | None = Field(
        default=None, gt=0, le=100,
        description="the arm's rated payload; unset skips the budget check")

    sander_kind: Literal["random_orbital", "rotary"] = "random_orbital"
    pad_diameter_mm: float = Field(default=150.0, ge=20, le=400)
    tail_ring_outer_mm: float = Field(
        default=0.0, ge=0, le=600,
        description="outer radius of whatever hangs beside the pad (motor, "
                    "hose, the FR20 sander's tail), measured from the pad "
                    "axis and modelled as a full ring around it. 0 = none")
    tail_ring_above_pad_mm: float = Field(
        default=0.0, ge=0, le=300,
        description="how far that ring's underside sits above the pad face")
    orbit_mm: float = Field(default=5.0, ge=0.5, le=20,
                            description="orbit diameter (random orbital)")
    speed_min_rpm: float = Field(default=0.0, ge=0, le=30000)
    speed_max_rpm: float = Field(default=0.0, ge=0, le=30000)

    sander_output: OutputRef | None = Field(
        default=None, description="the output that runs the sander")
    sander_link: SanderLink | None = Field(
        default=None,
        description="a sander switched over the network. When set, start, "
                    "stop and speed go through it and speed_control is not "
                    "used")
    speed_control: Literal["fixed", "presets", "analog"] = Field(
        default="fixed",
        description="fixed: the speed is set on the sander or its control "
                    "box and the gateway only switches it. presets: digital "
                    "outputs select one of a few speeds programmed in the "
                    "sander's control box. analog: one analog output scales "
                    "linearly from speed_min_rpm to speed_max_rpm.")
    speed_select_outputs: list[int] = Field(
        default_factory=list, max_length=4,
        description="presets: digital outputs carrying the preset number in "
                    "binary, least significant first")
    speed_presets_rpm: list[float] = Field(
        default_factory=list, max_length=16,
        description="presets: the speed behind each preset number, as "
                    "programmed in the control box")
    speed_output: int | None = Field(
        default=None, ge=0, le=15, description="analog: the output index")
    extraction_input: int | None = Field(
        default=None, ge=0, le=15,
        description="digital input proving dust extraction is running")
    force_program: ProvenForceProgram | None = None
    notes: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _ranges(self) -> SandingHardware:
        if self.force_max_n < self.force_min_n:
            raise ValueError("force_max_n is below force_min_n")
        if self.speed_max_rpm < self.speed_min_rpm:
            raise ValueError("speed_max_rpm is below speed_min_rpm")
        if self.speed_control == "presets":
            if not self.speed_presets_rpm:
                raise ValueError("speed_control=presets needs "
                                 "speed_presets_rpm")
            if len(self.speed_presets_rpm) > 2 ** len(
                    self.speed_select_outputs):
                raise ValueError(
                    f"{len(self.speed_presets_rpm)} presets do not fit on "
                    f"{len(self.speed_select_outputs)} select output(s)")
            if any(not 0 <= i <= 15 for i in self.speed_select_outputs):
                raise ValueError("speed_select_outputs must be 0 to 15")
        if self.speed_control == "analog":
            if self.speed_output is None:
                raise ValueError("speed_control=analog needs speed_output")
            if self.speed_max_rpm <= self.speed_min_rpm:
                raise ValueError("speed_control=analog needs a speed range")
        used = list(self.speed_select_outputs)
        if self.sander_output and self.sander_output.kind == "digital":
            used.append(self.sander_output.index)
        if len(used) != len(set(used)):
            raise ValueError("the same digital output is named twice")
        return self

    def speed_command(self, rpm: float) -> dict[str, Any]:
        """The output values that select `rpm`. Raises when it cannot be
        commanded exactly: a sander at the wrong speed is a wrong recipe."""
        if self.speed_control == "fixed":
            return {"digital": {}, "analog": {}}
        if self.speed_control == "presets":
            for n, preset in enumerate(self.speed_presets_rpm):
                if abs(preset - rpm) < 0.5:
                    return {"digital": {
                        out: (n >> bit) & 1
                        for bit, out in enumerate(self.speed_select_outputs)},
                        "analog": {}}
            raise SandingError(
                f"{rpm:g} rpm is not one of the presets "
                f"{[float(f'{p:g}') for p in self.speed_presets_rpm]}")
        if not self.speed_min_rpm <= rpm <= self.speed_max_rpm:
            raise SandingError(
                f"{rpm:g} rpm is outside {self.speed_min_rpm:g} to "
                f"{self.speed_max_rpm:g} rpm")
        pct = 100.0 * (rpm - self.speed_min_rpm) / (
            self.speed_max_rpm - self.speed_min_rpm)
        assert self.speed_output is not None
        return {"digital": {}, "analog": {self.speed_output: round(pct, 2)}}


class SandingRecipe(FiniteModel):
    """One way of sanding one kind of surface."""

    description: str = Field(default="", max_length=400)
    material: str = Field(default="", max_length=120,
                          description="substrate and coating being sanded")
    abrasive: str = Field(default="", max_length=120,
                          description="product name of the disc")
    grit: int = Field(ge=16, le=5000, description="FEPA P grade")

    force_n: float = Field(gt=0, le=200, description="normal force set-point")
    force_tolerance_n: float = Field(default=2.0, gt=0, le=50,
                                     description="acceptable band, +/-")
    force_abort_n: float = Field(
        gt=0, le=300,
        description="the program must abort above this; it is written into "
                    "the force guard, never left to the set-point")
    edge_force_factor: float = Field(
        default=0.6, gt=0, le=1,
        description="set-point multiplier on the first and last stroke, "
                    "where part of the pad is off the panel")

    sander_speed_rpm: float = Field(gt=0, le=30000)
    feed_mm_s: float = Field(gt=0, le=1000)
    overlap_pct: float = Field(default=50.0, ge=0, le=90)
    tilt_deg: float = Field(default=0.0, ge=0, le=10)
    passes: int = Field(default=1, ge=1, le=50)
    pattern: Literal["raster", "cross"] = Field(
        default="raster",
        description="cross turns every second pass by 90 degrees")
    overhang_mm: float = Field(
        default=0.0, ge=0, le=100,
        description="how far the pad centre may come to the panel edge "
                    "beyond one pad radius inside it")

    approach_speed_mm_s: float = Field(default=3.0, gt=0, le=20)
    search_distance_mm: float = Field(default=20.0, gt=0, le=100)
    contact_force_n: float = Field(default=5.0, gt=0, le=50)

    disc_life_m: float | None = Field(
        default=None, gt=0, le=100000,
        description="metres of path one disc lasts on this material")
    extraction_required: bool = True
    preston_k: float | None = Field(
        default=None, gt=0,
        description="micrometres per unit removal index, from a measured "
                    "test pass. Unset means removal is not predicted.")

    @model_validator(mode="after")
    def _abort_above_band(self) -> SandingRecipe:
        if self.force_abort_n <= self.force_n + self.force_tolerance_n:
            raise ValueError(
                "force_abort_n must be above force_n + force_tolerance_n, or "
                "normal operation trips the abort")
        return self


class Panel(FiniteModel):
    """A flat rectangle in a work frame: x along the strokes, surface at z=0."""

    length_mm: float = Field(gt=0, le=20000)
    width_mm: float = Field(gt=0, le=20000)
    frame: str = Field(default="", max_length=64,
                       description="name of the work frame the panel sits in")


def recipe_hash(recipe: SandingRecipe) -> str:
    """Identity of the parameters, for the job record."""
    blob = json.dumps(recipe.model_dump(), sort_keys=True,
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


# ----------------------------------------------------------------- physics
def abrasive_speed_m_s(hw: SandingHardware, rpm: float) -> float:
    """Mean speed of the abrasive over the surface.

    Random orbital: every grain runs the orbit circle, so the speed is the
    same across the pad. Rotary: speed grows with radius; the area-weighted
    mean sits at two thirds of the rim speed.
    """
    if hw.sander_kind == "random_orbital":
        return math.pi * hw.orbit_mm * rpm / 60.0 / 1000.0
    return (2.0 / 3.0) * math.pi * hw.pad_diameter_mm * rpm / 60.0 / 1000.0


def derive(recipe: SandingRecipe, hw: SandingHardware) -> dict[str, Any]:
    """What the recipe means physically on this hardware."""
    d = hw.pad_diameter_mm
    area_mm2 = math.pi * (d / 2.0) ** 2
    pressure_kpa = recipe.force_n / area_mm2 * 1000.0
    speed = abrasive_speed_m_s(hw, recipe.sander_speed_rpm)
    dwell_s = d / recipe.feed_mm_s
    stepover = d * (1.0 - recipe.overlap_pct / 100.0)
    coverage = d / stepover
    index = pressure_kpa * speed * dwell_s * coverage * recipe.passes
    out: dict[str, Any] = {
        "pad_area_cm2": round(area_mm2 / 100.0, 2),
        "pressure_kpa": round(pressure_kpa, 3),
        "abrasive_speed_m_s": round(speed, 3),
        "dwell_s": round(dwell_s, 3),
        "stepover_mm": round(stepover, 2),
        "coverage_per_pass": round(coverage, 2),
        "removal_index": round(index, 3),
        "removal_index_unit": "kPa*m, per point, all passes",
        "estimated_removal_um": None,
        "edge_force_n": round(recipe.force_n * recipe.edge_force_factor, 2),
    }
    if recipe.preston_k is not None:
        out["estimated_removal_um"] = round(recipe.preston_k * index, 2)
    return out


def calibrate(recipe: SandingRecipe, hw: SandingHardware,
              measured_um: float) -> float:
    """Preston constant from one measured result of this exact recipe."""
    index = derive(recipe, hw)["removal_index"]
    if index <= 0:
        raise SandingError("removal index is zero; nothing to calibrate on")
    return measured_um / index


# ------------------------------------------------------------------ checks
def _finding(fid: str, level: str, message: str) -> dict[str, str]:
    return {"id": fid, "level": level, "message": message}


def tail_tilt_limit_deg(hw: SandingHardware) -> float | None:
    """The largest pad tilt at which the ring beside the pad stays clear of
    a flat surface the pad presses on, or None when no ring is configured.

    Tilted by t and pressing on its low edge (radius R), a point of the ring
    at radius r on the low side sits h*cos(t) - (r - R)*sin(t) above the
    surface, h being the ring's underside above the pad face. A full ring
    (KB 13 sec. 4.10: chosen over a direction, because the tail's azimuth is
    only roughly known) always has such a point at its outer radius.
    """
    r_out, h = hw.tail_ring_outer_mm, hw.tail_ring_above_pad_mm
    pad_r = hw.pad_diameter_mm / 2.0
    if r_out <= 0 or r_out <= pad_r:
        return None
    return math.degrees(math.atan2(h, r_out - pad_r))


def check(recipe: SandingRecipe, hw: SandingHardware) -> list[dict[str, str]]:
    """Findings for a recipe on this hardware. `block` means do not run."""
    out: list[dict[str, str]] = []
    if hw.compliance == "undecided":
        out.append(_finding(
            "hardware.undecided", "block",
            "no compliance device is configured, so nothing about this "
            "recipe can be checked against a real force range"))
        return out

    if hw.force_max_n <= 0:
        out.append(_finding(
            "hardware.force_range", "block",
            "the device's force range is not set"))
    else:
        if recipe.force_n > hw.force_max_n or recipe.force_n < hw.force_min_n:
            out.append(_finding(
                "force.out_of_range", "block",
                f"set-point {recipe.force_n:g} N is outside the device's "
                f"{hw.force_min_n:g} to {hw.force_max_n:g} N"))
        if recipe.force_abort_n > hw.force_max_n * 1.5:
            out.append(_finding(
                "force.abort_far", "warn",
                f"abort at {recipe.force_abort_n:g} N is far above anything "
                f"the device can apply ({hw.force_max_n:g} N), so it only "
                f"catches a crash, not a process fault"))

    limit = tail_tilt_limit_deg(hw)
    if limit is not None and recipe.tilt_deg > 0:
        if recipe.tilt_deg >= limit:
            out.append(_finding(
                "tilt.tail_hits_surface", "block",
                f"at {recipe.tilt_deg:g} deg the ring beside the pad (out to "
                f"{hw.tail_ring_outer_mm:g} mm, {hw.tail_ring_above_pad_mm:g} "
                f"mm above the pad face) reaches the surface: it stays clear "
                f"only below {limit:.1f} deg on a flat panel. Over an edge "
                f"with the low side past the part it can be different; that "
                f"is not checked here"))
        elif recipe.tilt_deg > limit - 1.0:
            out.append(_finding(
                "tilt.tail_close", "warn",
                f"at {recipe.tilt_deg:g} deg the ring beside the pad clears "
                f"a flat surface by less than one degree of tilt "
                f"(limit {limit:.1f} deg); a TCP or tilt error closes it"))

    if hw.speed_max_rpm <= 0:
        out.append(_finding("hardware.speed_range", "warn",
                            "the sander's speed range is not set"))
    elif not hw.speed_min_rpm <= recipe.sander_speed_rpm <= hw.speed_max_rpm:
        out.append(_finding(
            "speed.out_of_range", "block",
            f"{recipe.sander_speed_rpm:g} rpm is outside the sander's "
            f"{hw.speed_min_rpm:g} to {hw.speed_max_rpm:g} rpm"))

    if hw.speed_control != "fixed":
        try:
            hw.speed_command(recipe.sander_speed_rpm)
        except SandingError as e:
            out.append(_finding("speed.not_selectable", "block", str(e)))
    else:
        out.append(_finding(
            "speed.set_by_hand", "info",
            "the gateway does not set the sander speed on this hardware; "
            "it must match the recipe at the sander or its control box"))

    if hw.compliance == "robot_ft":
        if recipe.force_n < ARM_FT_ERROR_BAND_N:
            out.append(_finding(
                "force.inside_arm_error_band", "warn",
                f"{recipe.force_n:g} N is inside the error band measured for "
                f"a cobot's own force control (+/-{ARM_FT_ERROR_BAND_N:g} N "
                f"at 0.10 m/s); expect uneven removal"))
        if recipe.feed_mm_s >= ARM_FT_FEED_WARN_MM_S:
            out.append(_finding(
                "feed.fast_for_arm_force_control", "warn",
                f"force tracking by the arm degrades with TCP speed; "
                f"{recipe.feed_mm_s:g} mm/s is at or above the "
                f"{ARM_FT_FEED_WARN_MM_S:g} mm/s where it left its band"))
        if hw.force_program is None:
            out.append(_finding(
                "force.program_unproven", "block",
                "the constant-force call has not been proven by hand on "
                "this firmware"))
        elif recipe.force_n > hw.force_program.max_force_n:
            out.append(_finding(
                "force.above_proven", "block",
                f"the force program was proven up to "
                f"{hw.force_program.max_force_n:g} N only"))
    if hw.compliance == "passive":
        swing = 2.0 * hw.tool_mass_kg * G
        out.append(_finding(
            "force.gravity_not_compensated", "warn",
            f"a passive device does not compensate gravity: turning the "
            f"tool from facing down to facing up changes the contact force "
            f"by up to {swing:.0f} N with this tool mass. Keep one "
            f"orientation per regulator setting"))
    if hw.compliance in ("passive", "active_flange") and hw.stroke_mm <= 0:
        out.append(_finding("hardware.stroke", "warn",
                            "the device's compliant travel is not set"))

    if hw.robot_payload_kg is not None:
        load = hw.tool_mass_kg + recipe.force_abort_n / G
        if load > hw.robot_payload_kg:
            out.append(_finding(
                "payload.exceeded", "block",
                f"tool mass plus the abort force is {load:.1f} kg "
                f"equivalent, above the arm's {hw.robot_payload_kg:g} kg"))
        elif load > 0.8 * hw.robot_payload_kg:
            out.append(_finding(
                "payload.near_limit", "warn",
                f"tool mass plus the abort force is {load:.1f} kg "
                f"equivalent, above 80 % of the arm's payload"))
    if hw.tool_mass_kg <= 0:
        out.append(_finding(
            "hardware.tool_mass", "warn",
            "tool mass is not set; payload and gravity checks are skipped"))

    if recipe.contact_force_n > recipe.force_n:
        out.append(_finding(
            "approach.contact_above_setpoint", "warn",
            "the surface search presses harder than the process itself"))
    if hw.sander_output is None and hw.sander_link is None:
        out.append(_finding(
            "sander.output_unnamed", "block",
            "neither an output nor a network link runs the sander, so a "
            "stop cannot be told to switch it off"))
    if recipe.extraction_required and hw.extraction_input is None:
        out.append(_finding(
            "extraction.unproven", "warn",
            "this recipe requires dust extraction but no input proves it is "
            "running. That interlock belongs in hardware; the gateway can "
            "only display it"))
    if recipe.disc_life_m is None:
        out.append(_finding(
            "disc.life_unset", "warn",
            "no disc life is set, so wear will drift the result unnoticed"))
    if recipe.preston_k is None:
        out.append(_finding(
            "removal.uncalibrated", "info",
            "removal depth is not predicted until a measured test pass "
            "calibrates this recipe"))
    return out


def blocked(findings: list[dict[str, str]]) -> bool:
    return any(f["level"] == "block" for f in findings)


# ---------------------------------------------------------------- coverage
def _lanes(span_lo: float, span_hi: float, stepover: float) -> list[float]:
    """Evenly spaced lane centres covering [lo, hi] at no more than stepover."""
    span = span_hi - span_lo
    if span <= 1e-9:
        return [round((span_lo + span_hi) / 2.0, 3)]
    n = math.ceil(span / stepover) + 1
    step = span / (n - 1)
    return [round(span_lo + i * step, 3) for i in range(n)]


def plan(recipe: SandingRecipe, hw: SandingHardware,
         panel: Panel) -> dict[str, Any]:
    """Serpentine coverage of a flat panel, as geometry and totals.

    Coordinates are pad-centre positions in the panel's frame. This is for a
    preview and for time and disc estimates; it is not a robot program.
    """
    r = hw.pad_diameter_mm / 2.0
    inset = r - recipe.overhang_mm
    stepover = hw.pad_diameter_mm * (1.0 - recipe.overlap_pct / 100.0)
    if inset < 0:
        raise SandingError("overhang_mm is larger than the pad radius")
    if panel.length_mm < 2 * inset or panel.width_mm < 2 * inset:
        raise SandingError(
            f"the panel is smaller than the pad allows: with a "
            f"{hw.pad_diameter_mm:g} mm pad and {recipe.overhang_mm:g} mm "
            f"overhang it needs at least {2 * inset:g} mm each way")

    strokes: list[dict[str, Any]] = []
    path_mm = 0.0
    link_mm = 0.0
    for p in range(recipe.passes):
        turned = recipe.pattern == "cross" and p % 2 == 1
        along, across = ((panel.width_mm, panel.length_mm) if turned
                         else (panel.length_mm, panel.width_mm))
        lanes = _lanes(inset, across - inset, stepover)
        if len(strokes) + len(lanes) > MAX_STROKES:
            raise SandingError(
                f"more than {MAX_STROKES} strokes; split the panel")
        a0, a1 = inset, along - inset
        for i, c in enumerate(lanes):
            lo, hi = (a0, a1) if i % 2 == 0 else (a1, a0)
            start, end = ((c, lo), (c, hi)) if turned else ((lo, c), (hi, c))
            edge = i in (0, len(lanes) - 1) and len(lanes) > 1
            strokes.append({
                "pass": p + 1, "stroke": i + 1,
                "from_mm": [round(start[0], 3), round(start[1], 3)],
                "to_mm": [round(end[0], 3), round(end[1], 3)],
                "force_n": round(recipe.force_n * (
                    recipe.edge_force_factor if edge else 1.0), 2),
                "edge": edge,
            })
            path_mm += abs(a1 - a0)
            if i:
                link_mm += abs(c - lanes[i - 1])

    sanding_s = path_mm / recipe.feed_mm_s
    link_s = link_mm / recipe.feed_mm_s
    path_m = path_mm / 1000.0
    out: dict[str, Any] = {
        "panel": panel.model_dump(),
        "strokes": strokes,
        "stroke_count": len(strokes),
        "sanding_path_m": round(path_m, 3),
        "link_path_m": round(link_mm / 1000.0, 3),
        "sanding_time_s": round(sanding_s, 1),
        "total_time_s": round(sanding_s + link_s, 1),
        "area_m2": round(panel.length_mm * panel.width_mm / 1e6, 4),
        "discs_needed": None,
        "is_a_program": False,
        "note": "pad-centre geometry in the panel frame, for preview and "
                "estimates. Approach, retract and the force mode are the "
                "program's job and are not in this plan.",
    }
    if recipe.disc_life_m:
        out["discs_needed"] = math.ceil(path_m / recipe.disc_life_m)
    return out


# ------------------------------------------------------------- force trace
def evaluate_trace(forces: list[float], dt_s: float, setpoint_n: float,
                   tolerance_n: float,
                   abort_n: float | None = None) -> dict[str, Any]:
    """How well a recorded normal-force trace held its set-point.

    Settling is the first moment the force enters the band and stays there
    for the rest of the trace; None means it never did.
    """
    if len(forces) < 2:
        raise SandingError("a trace needs at least two samples")
    if dt_s <= 0:
        raise SandingError("dt_s must be positive")
    lo, hi = setpoint_n - tolerance_n, setpoint_n + tolerance_n
    inside = [lo <= f <= hi for f in forces]
    settle_i: int | None = None
    for i in range(len(inside) - 1, -1, -1):
        if not inside[i]:
            break
        settle_i = i
    steady = forces[settle_i:] if settle_i is not None else []
    peak = max(forces)
    return {
        "samples": len(forces),
        "duration_s": round((len(forces) - 1) * dt_s, 3),
        "mean_n": round(statistics.fmean(forces), 3),
        "std_n": round(statistics.pstdev(forces), 3),
        "min_n": round(min(forces), 3),
        "max_n": round(peak, 3),
        "in_band_pct": round(100.0 * sum(inside) / len(inside), 1),
        "overshoot_n": round(max(0.0, peak - setpoint_n), 3),
        "settle_time_s": (None if settle_i is None
                          else round(settle_i * dt_s, 3)),
        "steady_mean_n": (round(statistics.fmean(steady), 3)
                          if steady else None),
        "steady_error_n": (round(statistics.fmean(steady) - setpoint_n, 3)
                           if steady else None),
        "abort_exceeded": None if abort_n is None else peak > abort_n,
        "held": settle_i is not None and (abort_n is None or peak <= abort_n),
    }


def signal_state(rows: list[list[float]], span_s: float) -> dict[str, Any]:
    """Whether a run of force samples looks like a live sensor.

    A real strain-gauge sensor has noise in its last digits. Six values that
    are bit-identical for seconds mean nothing is measuring: no sensor, a
    dead link, or a stream field that is not force at all.
    """
    if len(rows) < 10 or span_s < 2.0:
        return {"state": "unknown",
                "detail": "not enough samples yet to judge the signal"}
    if all(r == rows[0] for r in rows) and not any(rows[0]):
        # Exactly zero on all six for seconds: the sensor is switched off,
        # not unloaded (an unloaded sensor still carries its tool's weight
        # and noise). Seen on the FR20 after its upgrade to 3.9.8, which
        # reinstalled the F/T settings with defaults: inactive, zero 0.
        return {"state": "off",
                "detail": (f"all six values read exactly 0 for "
                           f"{span_s:.0f} s: the force sensor is switched "
                           f"off or not configured, which is NOT the same "
                           f"as no contact. After a robot software upgrade, "
                           f"check that the sensor is activated and zeroed")}
    if all(r == rows[0] for r in rows):
        return {"state": "flat",
                "detail": f"all six values were identical for {span_s:.0f} s "
                          f"({rows[0][:3]} N); a working sensor has noise"}
    return {"state": "alive",
            "detail": f"values vary across the last {span_s:.0f} s"}


# ------------------------------------------------------------------- store
class SandingStore:
    """Hardware profile, recipes and the disc counter, as one JSON file."""

    def __init__(self, path: pathlib.Path):
        self.path = pathlib.Path(path)
        self._lock = threading.Lock()
        self.load_error: str | None = None
        self._hardware = SandingHardware()
        self._recipes: dict[str, dict[str, Any]] = {}
        self._disc: dict[str, Any] = self._new_disc(None, "")
        self._load()

    @staticmethod
    def _new_disc(grit: int | None, note: str) -> dict[str, Any]:
        return {"fitted_at": None if grit is None else time.time(),
                "grit": grit, "note": note,
                "used_m": 0.0, "used_s": 0.0, "runs": 0}

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text())
        except FileNotFoundError:
            return
        except (OSError, json.JSONDecodeError) as e:
            # Same policy as the pose store: keep the bad file, start empty,
            # and say so, rather than refuse to boot or lose it silently.
            self.load_error = str(e)[:200]
            return
        try:
            self._hardware = SandingHardware(**raw.get("hardware", {}))
        except ValueError as e:
            self.load_error = f"hardware: {e}"[:200]
        for name, entry in raw.get("recipes", {}).items():
            try:
                SandingRecipe(**entry["recipe"])
            except (KeyError, TypeError, ValueError):
                continue           # one bad recipe must not lose the rest
            self._recipes[name] = entry
        disc = raw.get("disc")
        if isinstance(disc, dict):
            self._disc = {**self._disc, **disc}

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1,
                   "hardware": self._hardware.model_dump(),
                   "recipes": self._recipes,
                   "disc": self._disc}
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent),
                                   prefix=".sanding-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(payload, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    # -- hardware ----------------------------------------------------------
    def hardware(self) -> SandingHardware:
        with self._lock:
            return self._hardware.model_copy(deep=True)

    def set_hardware(self, hw: SandingHardware) -> SandingHardware:
        with self._lock:
            self._hardware = hw
            self._save_locked()
        return hw

    # -- recipes -----------------------------------------------------------
    def recipes(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(self._recipes[n]) for n in sorted(self._recipes)]

    def recipe(self, name: str) -> dict[str, Any]:
        with self._lock:
            try:
                return dict(self._recipes[name])
            except KeyError:
                raise SandingError(f"no recipe named {name!r}") from None

    def save_recipe(self, name: str, recipe: SandingRecipe, *, reason: str,
                    actor: str, overwrite: bool = False) -> dict[str, Any]:
        validate_name(name)
        with self._lock:
            old = self._recipes.get(name)
            if old is not None and not overwrite:
                raise SandingError(
                    f"{name!r} already exists. A recipe is production data; "
                    f"resend with overwrite=true to replace it.")
            entry = {
                "name": name,
                "revision": (old["revision"] + 1) if old else 1,
                "hash": recipe_hash(recipe),
                "updated_at": time.time(),
                "updated_by": actor,
                "reason": reason,
                "recipe": recipe.model_dump(),
            }
            self._recipes[name] = entry
            self._save_locked()
            return dict(entry)

    def delete_recipe(self, name: str) -> None:
        with self._lock:
            if name not in self._recipes:
                raise SandingError(f"no recipe named {name!r}")
            del self._recipes[name]
            self._save_locked()

    # -- disc --------------------------------------------------------------
    def disc(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._disc)

    def change_disc(self, grit: int, note: str = "") -> dict[str, Any]:
        with self._lock:
            self._disc = self._new_disc(grit, note)
            self._save_locked()
            return dict(self._disc)

    def add_disc_usage(self, metres: float, seconds: float) -> dict[str, Any]:
        with self._lock:
            if self._disc["grit"] is None:
                raise SandingError(
                    "no disc is recorded as fitted; record a disc change "
                    "first so the usage has something to count against")
            self._disc["used_m"] = round(self._disc["used_m"] + metres, 3)
            self._disc["used_s"] = round(self._disc["used_s"] + seconds, 1)
            self._disc["runs"] += 1
            self._save_locked()
            return dict(self._disc)

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {"recipes": len(self._recipes), "file": str(self.path),
                    "load_error": self.load_error}


# Starting points for known tools. `verified` names where each number came
# from; anything not listed there is from memory and must be checked against
# the datasheet before it is relied on.
DEVICE_TEMPLATES: dict[str, dict[str, Any]] = {
    "onrobot-sander": {
        "label": "OnRobot Sander (electric random orbital)",
        "values": {
            "device": "OnRobot Sander",
            "sander_kind": "random_orbital",
            "pad_diameter_mm": 127.0,
            "orbit_mm": 5.0,
            "tool_mass_kg": 1.2,
            "speed_min_rpm": 1000.0,
            "speed_max_rpm": 10000.0,
        },
        "verified": "pad 127 mm, orbit 5 mm, 1.2 kg and the ISO 9409-1-50-4-M6 "
                    "flange are from a distributor listing. 1000 to 10000 "
                    "rpm is what the Compute Box's own web client (6.6.1) "
                    "accepts as a target speed.",
        "wiring": "The sander is driven by OnRobot's Compute Box, not by the "
                  "robot. Preferred link: the box's Ethernet port on a "
                  "private network that only the gateway host reaches "
                  "(sander_link, kind onrobot_http). That gives a target "
                  "speed in rpm and the sander's state back. The older "
                  "route is the box's digital inputs with a WebLogic "
                  "program (sander_output, speed_control=presets). The "
                  "sander itself has no force sensing; set compliance to "
                  "what is fitted between it and the flange.",
    },
}
