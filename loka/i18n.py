"""Runtime language selection and exact lookup of built-in message templates."""
from functools import lru_cache


LANGUAGES=('zh_CN','en_US')


@lru_cache(maxsize=1)
def english_catalog():
    # Static imports keep all catalogs discoverable by the existing freezer.
    from .locales.en_main import MESSAGES as main
    from .locales.en_actions import MESSAGES as actions
    from .locales.en_messages import MESSAGES as backend
    from .locales.en_sequence_materials import MESSAGES as sequence_materials
    return {**main, **actions, **backend, **sequence_materials}


class Translator:
    def __init__(self,language='zh_CN',messages=None):
        self.language=language if language in LANGUAGES else 'zh_CN'
        self._messages=messages

    def tr(self,source,/,*args,**kwargs):
        """Translate only the template. Formatting values are opaque."""
        source=str(source)
        text=source
        if self.language=='en_US':
            messages=english_catalog() if self._messages is None else self._messages
            text=messages.get(source,source)
        return text.format(*args,**kwargs) if args or kwargs else text


_translator=Translator()


def set_language(language):
    """Select the language for subsequent calls without changing saved settings."""
    global _translator
    _translator=Translator(language)
    return _translator.language


def get_language():
    return _translator.language


def tr(source,/,*args,**kwargs):
    return _translator.tr(source,*args,**kwargs)


def tr_noop(source: str) -> str:
    """Mark a static catalog key for translation with tr() at display time."""
    return source


def install_qt_translations(app,language=None):
    """Replace toolkit translations at startup or after a language change."""
    if app is None:return
    from PySide6.QtCore import QLibraryInfo,QLocale,QTranslator
    from qfluentwidgets import FluentTranslator
    for translator in getattr(app,'_loka_translators',()):app.removeTranslator(translator)
    locale=QLocale(language if language in LANGUAGES else get_language())
    QLocale.setDefault(locale)
    # The tuple owns this pair. Parenting them to app would retain every
    # removed translator until the application exits.
    qt=QTranslator()
    qt.load(locale,'qtbase','_',QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    fluent=FluentTranslator(locale)
    app._loka_translators=(qt,fluent)
    app.installTranslator(qt);app.installTranslator(fluent)
