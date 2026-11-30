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
    def __init__(self, cfg: CompanionConfig, clock: ScaledClock | None = None,
                 scenario: dict | None = None) -> None:
        self.cfg = cfg
        self.clock = clock or ScaledClock.from_env()
        self.bus = Bus()
        self.run_dir = cfg.resolved_run_dir()
        self.eventlog = EventLog(self.run_dir, self.clock)
        self.eventlog.attach(self.bus)
        self.world = World(bus=self.bus)
        self.modules: dict[str, object] = {}
        projector = None
        if cfg.hud == "real":
            from edith_companion.hud.projector import HudProjector, HudSettings
            from edith_companion.world.bridge import HudBridge, LinkAlerts

            projector = HudBridge(self.bus, projector=HudProjector(
                HudSettings(cruise_mps=self.cfg.cruise_mps)))
            self.modules["alerts"] = projector.engine
            self.modules["hud"] = projector.projector
            self.modules["link_alerts"] = LinkAlerts(self.bus, projector, self.world, self.clock)
        self.gateway = Gateway(cfg, self.bus, self.world, self.clock, projector=projector,
                               health=self._health)
        self.adapters: dict[str, AssetAdapter] = {
            a.asset_id: AssetAdapter(a, clock=self.clock, bus=self.bus,
                                     dl_loss_t=cfg.com_dl_loss_t, fail_act_t=cfg.com_fail_act_t,
                                     nav_dll_act=cfg.nav_dll_act,
                                     degraded_after_s=cfg.degraded_after_s,
                                     heartbeat_hz=cfg.gcs_heartbeat_hz)
            for a in cfg.assets}
        self.bus.subscribe("asset.state", lambda _t, st: self.world.set_asset(st))
        self.tak = self._make_tak() if cfg.tak != "off" else None
        self.scenario = scenario
        self.safety = None
        if cfg.safety:
            from edith_companion.world.wiring import SafetyWiring

            self.safety = SafetyWiring(self, scenario)
            self.modules["safety"] = self.safety.core
        else:
            self.bus.subscribe("voice.final", self._on_final)
        self.perception = None
        if cfg.perception and cfg.assets:
            from edith_companion.world.perception_wiring import PerceptionLoop
            from edith_companion.world.wiring import scenario_context

            self.perception = PerceptionLoop(self, scenario_context(scenario)["origin"])
            self.modules["perception"] = self.perception.p

    def _make_tak(self):
        from edith_companion.tak.service import TakConfig, TakService

        tak = TakService(TakConfig(companion_id=self.cfg.companion_id, transport=self.cfg.tak,
                                   outbox_path=str(self.run_dir / "tak_outbox.sqlite")),
                         self.clock)                  # the outbox follows --run-dir (R2-10)

        def on_link(state: str, t_ms: int) -> None:
            self.world.set(tak=state)
            self.bus.publish("tak.link", {"state": state, "t_ms": t_ms})

        def on_tm(tp) -> None:
            self.world.teammates[tp.uid] = tp
            self.bus.publish("tak.teammate", tp)
            self.world.changed()

        tak.on_link_state(on_link)
        tak.on_teammate(on_tm)
        self.bus.subscribe("asset.state", lambda _t, st: tak.publish_asset(st))
        self.bus.subscribe("feedback.*", lambda _t, fb: tak.on_feedback(fb))
        self.modules["tak"] = tak
        return tak

    def _on_final(self, _topic: str, m: dict) -> None:
        """voice.final -> WS-C intent parse, logged as `intent.parsed`. Proposals, confirm and
        stop belong to the safety core (D3b), which subscribes to the same topic."""
        try:
            from edith_companion.intent import ParseContext, interpret
        except ImportError:  # pragma: no cover
            return
        op = self.world.operator
        ctx = ParseContext(heading_snapshot_deg=op.heading_deg, operator_pos=(op.lat, op.lon))
        try:
            intent = interpret(m["text"], "spoken",
                               ctx, session_id=m.get("session_id"), engine=m.get("engine",
                                                                                 "text"))
        except Exception as e:  # noqa: BLE001 - a bad utterance never takes the companion down
            self.bus.publish("intent.error", {"text": m.get("text"), "error": repr(e)[:300]})
            return
        self.bus.publish("intent.parsed", intent)

    def _health(self) -> dict:
        return {"run_dir": str(self.run_dir), "modules": sorted(self.modules),
                "perception": self.perception.stats if self.perception else None,
                "assets_detail": {k: {"link": a.link.state(a.now_s()), "mode": a.mode_name,
                                      "configured": a.configured}
                                  for k, a in self.adapters.items()}}

    async def start(self) -> None:
        await self.gateway.start()
        if self.tak is not None:
            await self.tak.start()
            op = self.world.operator
            self.tak.update_self(op.lat, op.lon, self.world.origin.alt_msl_m, 0.0, 0.0)
        for a in self.adapters.values():
            await a.connect(timeout_s=None)  # vehicles may come up later
        if self.safety is not None:
            self.safety.start()
        if self.perception is not None:
            self.perception.start()
        self.eventlog.write("companion.started", companion_id=self.cfg.companion_id,
                            ws_port=self.gateway.ws_port, http_port=self.gateway.http_port,
                            speed=self.clock.speed,
                            allow_text_injection=self.cfg.allow_text_injection,
                            assets=[a.asset_id for a in self.cfg.assets])

    async def stop(self) -> None:
        """Stop every part; one failing part never leaves the others (sockets, the gateway, the
        event log) running or unflushed (RUN-1)."""
        steps = [("safety", self.safety and self.safety.stop),
                 ("perception", self.perception and self.perception.stop),
                 *((f"adapter {k}", a.close) for k, a in self.adapters.items()),
                 ("tak", self.tak and self.tak.stop), ("gateway", self.gateway.stop)]
        failed = []
        for name, stop in steps:
            if not stop:
                continue
            try:
                await stop()
            except Exception as e:  # noqa: BLE001 - keep stopping the rest
                log.exception("stopping %s failed", name)
                failed.append(f"{name}: {e!r}"[:200])
        try:
            self.eventlog.write("companion.stopped", errors=failed)
        finally:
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
    ap.add_argument("--tak", choices=["off", "mesh-emu", "mesh", "tcp"], default=None)
    ap.add_argument("--hud", choices=["real", "minimal"], default=None)
    ap.add_argument("--detector", choices=["offload", "gt", "yolox"], default=None,
                    help="offload/gt: Detection datagrams on 5800+i (default); yolox: tiled "
                         "YOLOX-Tiny on the decoded RTP frames (needs ./edith fetch models)")
    ap.add_argument("--scenario", help="scenario YAML: origin, gazetteer, AO, operator start")
    ap.add_argument("--no-safety", action="store_true", help="tests only: no SafetyCore")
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
                               allow_text_injection=a.allow_text_injection or None,
                               tak=a.tak, hud=a.hud, detector=a.detector)
    if assets:
        cfg.assets = assets
    if a.profile:
        import yaml

        with open(a.profile) as f:
            cfg.apply_profile(yaml.safe_load(f))
    return cfg


def load_scenario_dict(path: str | None) -> dict | None:
    if not path:
        return None
    from edith_common.io import load_yaml  # YAML 1.2: scenario `on:` keys stay strings

    with open(path) as f:
        return load_yaml(f.read())


async def amain(cfg: CompanionConfig, scenario: dict | None = None) -> int:
    comp = Companion(cfg, scenario=scenario)
    await comp.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    print(f"edith_companion up: ws {comp.gateway.ws_url} http :{comp.gateway.http_port} "
          f"run_dir {comp.run_dir}", flush=True)
    if comp.gateway.token_generated:           # R2-4: a given token is never echoed to a log
        print(f"edith_companion token {cfg.token} (also in {comp.gateway.token_path})",
              flush=True)
    await stop.wait()
    await comp.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    a = parse_args(argv)
    logging.basicConfig(level=a.log_level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = build_config(a)
    if a.no_safety:
        cfg.safety = False
    return asyncio.run(amain(cfg, load_scenario_dict(a.scenario)))


if __name__ == "__main__":
    sys.exit(main())
