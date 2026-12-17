"""Settings footer status items."""
from ..i18n import tr_noop
from ..runtime_options import option_enabled


_ITEMS = (
    (0, tr_noop('骨骼强兼')),
    (1, tr_noop('版本强兼')),
)


def active_badges():
    return tuple((slot, label) for slot, label in _ITEMS if option_enabled(slot))
