"""TAK / CoT for the companion (WS-F, D5; interfaces §7). See `service.TakService` for the API."""

from .cot import CotEvent, parse, to_xml
from .guard import Provenance, ScopeGuard
from .link import LinkMonitor, Outbox
from .service import TakConfig, TakService, to_teammate
from .transports import MemoryTransport, make_transport

__all__ = ["CotEvent", "parse", "to_xml", "Provenance", "ScopeGuard", "LinkMonitor", "Outbox",
           "TakConfig", "TakService", "to_teammate", "MemoryTransport", "make_transport"]
