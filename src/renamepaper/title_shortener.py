"""Titelbereinigung, integrierte lokale KI-Zusammenfassung (Qwen2.5-3B) und verbesserter Regel-Fallback."""

from __future__ import annotations

import html
import re

from .local_llm import MODEL_SHORT_NAME, LocalTitleLLM

# Generische Präfixe vor Doppelpunkt, die NICHT allein als Zusammenfassung stehen sollten
_WEAK_COLON_PREFIXES: set[str] = {
    "review", "mini-review", "minireview", "perspective", "comment", "reply",
    "editorial", "erratum", "corrigendum", "letter", "note", "brief report",
    "short communication", "research article", "original article", "tutorial",
    "invited review", "feature article", "rapid communication", "preface",
}

# Verbose akademische Einleitungen
_LEAD_IN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:an?\s+)?experimental\s+and\s+theoretical\s+(?:study|investigation|analysis)\s+(?:of|on)\s+", re.I),
    re.compile(r"^(?:an?\s+)?theoretical\s+and\s+experimental\s+(?:study|investigation|analysis)\s+(?:of|on)\s+", re.I),
    re.compile(r"^(?:an?\s+)?(?:experimental|theoretical|numerical|quantitative|qualitative|systematic|comprehensive)\s+(?:study|investigation|analysis|determination|characterization)\s+(?:of|on)\s+", re.I),
    re.compile(r"^(?:an?\s+)?(?:study|investigation|analysis|characterization|determination|evaluation|assessment|review)\s+(?:of|on)\s+", re.I),
    re.compile(r"^(?:on|towards|toward)\s+(?:the|a|an)\s+", re.I),
    re.compile(r"^(?:on|towards|toward)\s+", re.I),
    re.compile(r"^(?:a|an)\s+(?:novel|new|simple|facile|robust|versatile|general)\s+", re.I),
    re.compile(r"^(?:novel|new)\s+", re.I),
    re.compile(r"^(?:do|does|can|could|are|is)\s+", re.I),
    re.compile(r"^(?:the|a|an)\s+", re.I),
)

# Umständliche Zwischenformulierungen -> knapper Ersatz
_PHRASE_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bin order to\b", re.I), "to"),
    (re.compile(r"\bas a function of\b", re.I), "vs"),
    (re.compile(r"\bby means of\b", re.I), "via"),
    (re.compile(r"\bwith respect to\b", re.I), "wrt"),
    (re.compile(r"\bfor the\b", re.I), "for"),
    (re.compile(r"\bof the\b", re.I), "of"),
    (re.compile(r"\bin the\b", re.I), "in"),
    (re.compile(r"\bon the\b", re.I), "on"),
    (re.compile(r"\bat the\b", re.I), "at"),
    (re.compile(r"\bto the\b", re.I), "to"),
    (re.compile(r"\bwith the\b", re.I), "with"),
    (re.compile(r"\bfrom the\b", re.I), "from"),
    (re.compile(r"\bbetween the\b", re.I), "between"),
    (re.compile(r"\busing an?\b", re.I), "using"),
    (re.compile(r"\bbased on an?\b", re.I), "based on"),
)

# Häufige wissenschaftliche Langbegriffe -> gängige Abkürzungen (nur bei Überlänge im Regel-Fallback)
_SCIENTIFIC_COMPACT_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bcarbon dioxide\b", re.I), "CO2"),
    (re.compile(r"\btotal volatile organic compounds\b", re.I), "TVOCs"),
    (re.compile(r"\bvolatile organic compounds\b", re.I), "VOCs"),
    (re.compile(r"\batmospheric pressure\b", re.I), "pressure"),
    (re.compile(r"\bof occupants in indoor environments\b", re.I), "indoors"),
    (re.compile(r"\bin indoor environments\b", re.I), "indoors"),
    (re.compile(r"\bindoor air quality\b", re.I), "IAQ"),
    (re.compile(r"\bmagnetic field landscape\b", re.I), "MFL"),
    (re.compile(r"\bartificial intelligence\b", re.I), "AI"),
    (re.compile(r"\bmachine learning\b", re.I), "ML"),
    (re.compile(r"\bdeep learning\b", re.I), "DL"),
    (re.compile(r"\bmagnetic resonance imaging\b", re.I), "MRI"),
    (re.compile(r"\brandomized controlled trial\b", re.I), "RCT"),
    (re.compile(r"\blarge-scale experiment with\b", re.I), "experiment on"),
)

# Mittlere Nebensätze wie "... by individually set in-plane magnetic domains for ..."
_MIDDLE_CLAUSE_RE = re.compile(
    r"^(.{18,}?)\s+(?:by|via|using|through|with)\s+.{15,}?\s+(for|in|on)\s+(.{12,})$",
    re.I,
)

