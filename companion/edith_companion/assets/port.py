"""`AssetPorts`: the non-blocking `safety.ports.AssetPort` facade over the async adapters.

The safety core (D3b) sequences a proposal's actions itself and calls these methods
synchronously; each returns an `Execution(status="sent")` at once and queues the work on that
asset's serial chain (so `arm` is ACKed before `takeoff` goes out). Later lifecycle
(`accepted`/`rejected`/`failed`, then `in_progress`/`completed` from telemetry watchers) goes to
`on_execution` (wired to `SafetyCore.on_execution`). `cancel_tasks(asset)` drops the queued
chain, the running command (its retries), every watcher and an in-flight hold's retries, so a
retried LOITER never overrides a newer confirmed command (I7, L16, SAF-15); `hold` runs
immediately, outside the chain. Any exception in a queued job reports `failed` (SAF-14); a
search without an area polygon fails instead of inventing one (SAF-16).
"""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import Callable

from edith_common.geo import enu_to_lla, lla_to_enu, range_m
from edith_common.models import Execution

from edith_companion.assets.adapter import AssetAdapter, CommandFailed
from edith_companion.assets.px4 import E, M

__all__ = ["AssetPorts", "square_area"]

log = logging.getLogger("edith.assets.port")
WATCH_TIMEOUT_S = 900.0


def square_area(lat: float, lon: float, size_m: float, origin) -> list[tuple[float, float]]:
    e, n, _ = lla_to_enu(lat, lon, origin.alt_msl_m, origin)
    h = size_m / 2
    return [tuple(enu_to_lla(e + de, n + dn, 0.0, origin)[:2])
            for de, dn in ((-h, -h), (h, -h), (h, h), (-h, h))]


