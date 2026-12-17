"""Shared model status messages."""

from .i18n import tr, tr_noop

UNSUPPORTED_MODEL_MESSAGE = tr_noop('此版本不支持此类MOD。请自行联系原MOD作者')


class UnsupportedModelError(ValueError):
    def __init__(self):
        super().__init__(tr(UNSUPPORTED_MODEL_MESSAGE))
