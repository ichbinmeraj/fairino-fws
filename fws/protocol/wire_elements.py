"""What Fairino's SDK sends inside the list arguments of a wire call --
GENERATED FILE, DO NOT EDIT BY HAND.

Regenerate with tools/gen_wire_elements.py (instructions inside).

The command registry types an argument "any" or "list" where the SDK hands a
whole list to the wire call. The SDK coerces such a list first, and the
controller's command channel is typed: an FR20 on robot software 3.9.8
answered an integer in a list of doubles with fault -501. ELEMENTS keeps,
per command and parallel to its wire arguments, what that coercion says:

    "[float]"  a list of doubles         "[int]"  a list of integers
    "float"    one element of a list of doubles, sent on its own
    "int"      one element of a list of integers, sent on its own
    ""         nothing recorded: the registry's own type stands

Only commands with one wire call are listed, and only arguments the registry
types "any" or "list". A list the SDK assembles value by value at the call
(SetAdmittanceParams, for one) is not recorded here: it goes out as the
caller wrote it.

Source: the SDK release the registry itself was extracted from (SOURCE), in
the tagged releases of github.com/FAIR-INNOVATION/fairino-python-sdk. Every
other tagged release was read as well; an argument that two releases coerce
differently is left out and listed under DISAGREE.

This is what Fairino's SDK SENDS, which is evidence about the controller and
not a measurement of it.
"""
from __future__ import annotations

# (robot software release, SDK release, sha256 prefix of the SDK file read)
SOURCE: tuple[str, str, str] = ("3.9.8", "2.2.8", "2e6c9434786cad0a")

ELEMENTS: dict[str, tuple[str, ...]] = {
    "ComputePostPick": ("[float]", "", ""),
    "ComputePrePick": ("[float]", "", ""),
    "ConveyorCatchPointComp": ("[float]",),
    "ConveyorSetParam": ("[float]", "", "", ""),
    "CustomCollisionDetectionStart": ("", "[float]", "[float]", ""),
    "EndForceDragControl": ("", "", "", "", "", "[float]", "[float]", "[float]", "[float]", "", ""),
    "ExtAxisActiveECoordSys": ("", "", "float", "float", "float", "float", "float", "float", ""),
    "ExtAxisMove": ("", "float", "float", "float", "float", "", ""),
    "FT_Control": ("", "", "[int]", "[float]", "[float]", "", "", "", "", "", "", "", "", ""),
    "FT_Guard": ("", "", "[int]", "[float]", "[float]", "[float]"),
    "FT_SetRCS": ("", "[float]"),
    "FieldBusSlaveWriteDO": ("", "", "[int]"),
    "ForceAndJointImpedanceStartStop": ("", "", "[float]", "[float]", "[float]", "", ""),
    "GetForwardKin": ("[float]",),
    "GetInverseKin": ("", "[float]", ""),
    "GetInverseKinHasSolution": ("", "[float]", "[float]"),
    "GetInverseKinRef": ("", "[float]", "[float]"),
    "GetSegmentWeldPoint": ("[float]", "[float]", ""),
    "LaserTrackingSearchStart": ("", "float", "float", "float", "", "", "", ""),
    "LaserTrackingSearchStart_point": ("", "", "", "", "", "float", "float", "float"),
    "LoadIdentifyGetResult": ("[float]",),
    "LoadIdentifyMain": ("[float]", "[float]", ""),
    "MoveCart": ("[float]", "", "", "", "", "", "", ""),
    "MultilayerOffsetTrsfToBase": ("float", "float", "float", "float", "float", "float", "float", "float", "float", "", "", ""),
    "PointsOffsetEnable": ("", "[float]"),
    "ServoCart": ("", "[float]", "[float]", "[float]", "", "", "", "", ""),
    "ServoJ": ("[float]", "[float]", "", "", "", "", "", ""),
    "ServoJT": ("[float]", "", "", "[float]", "[float]"),
    "ServoJV": ("[float]", "[float]", "", "", "", "", "", ""),
    "ServoMIT": ("[float]", "[float]", "[float]", "[float]", "[float]", ""),
    "SetAnticollision": ("", "[float]", ""),
    "SetAxleLuaGripperFunc": ("", "[int]"),
    "SetCollisionStrategy": ("", "", "", "", "[int]"),
    "SetDexterousHandsFunc": ("", "[int]"),
    "SetDexterousHandsMove": ("", "", "[float]", "[int]", "[int]", ""),
    "SetExToolCoord": ("", "[float]", "[float]"),
    "SetExToolList": ("", "[float]", "[float]"),
    "SetFocusCalibPoint": ("", "float", "float", "float", "float", "float", "float"),
    "SetFocusPosition": ("float", "float", "float"),
    "SetFrictionValue_ceiling": ("[float]",),
    "SetFrictionValue_freedom": ("[float]",),
    "SetFrictionValue_level": ("[float]",),
    "SetFrictionValue_wall": ("[float]",),
    "SetLimitNegative": ("[float]",),
    "SetLimitPositive": ("[float]",),
    "SetPointToDatabase": ("", "[float]"),
    "SetRefPointInExAxisEnd": ("float", "float", "float", "float", "float", "float"),
    "SetSuckerCtrl": ("", "", "[int]"),
    "SetToolCoord": ("", "[float]", "", "", "", ""),
    "SetToolList": ("", "[float]", "", "", ""),
    "SetTrajectoryJForceTorque": ("[float]",),
    "SetWObjCoord": ("", "[float]", ""),
    "SetWObjList": ("", "[float]", ""),
    "SndRcvAxleGenComCmdData": ("", "[int]", ""),
}

# (command, argument, what the releases coerce it to)
DISAGREE: tuple[tuple[str, str, str], ...] = (
    ("FieldBusSlaveWriteAO", "status", "[int] in 3.8.5 to 3.9.6; [float] in 3.9.7 to 4.0.2"),
)
