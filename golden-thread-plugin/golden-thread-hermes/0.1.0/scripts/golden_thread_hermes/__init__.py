"""Golden Thread for a Hermes agent host (gt-hermes 0.1.0).

Two entry points, both loaded by the host, neither doing anything when imported:

  golden_thread_hermes.provider:GoldenThreadMemoryProvider   a memory provider (14 tools)
  golden_thread_hermes.guardrails                             a plugin whose register(ctx) adds a
                                                              pre_tool_call guard

The vault, its Core rules, the write queue and the broker all belong to an installed gt; this
package finds them at run time (corelink.py) and never carries a copy of any of them.

UNTESTED against a real Hermes host: the tests drive it through a stand-in host.
"""

__version__ = "0.1.0"
