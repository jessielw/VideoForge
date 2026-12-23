"""Which jobs a machine takes by itself: the user's limits on their encoder and output resolution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from videoforge.core.job import JobSpec
from videoforge.core.models import Plan
from videoforge.core.naming import resolution_class
from videoforge.server.concurrency import default_limits

RESOLUTIONS = ("480p", "576p", "720p", "1080p", "1440p", "2160p")  # resolution_class's, smallest first


@dataclass(frozen=True, slots=True)
class Takes:
    encoders: tuple[str, ...] | None = None  # encoder_type's names; None: any
    min_resolution: str = ""  # "" for no limit
    max_resolution: str = ""

    @classmethod
    def parse(cls, value: Any) -> Takes:
        """The page's choice. ValueError for a bad one."""
        if not isinstance(value, dict) or value.keys() - {"encoders", "min_resolution", "max_resolution"}:
            raise ValueError("What a machine takes is its encoders, min_resolution and max_resolution")
        encoders = value.get("encoders")
        if encoders is not None:
            known = list(default_limits())
            if not isinstance(encoders, list) or any(e not in known for e in encoders):
                raise ValueError(f"The encoders are any of {', '.join(known)}")
            if not encoders:
                raise ValueError("Choose at least one encoder, or turn off Takes jobs")
            encoders = tuple(e for e in known if e in encoders)
            if len(encoders) == len(known):
                encoders = None  # and any that's added later
        low, high = value.get("min_resolution") or "", value.get("max_resolution") or ""
        if any(r and r not in RESOLUTIONS for r in (low, high)):
            raise ValueError(f"A resolution is one of {', '.join(RESOLUTIONS)}")
        if low and high and RESOLUTIONS.index(low) > RESOLUTIONS.index(high):
            raise ValueError("The lowest resolution is above the highest")
        return cls(encoders, low, high)

    def problem(self, encoder: str, resolution: str) -> str:
        """Why a job isn't one of these ("only takes ..."), "" when it is. A job of unknown resolution is."""
        if self.encoders is not None and encoder not in self.encoders:
            return f"only takes {', '.join(self.encoders)}"
        if not resolution:
            return ""
        at = RESOLUTIONS.index(resolution)
        low = RESOLUTIONS.index(self.min_resolution) if self.min_resolution else 0
        high = RESOLUTIONS.index(self.max_resolution) if self.max_resolution else len(RESOLUTIONS) - 1
        return "" if low <= at <= high else f"only takes {self._range()}"

    def _range(self) -> str:
        low, high = self.min_resolution, self.max_resolution
        if low and high:
            return low if low == high else f"{low} to {high}"
        return f"{low} and up" if low else f"up to {high}"


def output_resolution(spec: JobSpec, plan: Plan | None) -> str:
    """The resolution of the job's finished video: after its crop and resize, or the reused video's. "" when it isn't
    known."""
    if plan is None:
        return ""
    video = plan.source.video if spec.encodes_video else plan.encode_video or plan.source.video
    if video is None:
        return ""
    size = spec.video.output_size(video.width, video.height) if spec.encodes_video else (video.width, video.height)
    return resolution_class(*size) if min(size) > 0 else ""
