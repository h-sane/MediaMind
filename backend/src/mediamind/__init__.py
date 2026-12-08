"""MediaMind engine — filesystem-first AI media manager backend."""

__version__ = "0.1.2"

from mediamind.core.untrusted import restrict_decoders

restrict_decoders()
