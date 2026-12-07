"""Switch a running camera between its production and calibration colour profiles.

ROS-free so the policy is unit-testable: the node injects ``get_parameter`` / ``set_parameter``
callables backed by the camera driver's parameter services. realsense2_camera applies a new
``rgb_camera.color_profile`` only after the colour stream is re-enabled, so every switch sets the
profile and then toggles ``enable_color`` off and on (about two seconds on the D435).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable


PROFILE_PARAMETER = "rgb_camera.color_profile"
ENABLE_PARAMETER = "enable_color"


def profile_size(profile: str) -> tuple[int, int]:
    """Return (width, height) of a ``WIDTHxHEIGHTxFPS`` profile string."""
    width, height, _fps = (int(part) for part in profile.split("x"))
    return width, height


class ColorProfileSwitcher:
    """Track and change one camera's colour profile; thread-safe."""

    def __init__(
        self,
        *,
        get_parameter: Callable[[str], Any],
        set_parameter: Callable[[str, Any], None],
        calibration_profile: str,
        production_profile: str,
        idle_restore_sec: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._get_parameter = get_parameter
        self._set_parameter = set_parameter
        self.calibration_profile = calibration_profile
        self.production_profile = production_profile
        self._idle_restore_sec = float(idle_restore_sec)
        self._clock = clock
        self._lock = threading.Lock()
        self._active: str | None = None
        self._last_use = 0.0
        self.switched_at = 0.0

    @property
    def active_profile(self) -> str | None:
        """The profile last read or applied; ``None`` until the camera has been reached."""
        return self._active

    def _apply(self, profile: str) -> None:
        self._set_parameter(PROFILE_PARAMETER, profile)
        self._set_parameter(ENABLE_PARAMETER, False)
        self._set_parameter(ENABLE_PARAMETER, True)
        self._active = profile
        self.switched_at = self._clock()

    def ensure_calibration(self) -> bool:
        """Switch to the calibration profile if needed; return whether a switch happened."""
        with self._lock:
            self._last_use = self._clock()
            if self._active == self.calibration_profile:
                return False
            if self._active is None:
                self._active = str(self._get_parameter(PROFILE_PARAMETER))
                if self._active == self.calibration_profile:
                    return False
            self._apply(self.calibration_profile)
            return True

    def restore_production(self) -> bool:
        """Switch back to the production profile if the camera is not on it; return whether it switched."""
        with self._lock:
            if self._active is None:
                self._active = str(self._get_parameter(PROFILE_PARAMETER))
            if self._active == self.production_profile:
                return False
            self._apply(self.production_profile)
            return True

    def idle_restore_due(self) -> bool:
        """Return whether the calibration profile has been left unused for too long."""
        with self._lock:
            return (
                self._active == self.calibration_profile
                and self._clock() - self._last_use > self._idle_restore_sec
            )
