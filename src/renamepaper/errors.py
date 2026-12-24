"""Fehlermeldungen für den Nutzer, in beiden Sprachen und ohne technische Rohtexte."""

from __future__ import annotations

import requests


class LocalizedText(str):
    """Meldung, die bereits in der Liste steht und beim Umschalten der Sprache mitwechseln soll."""

    lang: str
    de: str
    en: str

    def __new__(cls, lang: str, *, de: str, en: str) -> LocalizedText:
        text = super().__new__(cls, en if lang == "en" else de)
        text.lang, text.de, text.en = lang, de, en
        return text

    def __getnewargs_ex__(self) -> tuple[tuple[str], dict[str, str]]:
        return (self.lang,), {"de": self.de, "en": self.en}  # für copy und pickle

    def in_lang(self, lang: str) -> LocalizedText:
        return LocalizedText(lang, de=self.de, en=self.en)


class UserError(RuntimeError):
    """Fehler, dessen Ursache der Nutzer verstehen und oft selbst beheben kann."""

    def __init__(self, *, de: str, en: str) -> None:
        super().__init__(en)
        self.de = de
        self.en = en


class PdfReadError(UserError):
    """Die PDF lässt sich nicht lesen (fehlt, leer, beschädigt, passwortgeschützt oder kein Zugriff)."""


def user_message(exc: BaseException, lang: str) -> str:
    """Meldung zu einem Fehler; bei unerwarteten Fehlern nur ein Verweis auf das Protokoll."""
    en = lang == "en"
    if isinstance(exc, UserError):
        return exc.en if en else exc.de
    if isinstance(exc, requests.RequestException):  # erbt von OSError, daher zuerst
        return "No connection to the server." if en else "Keine Verbindung zum Server."
    if isinstance(exc, OSError):
        reason = exc.strerror or type(exc).__name__
        return f"File access failed ({reason})." if en else f"Dateizugriff fehlgeschlagen ({reason})."
    name = type(exc).__name__
    return f"Unexpected error ({name}), see the log." if en else f"Unerwarteter Fehler ({name}), siehe Protokoll."
