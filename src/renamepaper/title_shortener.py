"""Titelbereinigung, integrierte lokale KI-Zusammenfassung (Qwen2.5-3B) und verbesserter Regel-Fallback."""

from __future__ import annotations

import html
import re

from .local_llm import (
    DEFAULT_MODEL_KEY,
    LocalTitleLLM,
    _detect_incomplete_ending,
    compute_soft_title_limit,
    get_default_model_path,
    infer_model_short_name,
    normalize_model_key,
)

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

# Nicht-destruktive Mittel-Kompressionen (streicht Füllwörter IN DER MITTE statt das End-Substantiv zu kappen!)
_MID_FILLER_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?:characteri[sz]ation|investigation|determination|evaluation|measurements?)\s+of\s+", re.I), ""),
    (re.compile(r"\bon\s+the\s+origin\s+of\s+", re.I), ""),
    (re.compile(r"(?<=\s)characteri[sz]ation\s+of\b", re.I), "of"),
    (re.compile(r"(?<=\s)investigation\s+of\b", re.I), "of"),
    (re.compile(r"(?<=\s)determination\s+of\b", re.I), "of"),
    (re.compile(r"(?<=\s)evaluation\s+of\b", re.I), "of"),
    (re.compile(r"(?<=\s)measurements?\s+of\b", re.I), "of"),
    (re.compile(r"\bmeasurements?\s+and\b", re.I), "and"),
    (re.compile(r"\bmodifications?\s+in\b", re.I), "in"),
    (re.compile(r"\ba\s+novel\s+", re.I), ""),
    (re.compile(r"\bindividual\s+", re.I), ""),
    (re.compile(r"\bprototype\s+", re.I), ""),
    (re.compile(r"\bcontinuous\s+", re.I), ""),
    (re.compile(r"\bcontrolled\s+", re.I), ""),
)

# Schwache Füll-Adjektive/-Adverbien, die bei Überlänge schrittweise entfernt werden können
_FILLER_MODIFIERS: tuple[str, ...] = (
    "individually", "specifically", "deliberately", "systematically",
    "simultaneously", "artificially", "experimentally", "theoretically",
    "quantitatively", "qualitatively", "comprehensive", "detailed",
    "respectively", "corresponding", "associated", "particular",
    "enhanced", "improved", "efficient", "versatile", "robust",
    "facile", "simple", "novel", "highly", "directly", "rapidly",
    "controlled", "various", "different", "certain", "individual",
    "topographic", "ebenen", "zwei",
)

# Wörter, auf denen ein gekürzter Titel nicht enden sollte (EN + DE Präpositionen, Artikel & hängende Adjektive)
_DANGLING_END_WORDS: set[str] = {
    "a", "an", "the", "of", "for", "in", "on", "by", "to", "with", "from",
    "at", "as", "and", "or", "but", "via", "using", "into", "over", "above",
    "under", "between", "through", "during", "within", "without", "towards",
    "toward", "based", "set", "und", "oder", "für", "von", "mit", "zu",
    "zum", "zur", "bei", "aus", "durch", "über", "unter", "zwischen", "gegen",
    "auf", "an", "ohne", "um",
    "der", "die", "das", "ein", "eine", "einer", "eines", "des", "dem", "den",
    "superparamagnetic", "polycrystalline", "magnetic", "hemispherical", "in-plane",
    "out-of-plane", "dynamic", "biological", "single", "static", "concentric",
    "elliptical", "microfluid", "microfluidic", "non-ionic", "primary", "immune",
    "double", "traveling", "travelling", "individual", "continuous", "artificial",
    "perpendicular", "exchange-bias", "controlled", "induced", "driven",
    "topographic", "patterned", "exchange", "magnetically",
    "parallelen", "ebenen", "magnetischen", "magnetischer", "magnetische", "starrer", "zäher",
}


