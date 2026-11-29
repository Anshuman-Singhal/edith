"""`AssetAdapter.sent` stays bounded and holds no GCS heartbeats (runtime review RUN-21)."""

from edith_common.clock import ScaledClock
from edith_companion.assets.adapter import AssetAdapter
from edith_companion.config import AssetConfig
from pymavlink.dialects.v20 import common as mavlink


class _Proto:
    def send(self, b):
        return True


def test_sent_is_bounded_and_skips_heartbeats():
    ad = AssetAdapter(AssetConfig(asset_id="drone1", instance=0, callsign="D1", chip="D1"),
                      clock=ScaledClock(0, 1.0))
    ad.proto = _Proto()
    hb = mavlink.MAVLink_heartbeat_message(6, 8, 0, 0, 4, 3)
    for _ in range(5000):
        assert ad._send(hb)
    assert len(ad.sent) == 0
    req = mavlink.MAVLink_command_long_message(1, 1, 511, 0, 33, 0, 0, 0, 0, 0, 0)
    for _ in range(5000):
        ad._send(req)
    assert 0 < len(ad.sent) <= 2000
