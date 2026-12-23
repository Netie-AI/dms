"""Universal source connectors. Off unless ``DMS_UNIVERSAL_CONNECTORS`` is 1.

Import submodules directly so a flag-off boot stays light.
"""

from dms_core.universal_connectors.flag import FLAG, enabled

__all__ = ["FLAG", "enabled"]
