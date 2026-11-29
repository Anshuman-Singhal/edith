"""`python -m edith_companion` — compose the companion over the bus (PLAN §1.2, §3.1).

    python -m edith_companion [--config companion.yaml] [--asset drone1=0 ...]
                              [--allow-text-injection] [--run-dir runs/<ts>] [--profile P]

D3a composes: config → bus → eventlog (`runs/<ts>/events.jsonl`) → world → gateway (:7400 WS,
:7401 HTTP) → one `AssetAdapter` per asset (udpin 14740+i). Asset telemetry updates the
world; `session.closed` is published for I4. Safety (WS-C `SafetyCore`), alerts/HUD (WS-H),
TAK (WS-F) and perception (WS-E) plug in through `Companion.modules` (D6 wires them); this
module never imports `edith_sim`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys

from edith_common.clock import ScaledClock

from edith_companion.assets import AssetAdapter
from edith_companion.bus import Bus
from edith_companion.config import AssetConfig, CompanionConfig
from edith_companion.eventlog import EventLog
from edith_companion.gateway import Gateway
from edith_companion.world import World

log = logging.getLogger("edith.companion")


class Companion:
    def __init__(self, cfg: CompanionConfig, clock: ScaledClock | None = None) -> None:
        self.cfg = cfg
        self.clock = clock or ScaledClock.from_env()
        self.bus = Bus()
        self.run_dir = cfg.resolved_run_dir()
        self.eventlog = EventLog(self.run_dir, self.clock)
        self.eventlog.attach(self.bus)
        self.world = World(bus=self.bus)
        self.gateway = Gateway(cfg, self.bus, self.world, self.clock, health=self._health)
        self.adapters: dict[str, AssetAdapter] = {
            a.asset_id: AssetAdapter(a, clock=self.clock, bus=self.bus,
                                     dl_loss_t=cfg.com_dl_loss_t, fail_act_t=cfg.com_fail_act_t,
                                     nav_dll_act=cfg.nav_dll_act,
                                     degraded_after_s=cfg.degraded_after_s,
                                     heartbeat_hz=cfg.gcs_heartbeat_hz)
            for a in cfg.assets}
        self.modules: dict[str, object] = {}
        self.bus.subscribe("asset.state", lambda _t, st: self.world.set_asset(st))

    def _health(self) -> dict:
        return {"run_dir": str(self.run_dir), "modules": sorted(self.modules),
                "assets_detail": {k: {"link": a.link.state(a.now_s()), "mode": a.mode_name,
                                      "configured": a.configured}
                                  for k, a in self.adapters.items()}}

    async def start(self) -> None:
        await self.gateway.start()
        for a in self.adapters.values():
            await a.connect(timeout_s=None)  # vehicles may come up later
        self.eventlog.write("companion.started", companion_id=self.cfg.companion_id,
                            ws_port=self.gateway.ws_port, http_port=self.gateway.http_port,
                            speed=self.clock.speed,
                            allow_text_injection=self.cfg.allow_text_injection,
                            assets=[a.asset_id for a in self.cfg.assets])

    async def stop(self) -> None:
        for a in self.adapters.values():
            await a.close()
        await self.gateway.stop()
        self.eventlog.write("companion.stopped")
        self.eventlog.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="edith_companion")
    ap.add_argument("--config")
    ap.add_argument("--asset", action="append", default=[], metavar="ID=INSTANCE")
    ap.add_argument("--allow-text-injection", action="store_true",
                    help="headless only (the supervisor sets it with --headless, C87)")
    ap.add_argument("--run-dir")
    ap.add_argument("--token")
    ap.add_argument("--profile", help="vehicle profile YAML for COM_DL_LOSS_T/COM_FAIL_ACT_T")
    ap.add_argument("--log-level", default="INFO")
    return ap.parse_args(argv)


def build_config(a: argparse.Namespace) -> CompanionConfig:
    assets = []
    for i, spec in enumerate(a.asset):
        aid, _, inst = spec.partition("=")
        n = int(inst) if inst else i
        assets.append(AssetConfig(asset_id=aid, instance=n, callsign=f"DRONE {n + 1}",
                                  chip=f"D{n + 1}"))
    cfg = CompanionConfig.load(a.config, run_dir=a.run_dir, token=a.token,
                               allow_text_injection=a.allow_text_injection or None)
    if assets:
        cfg.assets = assets
    if a.profile:
        import yaml

        with open(a.profile) as f:
            cfg.apply_profile(yaml.safe_load(f))
    return cfg


async def amain(cfg: CompanionConfig) -> int:
    comp = Companion(cfg)
    await comp.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    print(f"edith_companion up: ws {comp.gateway.ws_url} http :{comp.gateway.http_port} "
          f"run_dir {comp.run_dir}", flush=True)
    await stop.wait()
    await comp.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    a = parse_args(argv)
    logging.basicConfig(level=a.log_level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    return asyncio.run(amain(build_config(a)))


if __name__ == "__main__":
    sys.exit(main())
