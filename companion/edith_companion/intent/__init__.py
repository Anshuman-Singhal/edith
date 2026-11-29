"""Intent layer (WS-C, D4): normalizer profiles, grammar v2, resolver and read-back rows."""

from .normalize import Gazetteer, Normalized, normalize
from .parser import ParseContext, interpret, summarize

__all__ = ["Gazetteer", "Normalized", "ParseContext", "interpret", "normalize", "summarize"]
