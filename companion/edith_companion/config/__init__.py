"""One YAML config for the companion (PLAN §3.1).

`CompanionConfig.load(path, **overrides)` reads a YAML file (optional) and applies keyword
overrides; every port goes through `edith_common.ports.port` so `EDITH_PORT_BASE` applies.
Profile-derived link timings (`COM_DL_LOSS_T`, `COM_FAIL_ACT_T`) come from the vehicle profile
the scenario names; the companion never *applies* profile params (C90).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml
from edith_common.ports import port

__all__ = ["AssetConfig", "CompanionConfig", "default_run_dir"]


@dataclass
class AssetConfig:
    asset_id: str = "drone1"
    instance: int = 0
    callsign: str = "DRONE 1"
    chip: str = "D1"
    kind: str = "quad"
    host: str = "127.0.0.1"
    mav_port: int | None = None  # companion udpin; default port("companion_mavlink", instance)

    def udpin_port(self) -> int:
        return self.mav_port if self.mav_port is not None else port("companion_mavlink",
                                                                    self.instance)


def default_run_dir() -> Path:
    env = os.environ.get("EDITH_RUN_DIR")
    if env:
        return Path(env)
    import time

    from edith_common.clock import ScaledClock

    ts = time.strftime("%Y%m%dT%H%M%S", time.gmtime(ScaledClock.from_env().t0_ns / 1e9))
    return Path("runs") / ts


@dataclass
class CompanionConfig:
    companion_id: str = "companion-01"
    host: str = "127.0.0.1"
    ws_port: int | None = None    # default port("ws")
    http_port: int | None = None  # default port("http")
    token: str = ""               # empty: the gateway generates one (or EDITH_TOKEN), R2-4
    allow_text_injection: bool = False
    hud_max_hz: float = 10.0
    hud_heartbeat_hz: float = 2.0
    ping_hz: float = 1.0
    run_dir: Path | None = None
    assets: list[AssetConfig] = field(default_factory=list)
    com_dl_loss_t: float = 20.0
    com_fail_act_t: float = 5.0
    nav_dll_act: int = 2
    cruise_mps: float = 10.0          # MPC_XY_CRUISE; the card's SENT · ETA estimate
    degraded_after_s: float = 1.5
    gcs_heartbeat_hz: float = 1.0
    hud: str = "real"           # real = WS-H HudProjector + AlertEngine; minimal = stub
    safety: bool = True         # WS-C SafetyCore (D3b)
    perception: bool = True     # WS-E perception on FrameMeta 5700+i + Detections 5800+i
    detector: str = "offload"   # offload|gt: Detection datagrams 5800+i; yolox: tiled YOLOX
    tak: str = "off"            # off | mesh-emu | mesh | tcp (WS-F TakService)

    def ws(self) -> int:
        return self.ws_port if self.ws_port is not None else port("ws")

    def http(self) -> int:
        return self.http_port if self.http_port is not None else port("http")

    def resolved_run_dir(self) -> Path:
        return Path(self.run_dir) if self.run_dir else default_run_dir()

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CompanionConfig:
        known = {f.name for f in fields(cls)}
        unknown = set(d) - known
        if unknown:
            raise KeyError(f"unknown config keys: {sorted(unknown)}")
        d = dict(d)
        if "assets" in d:
            d["assets"] = [a if isinstance(a, AssetConfig) else AssetConfig(**a)
                           for a in d["assets"]]
        if d.get("run_dir") is not None:
            d["run_dir"] = Path(d["run_dir"])
        return cls(**d)

    @classmethod
    def load(cls, path: str | Path | None = None, **overrides: Any) -> CompanionConfig:
        data: dict[str, Any] = {}
        if path:
            data = yaml.safe_load(Path(path).read_text()) or {}
        data.update({k: v for k, v in overrides.items() if v is not None})
        return cls.from_dict(data)

    def apply_profile(self, profile: dict[str, Any]) -> None:
        """Take the link-timing keys and cruise speed from a vehicle profile (read only, C90)."""
        self.com_dl_loss_t = float(profile.get("COM_DL_LOSS_T", self.com_dl_loss_t))
        self.com_fail_act_t = float(profile.get("COM_FAIL_ACT_T", self.com_fail_act_t))
        self.nav_dll_act = int(profile.get("NAV_DLL_ACT", self.nav_dll_act))
        self.cruise_mps = float(profile.get("MPC_XY_CRUISE", self.cruise_mps))