class AssetPorts:
    def __init__(self, adapters: dict[str, AssetAdapter],
                 on_execution: Callable[[Execution], None] | None = None) -> None:
        self.ad = adapters
        self.on_execution = on_execution or (lambda e: None)
        self._q: dict[str, asyncio.Queue] = {}
        self._worker: dict[str, asyncio.Task] = {}
        self._current: dict[str, asyncio.Task | None] = {}
        self._watch: dict[str, set[asyncio.Task]] = {}
        self._hold: dict[str, asyncio.Task] = {}
        self._n_items: dict[str, int] = {}

    # ------------------------------------------------------------------ plumbing
    def _x(self, aid: str, pid: str | None, idx: int, verb: str, status: str, detail: str = "",
           mav_result: int | None = None, stop_id: str | None = None) -> Execution:
        a = self.ad[aid]
        return Execution(exec_id=str(uuid.uuid4()), proposal_id=pid, stop_id=stop_id,
                         asset_id=aid, step_idx=idx, verb=verb, status=status,
                         mav_result=mav_result, detail=detail or status,
                         ts_ms=a.clock.now_ms())

    def begin_task(self, asset_id: str, proposal_id: str, steps: list[str]) -> None:
        """A confirmed proposal starts: `AssetState.task` carries its step verbs from here on,
        so `hud.world_view.task_active` knows the last step without the proposal."""
        a = self.ad[asset_id]
        a.task_info = {"proposal_id": proposal_id, "steps": list(steps), "step_idx": 0,
                       "status": None}

    def _report(self, e: Execution) -> None:
        """`task.status` stays `"<verb> <status>"` (task_active parses it). An update from an
        earlier step of the same proposal (a composed `arm` after the search started) never
        overwrites a later step's (perception R2-3)."""
        a = self.ad[e.asset_id]
        ti = a.task_info
        stale = (e.proposal_id is not None and ti.get("proposal_id") == e.proposal_id
                 and ti.get("step_idx") is not None and e.step_idx < ti["step_idx"])
        if not stale:
            if ti.get("proposal_id") != e.proposal_id:
                ti.pop("steps", None)               # steps belong to the earlier proposal
            ti.update(proposal_id=e.proposal_id, step_idx=e.step_idx,
                      status=f"{e.verb} {e.status}")
        if a.bus is not None:
            a.bus.publish("asset.execution", e)
        try:
            self.on_execution(e)
        except Exception:  # noqa: BLE001
            log.exception("on_execution failed")

    def _ensure_worker(self, aid: str) -> asyncio.Queue:
        if aid not in self._q:
            self._q[aid] = asyncio.Queue()
        w = self._worker.get(aid)
        if w is None or w.done():
            self._worker[aid] = asyncio.get_running_loop().create_task(
                self._run(aid), name=f"port.{aid}")
        return self._q[aid]

    async def _run(self, aid: str) -> None:
        q = self._q[aid]
        while True:
            job = await q.get()
            t = asyncio.ensure_future(job())
            self._current[aid] = t
            try:
                await t
            except asyncio.CancelledError:
                if not t.cancelled():               # the worker itself is being cancelled
                    raise
            except Exception:  # noqa: BLE001 - job() reports; the chain keeps running
                log.exception("port job on %s failed", aid)
            self._current[aid] = None

    def _submit(self, aid: str, pid: str | None, idx: int, verb: str, send,
                done: Callable[[], bool] | None = None, progress: Callable[[], bool] | None = None
                ) -> Execution:
        sent = self._x(aid, pid, idx, verb, "sent")

        async def job() -> None:
            try:
                r = await send()
            except CommandFailed as e:
                st = "rejected" if "rejected" in str(e) else "failed"
                self._report(self._x(aid, pid, idx, verb, st, str(e)[:200]))
                return
            except Exception as e:  # noqa: BLE001 - any error is a failed step (SAF-14)
                log.exception("%s %s failed", aid, verb)
                self._report(self._x(aid, pid, idx, verb, "failed",
                                     f"{type(e).__name__}: {e}"[:200]))
                return
            self._report(self._x(aid, pid, idx, verb, "accepted",
                                 mav_result=r if isinstance(r, int) else None))
            if done or progress:
                self._spawn_watch(aid, pid, idx, verb, done, progress)

        self._ensure_worker(aid).put_nowait(job)
        return sent

    def _spawn_watch(self, aid, pid, idx, verb, done, progress) -> None:
        a = self.ad[aid]

        async def watch() -> None:
            if progress is not None:
                if await a.until(progress, 30.0):
                    self._report(self._x(aid, pid, idx, verb, "in_progress"))
            if done is not None:
                ok = await a.until(done, WATCH_TIMEOUT_S, 0.2)
                self._report(self._x(aid, pid, idx, verb, "completed" if ok else "failed",
                                     "" if ok else "not completed in time"))

        t = asyncio.get_running_loop().create_task(watch(), name=f"watch.{aid}.{verb}")
        s = self._watch.setdefault(aid, set())
        s.add(t)
        t.add_done_callback(s.discard)

    # ------------------------------------------------------------------ AssetPort
    def cancel_tasks(self, asset_id: str) -> list[str]:
        out: list[str] = []
        q = self._q.get(asset_id)
        while q is not None and not q.empty():
            q.get_nowait()
            out.append(f"{asset_id}.queued")
        cur = self._current.get(asset_id)
        if cur is not None and not cur.done():
            cur.cancel()
            out.append(f"{asset_id}.command")
        for t in list(self._watch.get(asset_id, ())):
            t.cancel()
            out.append(f"{asset_id}.watch")
        h = self._hold.pop(asset_id, None)
        if h is not None and not h.done():
            h.cancel()
            out.append(f"{asset_id}.hold")
        out += self.ad[asset_id].cancel_tasks()
        return out

    def hold(self, asset_id: str, *, stop_id: str) -> Execution:
        a = self.ad[asset_id]
        self.cancel_tasks(asset_id)
        sent = self._x(asset_id, None, 0, "hold", "sent", stop_id=stop_id)

        async def go() -> None:
            try:
                r = await a.hold(stop_id=stop_id)
            except CommandFailed as e:
                self._report(self._x(asset_id, None, 0, "hold", "failed", str(e)[:200],
                                     stop_id=stop_id))
                return
            if r is None:
                self._report(self._x(asset_id, None, 0, "hold", "rejected", "link lost",
                                     stop_id=stop_id))
                return
            self._report(self._x(asset_id, None, 0, "hold", "accepted", mav_result=r,
                                 stop_id=stop_id))
            if await a.until(lambda: a.mode == M.AUTO_LOITER, 5.0):
                self._report(self._x(asset_id, None, 0, "hold", "completed", stop_id=stop_id))
            else:                                    # ACKed but never reached LOITER (SAF-6)
                self._report(self._x(asset_id, None, 0, "hold", "failed",
                                     "not in LOITER after 5 s", stop_id=stop_id))

        self._hold[asset_id] = asyncio.get_running_loop().create_task(go(),
                                                                       name=f"hold.{asset_id}")
        return sent

    def arm(self, asset_id: str, *, proposal_id: str, step_idx: int) -> Execution:
        a = self.ad[asset_id]
        return self._submit(asset_id, proposal_id, step_idx, "arm",
                            lambda: a.arm(proposal_id), done=lambda: bool(a.armed))

    def takeoff(self, asset_id: str, alt_agl_m: float, *, proposal_id: str,
                step_idx: int) -> Execution:
        a = self.ad[asset_id]
        return self._submit(asset_id, proposal_id, step_idx, "takeoff",
                            lambda: a.takeoff(alt_agl_m, proposal_id),
                            done=lambda: abs(a.alt_rel - alt_agl_m) <= 1.5)

    def goto(self, asset_id: str, lat: float, lon: float, alt_agl_m: float, *,
             proposal_id: str, step_idx: int) -> Execution:
        a = self.ad[asset_id]
        return self._submit(asset_id, proposal_id, step_idx, "goto",
                            lambda: a.goto(lat, lon, alt_agl_m, proposal_id),
                            done=lambda: range_m(a.lat, a.lon, lat, lon) <= 5.0
                            and a.mode == M.AUTO_LOITER)

    def orbit(self, asset_id: str, lat: float, lon: float, radius_m: float, alt_agl_m: float,
              *, proposal_id: str, step_idx: int, verb: str = "orbit") -> Execution:
        a = self.ad[asset_id]
        return self._submit(asset_id, proposal_id, step_idx, verb,
                            lambda: a.orbit(lat, lon, radius_m, alt_agl_m, None, proposal_id),
                            progress=lambda: a.mode == M.POSCTL_ORBIT)

    def upload_mission(self, asset_id: str, area: list[tuple[float, float]], alt_agl_m: float,
                       *, takeoff: bool, proposal_id: str, step_idx: int) -> Execution:
        a = self.ad[asset_id]
        if len(area) < 3:                            # the gate checked only what it saw
            return self._x(asset_id, proposal_id, step_idx, "search", "failed",
                           "no search area")

        async def up() -> int:
            wps = a.search_waypoints(area, alt_agl_m)
            items = E.search_mission(wps, takeoff_alt_rel_m=float(alt_agl_m) if takeoff
                                     else None)
            await a.upload(items, E.MISSION_TYPE_MISSION, proposal_id)
            self._n_items[asset_id] = len(items)
            return E.RESULT_ACCEPTED

        return self._submit(asset_id, proposal_id, step_idx, "search", up)

    def start_mission(self, asset_id: str, *, proposal_id: str, step_idx: int) -> Execution:
        a = self.ad[asset_id]

        def done() -> bool:
            n = self._n_items.get(asset_id, math.inf)
            return a.last_reached >= n - 1

        return self._submit(asset_id, proposal_id, step_idx, "search",
                            lambda: a.mission_start(proposal_id),
                            progress=lambda: a.mode == M.AUTO_MISSION, done=done)

    def follow(self, asset_id: str, uid: str, standoff_m: float, *, proposal_id: str,
               step_idx: int) -> Execution:
        return self._x(asset_id, proposal_id, step_idx, "follow", "rejected",
                       "follow is P2 (D21)")

    def rtl(self, asset_id: str, *, proposal_id: str, step_idx: int) -> Execution:
        a = self.ad[asset_id]
        return self._submit(asset_id, proposal_id, step_idx, "rtl", lambda: a.rtl(proposal_id),
                            done=lambda: a.landed is True and not a.armed)

    def land(self, asset_id: str, *, proposal_id: str, step_idx: int) -> Execution:
        a = self.ad[asset_id]
        return self._submit(asset_id, proposal_id, step_idx, "land",
                            lambda: a.land(proposal_id),
                            done=lambda: a.landed is True and not a.armed)