def clean_raw_title(raw_title: str) -> str:
    """Bereinigt HTML/XML-Tags, Entities, Zeilenumbrüche und überflüssige Zeichen im Titel."""
    if not raw_title:
        return ""
    text = raw_title
    # HTML/XML-Tags (z. B. <i>, <sub>, <mml:...>) entfernen und Entities (auch doppelt kodiertes &amp;amp;) dekodieren
    text = re.sub(r"<[^>]+>", "", text)
    for _ in range(2):
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        text = unescaped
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


def _strip_incomplete_tail(text: str, original_title: str = "") -> str:
    """Entfernt hängende Präpositionen/Adjektive am Ende, auch wenn der Text bereits im Zeichenlimit liegt."""
    words = text.split()
    ref = original_title or text
    while len(words) > 3:
        last = words[-1].rstrip(",;:-").lower()
        cur_str = " ".join(words)
        if last in _DANGLING_END_WORDS or (len(cur_str) >= 28 and _detect_incomplete_ending(cur_str, ref) is not None):
            words.pop()
        else:
            break
    while len(words) > 2:
        last = words[-1].rstrip(",;:-").lower()
        if last in _DANGLING_END_WORDS:
            words.pop()
        else:
            break
    return " ".join(words).rstrip(" ,;:-") or text.rstrip(" ,;:-")


