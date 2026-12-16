"""CSA 2.0: Customer Sentiment Agent.

Layers:
    csa.sources   read calls and messages from outside systems (Wispr now).
    csa.models    one shared data model, field names as in the FRS tracker tabs.
    csa.store     where normalized records are kept (local JSON now, Sheet later).
"""

__version__ = "0.2.1"
