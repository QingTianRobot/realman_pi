"""Screening profiles: named, ordered overrides of the grasp screening limits (pure, no rclpy).

A detection screens one observation with each profile in order and stops at the first that yields a candidate.
Only the keys in RELAXABLE may change. Everything that keeps the gripper off the belt and the arm out of the
cell (support clearance, covered-object rejection, minimum width, workspace, IK, arm clearance) is never relaxed.
"""

import dataclasses
from types import SimpleNamespace

from .grasp_collision import DEFAULTS as GC_DEFAULTS
from .grasp_screening import validate_grasp_selection_config
from .object_render import validate_clutter_config

RELAXABLE = {
    "grasp_collision": {"minimum_cluster_pixels", "minimum_observed_fraction", "depth_tolerance_m"},
    "grasp_selection": {"maximum_down_angle_deg"},
}
DEFAULT = {"order": ["strict"], "profiles": {"strict": {}}}


def _check(name, profile):
    if not isinstance(profile, dict):
        raise ValueError(f"screening profile {name} must be a mapping")
    for section, keys in profile.items():
        allowed = RELAXABLE.get(section, set())
        for key in (keys or {}):
            if key not in allowed:
                raise ValueError(f"screening profile {name} may not change {section}.{key} (never relaxed)")
    collision = profile.get("grasp_collision") or {}
    if collision:
        # validate_clutter_config merges over object_render.DEFAULTS; fine for a partial dict
        # (it will fill in any missing keys from DEFAULTS and validate them)
        validate_clutter_config({**GC_DEFAULTS, **collision})
        # Also check the grasp_collision.py-specific RELAXABLE key (not covered by validate_clutter_config)
        merged = {**GC_DEFAULTS, **collision}
        if type(merged["minimum_cluster_pixels"]) is not int or merged["minimum_cluster_pixels"] < 1:
            raise ValueError(
                f"grasp_collision.minimum_cluster_pixels must be an integer >= 1")
    selection = profile.get("grasp_selection") or {}
    if selection:
        validate_grasp_selection_config({**selection})
        # Screening profiles must not point past horizontal (a grasp tilted > 90° from vertical is upward)
        if "maximum_down_angle_deg" in selection:
            if selection["maximum_down_angle_deg"] > 90:
                raise ValueError(
                    f"grasp_selection.maximum_down_angle_deg must be <= 90 in a screening profile")


def validate_screening_profiles(raw):
    if raw is None:
        return {"order": list(DEFAULT["order"]), "profiles": {"strict": {}}}
    profiles = dict(raw.get("profiles") or {})
    order = list(raw.get("order") or [])
    if not order:
        raise ValueError("screening_profiles.order must list at least one profile")
    for name in order:
        if name not in profiles:
            raise ValueError(f"screening_profiles.order names unknown profile {name!r}")
    cleaned = {}
    for name, profile in profiles.items():
        profile = profile or {}
        _check(name, profile)
        cleaned[name] = {section: dict(keys) for section, keys in profile.items() if keys}
    return {"order": order, "profiles": cleaned}


def with_profile(settings, overrides):
    """Return settings with the profile's overrides laid over raw['grasp_collision'] and selection."""
    if not overrides:
        return settings
    raw = dict(settings.raw)
    raw["grasp_collision"] = {**raw["grasp_collision"], **overrides.get("grasp_collision", {})}
    selection = {**settings.selection, **overrides.get("grasp_selection", {})}
    if dataclasses.is_dataclass(settings):
        return dataclasses.replace(settings, raw=raw, selection=selection)
    return SimpleNamespace(**{**vars(settings), "raw": raw, "selection": selection})
