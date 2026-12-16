from types import SimpleNamespace as NS

import pytest

from pose6d_perception.profiles import validate_screening_profiles, with_profile


def test_missing_section_is_strict_only():
    assert validate_screening_profiles(None) == {"order": ["strict"], "profiles": {"strict": {}}}


def test_relaxed_profile_is_kept():
    out = validate_screening_profiles({"order": ["strict", "relaxed"], "profiles": {
        "strict": {}, "relaxed": {"grasp_collision": {"minimum_cluster_pixels": 15}}}})
    assert out["order"] == ["strict", "relaxed"]
    assert out["profiles"]["relaxed"] == {"grasp_collision": {"minimum_cluster_pixels": 15}}


@pytest.mark.parametrize("section,key,value", [
    ("grasp_collision", "support_clearance_m", 0.0),
    ("grasp_collision", "cover_tolerance_m", 0.02),
    ("grasp_collision", "cover_minimum_pixels", 300),
    ("grasp_tables", "min_width_m", 0.004),
    ("motion_plan", "minimum_clearance_m", 0.0),
    ("profile", "workspace_m", [[0, 0, 0], [1, 1, 1]]),
])
def test_never_relaxed_keys_are_refused(section, key, value):
    with pytest.raises(ValueError, match="never relaxed"):
        validate_screening_profiles({"order": ["bad"], "profiles": {"bad": {section: {key: value}}}})


@pytest.mark.parametrize("raw,message", [
    ({"order": ["missing"], "profiles": {"strict": {}}}, "unknown profile"),
    ({"order": [], "profiles": {"strict": {}}}, "order"),
    ({"order": ["r"], "profiles": {"r": {"grasp_collision": {"minimum_cluster_pixels": 0}}}}, "minimum_cluster_pixels"),
    ({"order": ["r"], "profiles": {"r": {"grasp_selection": {"maximum_down_angle_deg": 95}}}}, "maximum_down_angle_deg"),
])
def test_invalid_profiles_are_rejected(raw, message):
    with pytest.raises(ValueError, match=message):
        validate_screening_profiles(raw)


def test_with_profile_overlays_without_touching_the_original():
    settings = NS(raw={"grasp_collision": {"minimum_cluster_pixels": 3, "support_clearance_m": 0.01}, "x": 1},
                  selection={"maximum_down_angle_deg": 40.0})
    out = with_profile(settings, {"grasp_collision": {"minimum_cluster_pixels": 15}})
    assert out.raw["grasp_collision"] == {"minimum_cluster_pixels": 15, "support_clearance_m": 0.01}
    assert out.raw["x"] == 1 and out.selection == {"maximum_down_angle_deg": 40.0}
    assert settings.raw["grasp_collision"]["minimum_cluster_pixels"] == 3
    assert with_profile(settings, {}) is settings