# Schwache Füll-Adjektive/-Adverbien, die bei Überlänge schrittweise entfernt werden können
_FILLER_MODIFIERS: tuple[str, ...] = (
    "individually", "specifically", "deliberately", "systematically",
    "simultaneously", "artificially", "experimentally", "theoretically",
    "quantitatively", "qualitatively", "comprehensive", "detailed",
    "respectively", "corresponding", "associated", "particular",
    "enhanced", "improved", "efficient", "versatile", "robust",
    "facile", "simple", "novel", "highly", "directly", "rapidly",
    "controlled", "various", "different", "certain",
)

# Wörter, auf denen ein gekürzter Titel nicht enden sollte
_DANGLING_END_WORDS: set[str] = {
    "a", "an", "the", "of", "for", "in", "on", "by", "to", "with", "from",
    "at", "as", "and", "or", "but", "via", "using", "into", "over", "above",
    "under", "between", "through", "during", "within", "without", "towards",
    "toward", "based", "set", "und", "oder", "für", "von", "mit", "zu",
    "der", "die", "das", "ein", "eine", "des", "dem", "den",
}


def clean_raw_title(raw_title: str) -> str:
    """Bereinigt HTML/XML-Tags, Entities, Zeilenumbrüche und überflüssige Zeichen im Titel."""
    if not raw_title:
        return ""
    text = raw_title
    # HTML/XML-Tags (z. B. <i>, <sub>, <mml:...>) entfernen
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    # Zeilenumbrüche, Tabs, geschützte Leerzeichen normalisieren
    text = text.replace("\u00a0", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    # Typografische Anführungszeichen / Gedankenstriche bereinigen
    text = text.replace("\u2013", "-").replace("\u2014", " - ")
    text = re.sub(r"\s+", " ", text).strip()
    # Umgebende Anführungszeichen und abschließenden Punkt entfernen
    text = text.strip('"\' ')
    if text.endswith(".") and not re.search(r"\b[A-Z]\.$", text):
        text = text[:-1].rstrip()
    return text


def _capitalize_first(text: str) -> str:
    if not text:
        return text
    return text[0].upper() + text[1:]


def _word_boundary_trim(text: str, max_length: int) -> str:
    """Kürzt sauber an Wortgrenzen und entfernt hängende Präpositionen/Artikel am Ende."""
    if len(text) <= max_length:
        return text
    cut = text[: max_length + 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    else:
        cut = text[:max_length]

    words = cut.split()
    while len(words) > 2:
        last = words[-1].rstrip(",;:-").lower()
        if last in _DANGLING_END_WORDS:
            words.pop()
        else:
            break
    result = " ".join(words).rstrip(" ,;:-")
    return result or text[:max_length].rstrip(" ,;:-")


def _shorten_title_heuristic(clean: str, max_len: int) -> str:
    """Verbesserter regelbasierter Offline-Fallback ohne KI-Modell."""
    candidate = clean

    # Stufe 1: Frage-Titel mit Nachsatz ("Do X affect Y? Results of Z") -> Hauptfrage isolieren
    if "?" in candidate:
        q_head = candidate.split("?", 1)[0].strip()
        if len(q_head) >= 24:
            candidate = q_head
            if len(candidate) <= max_len:
                return candidate

    # Stufe 2: Doppelpunkt-Untertitel prüfen (z. B. "Haupttitel: Sehr langer Untertitel")
    if ":" in candidate:
        head = candidate.split(":", 1)[0].strip()
        if 20 <= len(head) <= max_len and head.lower() not in _WEAK_COLON_PREFIXES:
            return head

    # Stufe 3: Klammerzusätze entfernen
    no_parens = re.sub(r"\s*[\(\[][^\)\]]{2,}[\)\]]", "", candidate)
    no_parens = re.sub(r"\s+", " ", no_parens).strip()
    if no_parens and len(no_parens) >= 20:
        candidate = no_parens
        if len(candidate) <= max_len:
            return candidate

    # Stufe 4: Umständliche Phrasen verkürzen
    tightened = candidate
    for pattern, repl in _PHRASE_REPLACEMENTS:
        tightened = pattern.sub(repl, tightened)
    tightened = re.sub(r"\s+", " ", tightened).strip()
    if tightened:
        candidate = tightened
        if len(candidate) <= max_len:
            return candidate

    # Stufe 5: Verbose akademische Einleitungen / Fragewörter ("Do ", "A study of ") entfernen
    for pattern in _LEAD_IN_PATTERNS:
        stripped = pattern.sub("", candidate).strip()
        if stripped and len(stripped) >= 20 and stripped != candidate:
            candidate = _capitalize_first(stripped)
            if len(candidate) <= max_len:
                return candidate

    # Stufe 6: Mittleren Methoden-Nebensatz vor Ziel-Klausel ("... by ... for ...") kürzen
    m = _MIDDLE_CLAUSE_RE.match(candidate)
    if m:
        compressed = f"{m.group(1).strip()} {m.group(2).strip()} {m.group(3).strip()}"
        compressed = re.sub(r"\s+", " ", compressed).strip()
        if 24 <= len(compressed) < len(candidate):
            candidate = compressed
            if len(candidate) <= max_len:
                return candidate

    # Stufe 7: Standard-Fachbegriffe abkürzen (z. B. carbon dioxide -> CO2, volatile organic compounds -> VOCs)
    compacted = candidate
    for pattern, repl in _SCIENTIFIC_COMPACT_REPLACEMENTS:
        compacted = pattern.sub(repl, compacted)
    compacted = re.sub(r"\s+", " ", compacted).strip()
    if compacted:
        candidate = _capitalize_first(compacted)
        if len(candidate) <= max_len:
            return candidate

    # Stufe 8: Schwache Füll-Adjektive/-Adverbien schrittweise entfernen
    for word in _FILLER_MODIFIERS:
        if len(candidate) <= max_len:
            break
        updated = re.sub(rf"\b{re.escape(word)}\b\s*", "", candidate, flags=re.I)
        updated = re.sub(r"\s+", " ", updated).strip()
        if updated and len(updated) >= 20 and updated != candidate:
            candidate = _capitalize_first(updated)

    if len(candidate) <= max_len:
        return candidate

    # Stufe 9: Saubere Wortgrenzen-Kürzung als letzter Fallback
    return _word_boundary_trim(candidate, max_len)


def summarize_title_detailed(
    raw_title: str,
    max_length: int = 70,
    *,
    abstract: str = "",
    keywords: list[str] | None = None,
    local_llm_enabled: bool = True,
    local_llm_use_abstract: bool = True,
    local_llm_model_path: str = "",
    always_use_abstract: bool = False,
) -> tuple[str, bool, str]:
    """Kürzt einen langen Titel semantisch oder erzeugt (bei always_use_abstract=True) den Titel direkt aus dem Abstract.

    Gibt (ergebnis_titel, wurde_gekuerzt_oder_zusammengefasst, methode) zurück.
    """
    clean = clean_raw_title(raw_title)
    max_len = max(20, int(max_length))
    has_abstract = bool((abstract or "").strip())

    # Modus: "Always use summary of abstract as title" (ignoriert Länge des Originaltitels)
    if always_use_abstract and local_llm_enabled and has_abstract:
        llm_summary = LocalTitleLLM.summarize_title(
            clean,
            abstract=abstract,
            keywords=keywords,
            max_length=max_len,
            use_abstract=True,
            from_abstract_only=True,
            custom_model_path=local_llm_model_path,
        )
        if llm_summary:
            if len(llm_summary) > max_len:
                llm_summary = _word_boundary_trim(llm_summary, max_len)
            return llm_summary, True, f"{MODEL_SHORT_NAME} (Abstract)"

    if not clean:
        return "", False, ""

    if len(clean) <= max_len:
        return clean, False, ""

    # 1. Integriertes lokales Sprachmodell (Qwen3.5-2B GGUF)
    if local_llm_enabled:
        llm_summary = LocalTitleLLM.summarize_title(
            clean,
            abstract=abstract,
            keywords=keywords,
            max_length=max_len,
            use_abstract=local_llm_use_abstract,
            custom_model_path=local_llm_model_path,
        )
        if llm_summary:
            if len(llm_summary) > max_len:
                llm_summary = _word_boundary_trim(llm_summary, max_len)
            return llm_summary, True, f"{MODEL_SHORT_NAME} (Lokal)"

    # 2. Verbesserter regelbasierter Offline-Fallback
    return _shorten_title_heuristic(clean, max_len), True, "Regeln (Offline)"


def shorten_title(
    raw_title: str,
    max_length: int = 70,
    *,
    abstract: str = "",
    keywords: list[str] | None = None,
    local_llm_enabled: bool = False,
    local_llm_use_abstract: bool = True,
    local_llm_model_path: str = "",
) -> tuple[str, bool]:
    """Kompakte Wrapper-Funktion: gibt (ergebnis_titel, wurde_gekuerzt) zurück."""
    short, was_shortened, _ = summarize_title_detailed(
        raw_title,
        max_length=max_length,
        abstract=abstract,
        keywords=keywords,
        local_llm_enabled=local_llm_enabled,
        local_llm_use_abstract=local_llm_use_abstract,
        local_llm_model_path=local_llm_model_path,
    )
    return short, was_shortened