def _word_boundary_trim(text: str, max_length: int, *, original_title: str = "") -> str:
    """Kürzt sauber an Wortgrenzen und entfernt hängende Präpositionen, Artikel und abgebrochene Nominalphrasen."""
    if len(text) <= max_length:
        return text
    cut = text[: max_length + 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    else:
        cut = text[:max_length]
    result = _strip_incomplete_tail(cut, original_title=original_title or text)
    if len(result) < max_length * 0.4:
        # Zu viel zurückgezogen ("Über die von der ..." -> "Über die"): nur Artikel und Präpositionen am Ende entfernen
        words = cut.split()
        while len(words) > 2 and words[-1].rstrip(",;:-").lower() in _DANGLING_END_WORDS:
            words.pop()
        result = " ".join(words).rstrip(" ,;:-")
    return result or text[:max_length].rstrip(" ,;:-")


def _compress_middle_non_destructive(text: str, max_len: int) -> str:
    """Verkürzt gezielt Füllwörter IN DER MITTE eines Titels, ohne jemals das End-Substantiv abzuschneiden."""
    candidate = text
    if len(candidate) <= max_len:
        return candidate
    for pattern, repl in _MID_FILLER_REPLACEMENTS:
        updated = pattern.sub(repl, candidate)
        updated = re.sub(r"\bof\s+of\b", "of", updated, flags=re.I)
        updated = re.sub(r"\s+", " ", updated).strip()
        if updated and len(updated) >= 20 and updated != candidate:
            candidate = _capitalize_first(updated)
            if len(candidate) <= max_len:
                return candidate
    for pattern, repl in _PHRASE_REPLACEMENTS:
        updated = pattern.sub(repl, candidate)
        updated = re.sub(r"\s+", " ", updated).strip()
        if updated and len(updated) >= 20 and updated != candidate:
            candidate = _capitalize_first(updated)
            if len(candidate) <= max_len:
                return candidate
    return candidate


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

    # Stufe 5b: Füll-Phrasen in der Mitte kürzen (z. B. "characterization of" -> "of"), End-Substantiv erhalten!
    mid_comp = _compress_middle_non_destructive(candidate, max_len)
    if mid_comp != candidate:
        candidate = mid_comp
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

    # Stufe 9: Saubere Wortgrenzen-Kürzung als letzter Fallback (zieht abgebrochene End-Phrasen zurück)
    return _word_boundary_trim(candidate, max_len, original_title=clean)


def _finalize_llm_title(llm_summary: str, original_title: str, max_len: int) -> str:
    """Wendet das weiche Limit auf LLM-Titel an: Mittel-Kompression ja, blindes End-Abhacken nein!"""
    soft_cap = compute_soft_title_limit(max_len)
    if len(llm_summary) <= max_len:
        if _detect_incomplete_ending(llm_summary, original_title):
            return _strip_incomplete_tail(llm_summary, original_title)
        return llm_summary

    # Zuerst versuchen, durch reine Mittel-Kompression (ohne das End-Nomen anzufassen!) unter max_len zu kommen
    compressed = _compress_middle_non_destructive(llm_summary, max_len)
    if len(compressed) <= max_len and not _detect_incomplete_ending(compressed, original_title):
        return compressed

    # Weiches Limit: Ein vollständiger, sinnvoller Titel bis soft_cap (+~22 %) wird NICHT abgehackt!
    best = compressed if (len(compressed) < len(llm_summary) and not _detect_incomplete_ending(compressed, original_title)) else llm_summary
    if len(best) <= soft_cap:
        if _detect_incomplete_ending(best, original_title):
            return _strip_incomplete_tail(best, original_title)
        return best

    # Erst oberhalb der weichen Obergrenze greift die mehrstufige Heuristik (ebenfalls mit soft_cap!)
    result = _shorten_title_heuristic(best, soft_cap)
    if _detect_incomplete_ending(result, original_title):
        return _strip_incomplete_tail(result, original_title)
    return result


def summarize_title_detailed(
    raw_title: str,
    max_length: int = 70,
    *,
    abstract: str = "",
    keywords: list[str] | None = None,
    local_llm_enabled: bool = True,
    local_llm_use_abstract: bool = True,
    local_llm_model_path: str = "",
    local_llm_model: str = DEFAULT_MODEL_KEY,
    always_use_abstract: bool = False,
) -> tuple[str, bool, str]:
    """Kürzt einen langen Titel semantisch (weiches Limit) oder erzeugt ihn direkt aus dem Abstract.

    Gibt (ergebnis_titel, wurde_gekuerzt_oder_zusammengefasst, methode) zurück.
    """
    clean = clean_raw_title(raw_title)
    max_len = max(20, int(max_length))
    has_abstract = bool((abstract or "").strip())
    effective_model_path = (
        local_llm_model_path
        if (local_llm_model_path and local_llm_model_path.strip())
        else (
            str(get_default_model_path(local_llm_model))
            if normalize_model_key(local_llm_model) != DEFAULT_MODEL_KEY
            else ""
        )
    )
    model_label = infer_model_short_name(local_llm_model_path, local_llm_model)

    # Modus: "Always use summary of abstract as title" (ignoriert Länge des Originaltitels)
    if always_use_abstract and local_llm_enabled and has_abstract:
        llm_summary = LocalTitleLLM.summarize_title(
            clean,
            abstract=abstract,
            keywords=keywords,
            max_length=max_len,
            use_abstract=True,
            from_abstract_only=True,
            custom_model_path=effective_model_path,
        )
        if llm_summary:
            llm_summary = _finalize_llm_title(llm_summary, "", max_len)
            return llm_summary, True, f"{model_label} (Abstract)"

    if not clean:
        return "", False, ""

    if len(clean) <= max_len:
        return clean, False, ""

    # 1. Integriertes lokales Sprachmodell (GGUF) mit weichem Limit
    if local_llm_enabled:
        llm_summary = LocalTitleLLM.summarize_title(
            clean,
            abstract=abstract,
            keywords=keywords,
            max_length=max_len,
            use_abstract=local_llm_use_abstract,
            custom_model_path=effective_model_path,
        )
        if llm_summary:
            llm_summary = _finalize_llm_title(llm_summary, clean, max_len)
            return llm_summary, True, f"{model_label} (Lokal)"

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
    local_llm_model: str = DEFAULT_MODEL_KEY,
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
        local_llm_model=local_llm_model,
    )
    return short, was_shortened
