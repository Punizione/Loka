"""Bindings for persistent widgets. Only catalog keys are retained, never log text."""
from functools import partial

from ..i18n import tr


class UiTranslations:
    def __init__(self):
        self._bindings = {}

    def widget(self, factory, key, parent, **values):
        widget = factory(tr(key, **values), parent)
        self._bindings[widget.setText] = (key, values)
        return widget

    def bind(self, setter, key, **values):
        """Replace any earlier binding for this property, e.g. a status label."""
        self._bindings[setter] = (key, values)
        text = tr(key, **values)
        setter(text)
        return text

    def add_option(self, combo, key, data=None, **values):
        """For fixed lists only. Keep item data, selection and signals untouched."""
        index = combo.count()
        combo.addItem(tr(key, **values), userData=data)
        self._bindings[partial(combo.setItemText, index)] = (key, values)

    def headers(self, table, keys):
        table.setHorizontalHeaderLabels([tr(key) for key in keys])
        for index, key in enumerate(keys):
            self._bindings[table.horizontalHeaderItem(index).setText] = (key, {})

    def refresh(self):
        for setter, (key, values) in self._bindings.items():
            setter(tr(key, **values))
