"""Replay feeds (C95) — skeleton.

``ReplayClip`` decodes a clip with PyAV and yields frames resized to 1280×720 (BGR), looping.
Replay frames carry ``geo_quality: pseudo`` on the companion side (``FeedConfig``; FrameMeta has
no such field yet, see docs/requests/e.md); the sidecar pose is the drone's true pose + nav noise
and is for display only. Not done yet (P1, ``goal2_*`` scenarios): clip registry/lockfile,
splice boundaries, per-clip timing. CI never uses replay (C59).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np

REPLAY_W, REPLAY_H = 1280, 720


class ReplayClip:
    def __init__(self, path: str | Path, w: int = REPLAY_W, h: int = REPLAY_H, loop: bool = True):
        self.path, self.w, self.h, self.loop = Path(path), w, h, loop
        self._it: Iterator[np.ndarray] | None = None
        self.splices = 0

    def _frames(self) -> Iterator[np.ndarray]:
        import av

        while True:
            with av.open(str(self.path)) as c:
                for f in c.decode(video=0):
                    img = f.to_ndarray(format="bgr24")
                    if img.shape[1] != self.w or img.shape[0] != self.h:
                        img = cv2.resize(img, (self.w, self.h), interpolation=cv2.INTER_AREA)
                    yield img
            self.splices += 1
            if not self.loop:
                return

    def next_frame(self) -> np.ndarray | None:
        if self._it is None:
            self._it = self._frames()
        return next(self._it, None)
