"""Zweisprachige UI-Übersetzungen (Deutsch / Englisch) und kompakte Vektor-Flaggen für RenamePaper."""

from __future__ import annotations

from PySide6.QtCore import QLineF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

from .models import DocumentType, PaperMetadata, RenameStatus

TRANSLATIONS: dict[str, dict[str, str]] = {
    "de": {
        "window_title": "ReNamePaper – PDF Umbenennen",
        "online_doi": "Online DOI / ISBN",
        "online_doi_tip": (
            "Fragt erkannte DOIs (Crossref), arXiv-IDs (arXiv API) und Buch-ISBNs (DNB, Open Library, zuletzt Crossref) online ab. "
            "Deaktivieren für reinen Offline-Betrieb."
        ),
        "lang_btn_tip": "Sprache: Deutsch (klicken für Englisch)",
        "always_on_top": "Im Vordergrund",
        "settings_btn": "Einstellungen",
        "llm_off": "KI: Aus",
        "llm_off_tip": "Lokale KI-Zusammenfassung ist deaktiviert (Regel-Fallback aktiv).",
        "llm_ready": "● {model}",
        "llm_ready_tip": "Lokales KI-Modell {display}{abs_hint} bereit (Titel > {max_len} Zeichen).",
        "llm_missing": "○ KI-Modell fehlt",
        "llm_missing_tip": (
            "{display} ist noch nicht heruntergeladen (aktuell aktiver Regel-Fallback). "
            "Klicken zum Herunterladen in den Einstellungen."
        ),
        "llm_checking": "○ KI wird geprüft",
        "llm_checking_tip": "Es wird geprüft, ob die KI auf diesem Rechner startet.",
        "instance_no_answer_body": (
            "ReNamePaper läuft bereits, das offene Fenster antwortet aber nicht. "
            "Die Dateien wurden möglicherweise nicht übernommen.\n\n"
            "Warte einen Moment und versuche es erneut. Hilft das nicht, beende ReNamePaper und starte es neu."
        ),
        "drop_title": "PDF-Paper oder Bücher hier ablegen",
        "drop_sub": "Einzelne Dateien, mehrere PDFs oder Ordner — oder klicken zum Auswählen",
        "lock_banner": (
            "{count} PDF-Datei(en) sind noch geöffnet. Bitte im PDF-Reader schließen – "
            "der neue Name wird danach automatisch übertragen."
        ),
        "check_now": "Jetzt prüfen",
        "preview_heading": "Vorschau",
        "preview_tip": "Rechtsklick oder Doppelklick zum Bearbeiten",
        "col_status": "Status",
        "col_original": "Aktueller Dateiname",
        "col_target": "Neuer Dateiname",
        "col_info": "Quelle / Hinweis",
        "no_files": "Keine Dateien geladen",
        "sum_files": "{n} Datei(en)",
        "sum_analyzing": "{n} analysiert…",
        "sum_warnings": "{n} Warnung(en)",
        "sum_locked": "{n} gesperrt",
        "sum_done": "{n} erledigt",
        "clear_done": "Erledigte entfernen",
        "clear_all": "Liste leeren",
        "undo": "Rückgängig",
        "accept_all": "Alle umbenennen",
        "accept_all_n": "Alle umbenennen ({n})",
        "accept_ready_n": "Bereite umbenennen ({n})",
        "select_pdfs_title": "PDF-Dateien auswählen",
        "pdf_filter": "PDF-Dateien (*.pdf)",
        "analyzing_msg": "Analysiere PDF…",
        "updating_preview_msg": "Aktualisiere Vorschau…",
        "ai_queued_msg": "In KI-Warteschlange (Vorschau bereit)…",
        "low_ram_fallback_tag": "Regel-Fallback · wenig RAM",
        "sched_progress": "Analysiere {done} / {total}",
        "sched_ai_queue": "KI-Warteschlange: {n}",
        "sched_paused": "Pausiert ({done} / {total})",
        "sched_mode_fast": "CPU {cpu:.0f}% · {ram:.1f} GB RAM frei (Schnell)",
        "sched_mode_balanced": "CPU {cpu:.0f}% · {ram:.1f} GB RAM frei (Ausgewogen)",
        "sched_mode_throttled": "CPU {cpu:.0f}% – gedrosselt ({ram:.1f} GB RAM frei)",
        "sched_mode_low_ram": "Wenig RAM ({ram:.1f} GB frei) – KI wartet",
        "sched_mode_low_ram_no_ai": "Wenig RAM ({ram:.1f} GB frei)",
        "low_ram_rules_body": (
            "Für die KI ist zu wenig Arbeitsspeicher frei ({free:.1f} GB, nötig sind {needed:.1f} GB). "
            "Der Titel wurde deshalb nach festen Regeln gekürzt."
        ),
        "btn_pause": "Pause",
        "btn_resume": "Fortsetzen",
        "btn_cancel_analysis": "Abbrechen",
        "subfolder_title": "Unterordner gefunden",
        "subfolder_body_both": (
            "Im abgelegten Ordner wurden {top} PDF-Datei(en) direkt und "
            "{sub} weitere PDF-Datei(en) in {dirs} Unterordner(n) gefunden.\n\n"
            "Sollen die Unterordner mit geladen werden?"
        ),
        "subfolder_body_only": (
            "Im abgelegten Ordner wurden {sub} PDF-Datei(en) in {dirs} Unterordner(n) gefunden.\n\n"
            "Sollen alle {sub} PDF-Dateien geladen werden?"
        ),
        "subfolder_btn_all": "Mit Unterordnern ({n})",
        "subfolder_btn_top": "Nur oberste Ebene ({n})",
        "subfolder_btn_load_sub": "Alle {n} PDFs laden",
        "no_meta_msg": "Keine Metadaten erkannt – bitte manuell bearbeiten",
        "no_text_layer_msg": "Gescannte PDF ohne Textlayer (OCR erforderlich) – bitte manuell bearbeiten",
        "no_text_layer_warn": "Kein Textlayer (OCR nötig)",
        "online_match_unsure": "DOI/arXiv-ID gehört evtl. zu einer anderen Arbeit, Angaben bitte prüfen",
        "online_failed_hint": "Online-Abfrage fehlgeschlagen, Angaben nur aus der PDF („Erneut analysieren“ versucht es noch einmal)",
        "ai_failed_hint": "KI ausgefallen, Name nur nach festen Regeln erstellt (Ursache im Protokoll)",
        "ai_token_limit_shortened": "KI-Token-Limit erreicht: nur ein Teil des PDF-Texts ausgewertet",
        "ai_token_limit_failed": "KI-Token-Limit erreicht: KI-Ergebnis fehlt oder ist unvollständig, Name bitte prüfen",
        "already_matching": "{source} · Name bereits passend",
        "book_badge": "Buch",
        "doc_badge": "Dokument",
        "si_badge": "SI",
        "si_unpaired_warn": "Hauptpaper nicht gefunden",
        "si_paired_with": "Verknüpft mit: {name}",
        "title_short_tag": "Titel ({via}: {full}→{short})",
        "title_abstract_tag": "Titel aus Abstract (KI)",
        "via_ai": "KI",
        "via_rules": "Regeln",
        "warn_ignored_tag": "Warnung ignoriert",
        "ready_msg": "Bereit",
        "renamed_msg": "Umbenannt",
        "renamed_auto_msg": "Nachträglich umbenannt",
        "config_damaged_title": "Einstellungsdatei beschädigt",
        "config_damaged_body": (
            "Diese Dateien waren nicht lesbar. ReNamePaper hat sie gesichert und startet mit Standardwerten:\n\n"
            "{names}\n\nOrdner: {folder}"
        ),
        "pending_unreachable_msg": "Ordner nicht erreichbar – wird umbenannt, sobald das Laufwerk wieder verbunden ist",
        "restored_pending_msg": "Aus voriger Sitzung vorgemerkt – warte auf Schließen…",
        "missing_prefix": "Fehlt: {fields}",
        "tip_new_name": "Neuer Name: {name}",
        "tip_full_title": "Voller Titel: {title}",
        "ctx_edit": "Bearbeiten…",
        "ctx_rename_one": "Nur diese Datei umbenennen",
        "ctx_rename_selected": "Ausgewählte umbenennen ({n})",
        "ctx_check_selected": "Ausgewählte anhaken ({n})",
        "ctx_uncheck_selected": "Ausgewählte abhaken ({n})",
        "ctx_ignore_warn": "Warnung ignorieren",
        "ctx_ignore_warn_n": "Warnungen ignorieren ({n})",
        "ctx_retry_lock": "Umbenennen jetzt erneut versuchen",
        "ctx_cancel_wait": "Warten auf Schließen abbrechen",
        "ctx_as_paper": "Als Paper behandeln",
        "ctx_as_paper_n": "Als Paper behandeln ({n})",
        "ctx_as_book": "Als Buch behandeln",
        "ctx_as_book_n": "Als Buch behandeln ({n})",
        "ctx_as_document": "Als Dokument behandeln",
        "ctx_as_document_n": "Als Dokument behandeln ({n})",
        "ctx_mark_si": "Als Supplemental Info (SI) markieren",
        "ctx_unmark_si": "Nicht als Supplemental Info markieren",
        "ctx_link_main": "Mit Hauptpaper verknüpfen…",
        "ctx_link_main_pick": "PDF-Datei auswählen…",
        "link_main_dialog_title": "Zugehöriges Hauptpaper auswählen",
        "link_main_running_msg": "Lese Hauptpaper…",
        "link_main_failed": "Das Hauptpaper konnte nicht gelesen werden (beschädigt oder verschlüsselt):\n{name}",
        "scan_running": "Ordner wird durchsucht…",
        "scan_no_pdfs": "Keine PDF-Dateien im Ordner gefunden",
        "edit_shorten_running": "Kürze Titel…",
        "link_main_self_warn": "Eine Datei kann nicht mit sich selbst verknüpft werden.",
        "ctx_reanalyze": "Erneut analysieren",
        "ctx_reanalyze_n": "Erneut analysieren ({n})",
        "ctx_open_pdf": "PDF öffnen",
        "ctx_reveal_win": "Im Explorer anzeigen",
        "ctx_reveal_mac": "Im Finder anzeigen",
        "ctx_reveal_unix": "Im Dateimanager anzeigen",
        "ctx_remove": "Aus Liste entfernen",
        "ctx_remove_n": "Aus Liste entfernen ({n})",
        "ctx_delete_disk": "Vom Datenträger löschen…",
        "ctx_delete_disk_n": "Vom Datenträger löschen ({n})…",
        "del_disk_title": "Vom Datenträger löschen",
        "del_disk_text_one": "Möchtest du diese PDF-Datei wirklich vom Datenträger löschen?",
        "del_disk_text_many": "Möchtest du diese {n} PDF-Dateien wirklich vom Datenträger löschen?",
        "del_disk_body": (
            "{files}\n\n"
            "Die Datei(en) werden in den Papierkorb verschoben und aus der Liste entfernt. "
            "Rückgängig in ReNamePaper ist danach nicht möglich."
        ),
        "del_disk_confirm_btn": "Vom Datenträger löschen",
        "del_perm_title": "Endgültig löschen?",
        "del_perm_text_one": "Der Papierkorb hat diese Datei nicht angenommen. Soll sie endgültig gelöscht werden?",
        "del_perm_text_many": "Der Papierkorb hat {n} Dateien nicht angenommen. Sollen sie endgültig gelöscht werden?",
        "del_perm_body": (
            "{files}\n\nDas passiert zum Beispiel auf Netz- und Cloud-Laufwerken. "
            "Endgültig gelöschte Dateien lassen sich nicht wiederherstellen."
        ),
        "del_perm_confirm_btn": "Endgültig löschen",
        "del_err_not_pdf": "Das ist keine reguläre PDF-Datei.",
        "del_err_denied": "Keine Berechtigung, oder die Datei ist noch geöffnet.",
        "save_err_title": "Speichern nicht möglich",
        "save_err_body": (
            "Einstellungen und Warteschlange lassen sich zurzeit nicht speichern. "
            "Du kannst weiterarbeiten, die Änderungen gehen aber beim Beenden verloren.\n\n{reason}\n\nOrdner: {folder}"
        ),
        "analysis_failed": "Analyse fehlgeschlagen: {reason}",
        "del_disk_err_title": "Löschen fehlgeschlagen",
        "del_disk_err_body": (
            "Folgende Datei(en) konnten nicht gelöscht werden (ggf. noch im PDF-Reader geöffnet):\n\n{failed}"
        ),
        "already_renamed_title": "Bereits umbenannt",
        "already_renamed_body": "Diese Datei wurde bereits umbenannt in:\n{name}",
        "file_missing_title": "Datei fehlt",
        "file_missing_body": "Die Datei existiert nicht mehr:\n{path}",
        "no_opener_title": "Kein PDF-Starter gefunden",
        "no_opener_body": "Bitte installiere 'xdg-utils' (xdg-open), um PDFs direkt zu öffnen.",
        "warn_dialog_title": "Fehlende Angaben erkannt",
        "warn_dialog_text": "Bei {n} Datei(en) konnten nicht alle Angaben automatisch erkannt werden.",
        "warn_dialog_more": "… und {n} weitere",
        "warn_dialog_info": (
            "{lines}\n\n"
            "Möchtest du die fehlenden Angaben ignorieren und trotzdem umbenennen, "
            "oder erst per Rechtsklick/Doppelklick nachtragen?"
        ),
        "warn_dialog_ignore_btn": "Ignorieren && umbenennen",
        "warn_dialog_cancel_btn": "Abbrechen (erst bearbeiten)",
        "invalid_target_msg": "Kein gültiger Zielname vorhanden – bitte bearbeiten.",
        "collision_title": "Dateiname existiert bereits",
        "collision_body": (
            "Im Ordner existiert bereits eine Datei mit dem Namen:\n{name}\n\n"
            "Soll stattdessen automatisch umbenannt werden in:\n{unique}?"
        ),
        "collision_apply_all": "Für alle anwenden",
        "locked_dialog_title": "PDF ist noch geöffnet",
        "locked_dialog_body": (
            "Folgende PDF-Datei(en) sind derzeit geöffnet und können noch nicht umbenannt werden:\n\n"
            "{names}\n\n"
            "Bitte schließe die PDF-Datei(en). ReNamePaper überwacht sie automatisch im Hintergrund "
            "und überträgt den neuen Namen sofort nach dem Schließen."
        ),
        "undo_partial_title": "Rückgängig teilweise fehlgeschlagen",
        "undo_partial_body": (
            "{ok} Datei(en) wiederhergestellt, aber folgende konnten nicht zurückbenannt werden:\n\n{failed}"
        ),
        "clear_locked_title": "Wartende Umbenennungen vorhanden",
        "clear_locked_body": "Es warten noch {n} geöffnete PDF(s) auf Umbenennung. Liste trotzdem leeren?",
        "close_locked_title": "Geöffnete PDFs warten auf Umbenennung",
        "close_locked_body": (
            "Es warten noch {n} geöffnete PDF-Datei(en) darauf, geschlossen zu werden.\n\n"
            "Die Warteschlange bleibt gespeichert und wird beim nächsten Start automatisch fortgesetzt.\n"
            "Möchtest du ReNamePaper trotzdem jetzt schließen?"
        ),
        # Edit dialog
        "edit_title": "Metadaten bearbeiten",
        "edit_orig_file": "<b>Originaldatei:</b> {name}",
        "edit_source": "Quelle: {src}",
        "edit_pages_count": "{n} Seiten",
        "edit_shortener": "Titelkürzer: {by}",
        "edit_abstract_found": "Abstract erkannt",
        "edit_warn_banner": (
            "{warn} — Fehlende Felder sind markiert. "
            "Du kannst sie nachtragen oder leer lassen (ignorieren)."
        ),
        "edit_warn_banner_ai": "{warn} — Mit „Übernehmen“ bestätigst du die Angaben.",
        "edit_doc_type": "Dokumenttyp:",
        "edit_type_paper": "Paper (Jahr-Autor-Journal-Volume-Pages-Titel)",
        "edit_type_book": "Buch (Jahr-Autor-Titel-Auflage)",
        "edit_type_document": "Dokument (Datum-Zusammenfassung)",
        "edit_is_si": "Supplemental Info (SI-Suffix anhängen)",
        "edit_year": "Jahr:",
        "edit_year_ph": "z. B. 2015",
        "edit_date_opt": "Datum (optional):",
        "edit_date_ph": "z. B. 2026_12 oder 2024 (leer lassen falls unnötig)",
        "edit_author_paper": "Erstautor:",
        "edit_author_book": "Autor(en):",
        "edit_author_ph": "Nachname des Erstautors, z. B. Ahrend oder Bergmann-Schaefer",
        "edit_journal": "Journal (Abk.):",
        "edit_journal_ph": "z. B. J. Magn. Magn. Mater. oder J. Colloid Interface Sci.",
        "edit_journal_detected": "Erkanntes Journal: {name}",
        "edit_remember_journal": "In Journal-Liste speichern && auf alle geladenen Paper anwenden",
        "edit_volume": "Volume:",
        "edit_volume_ph": "z. B. 381",
        "edit_pages": "Seiten / Artikel-ID:",
        "edit_pages_ph": "z. B. 292-296 oder 153504",
        "edit_edition": "Auflage:",
        "edit_edition_ph": "z. B. Auf.2 oder 2 (leer lassen bei 1. Auflage)",
        "edit_title_lbl": "Titel:",
        "edit_title_ph": "Titel oder Kurzfassung für den Dateinamen",
        "edit_title_doc_lbl": "Zusammenfassung:",
        "edit_title_doc_ph": "z. B. Rechnung-Röstmarket oder Anleitung-Kaffeemaschine",
        "edit_title_len": "{cur} / {max} Zeichen",
        "edit_use_full": "Vollen Titel übernehmen",
        "edit_ai_shorten": "Per KI kürzen (≤{max})",
        "edit_rule_shorten": "Auf ≤{max} Z. kürzen",
        "edit_full_title": "Vollständiger Titel: {title}",
        "edit_direct_override": "Dateinamen direkt frei bearbeiten (überschreibt Einzelfelder)",
        "edit_preview_lbl": "Vorschau des neuen Dateinamens:",
        "edit_preview_empty": "(Bitte mindestens ein Feld ausfüllen)",
        "edit_ignore_warn": "Warnung für fehlende Felder ignorieren",
        "btn_cancel": "Abbrechen",
        "btn_open_log": "Protokoll öffnen",
        "btn_open_log_tip": "Ordner mit den Fehlerprotokollen anzeigen (enthalten keinen PDF-Text)",
        "btn_apply": "Übernehmen",
        "btn_save": "Speichern",
        # Settings dialog
        "settings_title": "Einstellungen – ReNamePaper",
        "tab_general": "Allgemein",
        "tab_formatting": "Formatierung",
        "tab_journals": "Journal-Abkürzungen",
        "grp_appearance": "Erscheinungsbild",
        "set_theme": "Farbschema:",
        "theme_light": "Hell (Light)",
        "theme_dark": "Dunkel (Dark)",
        "theme_system": "System (Automatisch)",
        "grp_extraction": "Metadaten-Extraktion",
        "set_online_cb": "Online DOI-, arXiv- && ISBN-Abfrage aktivieren (Crossref, arXiv, DNB, Open Library)",
        "set_online_hint": (
            "Es werden ausschließlich erkannte DOI-, arXiv- oder ISBN-Nummern abgefragt – "
            "niemals die PDF-Datei. Ohne ID oder ohne Internet greifen Offline-Parser und lokale KI."
        ),
        "grp_structure": "Felder und Reihenfolge",
        "set_field_order": "Reihenfolge:",
        "set_field_order_hint": "Kacheln ziehen: auf eine Kachel = Plätze tauschen · dazwischen = einfügen",
        "set_field_order_empty": "Keine Felder ausgewählt",
        "set_paper_fields": "Paper-Felder:",
        "fld_year": "Jahr",
        "fld_author": "Autor",
        "fld_journal": "Journal",
        "fld_volume": "Volume",
        "fld_pages": "Seiten",
        "fld_title": "Titel",
        "set_separator": "Trennzeichen:",
        "sep_dash": "Bindestrich ( - )",
        "sep_underscore": "Unterstrich ( _ )",
        "sep_space": "Leerzeichen",
        "sep_spaced_dash": "Bindestrich mit Leerzeichen ( - )",
        "grp_details": "Details",
        "set_pages_format": "Seitenzahlen:",
        "pages_full": "Vollständig (z. B. 16525-16528)",
        "pages_first": "Nur Startseite (z. B. 16525)",
        "set_max_title": "Titel kürzen ab:",
        "set_max_title_tip": (
            "Weicher Richtwert: Titel über dieser Länge werden sinngemäß gekürzt. "
            "Einige Zeichen mehr sind erlaubt, damit das letzte Substantiv nie abgeschnitten wird."
        ),
        "set_chars_suffix": " Zeichen",
        "set_always_abstract_title": "Immer Abstract-Zusammenfassung als Titel",
        "set_always_abstract_title_tip": (
            "Ignoriert die Länge des Originaltitels und erzeugt den Dateinamen-Titel immer "
            "per lokalem KI-Modell aus dem Abstract (falls vorhanden; sonst normaler Titel)."
        ),
        "set_edition_format": "Buch-Auflage:",
        "set_edition_de": "DE:",
        "set_edition_en": "EN:",
        "set_edition_auto_hint": "(Sprache automatisch)",
        "set_edition_auto_tip": (
            "Die Sprache des Buches wird automatisch erkannt und das passende Kürzel "
            "(Deutsch oder Englisch) verwendet."
        ),
        "ed_auf": "Auf.2",
        "ed_aufl": "Aufl.2",
        "ed_ed": "Ed.2",
        "ed_omit": "Weglassen",
        "set_si_suffix": "Supplemental Info:",
        "set_si_suffix_tip": (
            "Suffix am Dateinamen-Ende für Supplemental Info / ESI "
            "(frei anpassbar, Standard: _SI)."
        ),
        "set_underscores": "Unterstriche (_) statt Leerzeichen in Titel und Journal",
        "set_strip_dots": "Punkte in Journal-Abkürzungen entfernen (z. B. J Appl Phys)",
        "grp_preview": "Live-Vorschau",
        "prev_paper": "Paper:",
        "prev_si": "SI:",
        "prev_book": "Buch (DE):",
        "prev_book_en": "Buch (EN):",
        "btn_reset_format": "Standard wiederherstellen",
        "set_confirm_warn": "Vor Umbenennen nachfragen, falls Angaben fehlen",
        "grp_llm": "Lokales KI-Modell ({model})",
        "set_llm_model": "Modell:",
        "llm_model_gemma": "Gemma 4 E2B (Standard · ~3,1 GB · schnell, braucht ~3 GB freien RAM)",
        "llm_model_4b": "Qwen3.5-4B (Optional · ~2,7 GB · präziser, braucht ~4 GB freien RAM)",
        "set_llm_4b_ram_notice": (
            "Hinweis: Qwen3.5-4B braucht ~4 GB freien RAM (statt ~3 GB bei Gemma 4 E2B) und arbeitet "
            "auf CPU deutlich langsamer — liefert dafür präzisere Titel- und Abstract-Zusammenfassungen. "
            "Nach 60 s Leerlauf wird das Modell automatisch aus dem RAM entladen."
        ),
        "set_llm_enable": "Lange Titel lokal mit {model} zusammenfassen (ohne Ollama)",
        "set_llm_abstract": "Abstract und Keywords aus der PDF für bessere Zusammenfassungen einbeziehen",
        "set_llm_extract": "Fehlende Metadaten per KI auslesen (falls keine DOI gefunden oder bei Büchern)",
        "set_llm_general_docs": "Sonstige PDFs (Rechnungen, Steuer, Anleitungen …) per KI grob benennen",
        "set_llm_sources": (
            'Quellen: <a style="color:{link_color};" href="https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF">'
            "Gemma 4 E2B</a> · "
            '<a style="color:{link_color};" href="https://huggingface.co/unsloth/Qwen3.5-4B-GGUF">'
            "Qwen3.5-4B</a> (Hugging Face, Apache-2.0) · "
            '<a style="color:{link_color};" href="https://github.com/ggml-org/llama.cpp/releases">'
            "llama.cpp (GitHub, MIT)</a>"
        ),
        "set_model_ready": "Status: Bereit ({gb:.2f} GB) — {path}",
        "set_model_ready_btn": "Modell && Engine installiert",
        "set_engine_missing": "Status: Modell vorhanden, llama.cpp-Engine (~25 MB) fehlt noch.",
        "set_engine_dl_btn": "KI-Engine laden (~25 MB)",
        "set_model_missing": (
            "Status: Nicht heruntergeladen (aktuell aktiver Offline-Regelkürzer).\n"
            "Zielpfad: {path}"
        ),
        "set_model_dl_btn": "KI-Engine && Modell laden ({size})",
        "set_pick_gguf": "GGUF wählen…",
        "set_delete_model": "Modell löschen",
        "set_connecting": "Verbinde mit Hugging Face…",
        "set_cancelling": "Breche Download ab…",
        "set_dl_waiting": "Warte, bis der vorherige Download beendet ist…",
        "set_dl_engine_pct": "Lade KI-Engine (llama.cpp)… {dl:.0f} / {tot:.0f} MB ({pct} %)",
        "set_dl_engine_mb": "Lade KI-Engine… {dl:.0f} MB",
        "set_dl_model_pct": "Lade herunter… {dl:.0f} / {tot:.0f} MB ({pct} %)",
        "set_dl_model_mb": "Lade herunter… {dl:.0f} MB",
        "set_dl_done_title": "Download abgeschlossen",
        "set_dl_done_body": "{model} wurde erfolgreich heruntergeladen:\n{path}",
        "set_dl_fail_title": "Modell-Download",
        "set_pick_gguf_title": "Lokale GGUF-Modelldatei auswählen",
        "set_custom_model_invalid": "Status: Eigene Modelldatei fehlt oder ist ungültig.\nPfad: {path}",
        "set_unlink_model_title": "Eigene Modelldatei nicht mehr verwenden",
        "set_unlink_model_body": (
            "Diese Datei liegt außerhalb des App-Ordners und wird nicht gelöscht.\n"
            "Soll ReNamePaper sie nicht mehr verwenden?\n\n{path}"
        ),
        "set_del_model_title": "Lokales Modell löschen",
        "set_del_model_body": "Möchtest du die lokale Modelldatei wirklich löschen?\n\n{path}",
        "set_del_model_healthpy": "\n\nHealthpy benutzt diese Datei ebenfalls und müsste sie neu herunterladen.",
        "set_del_err_title": "Fehler beim Löschen",
        "set_journals_hint": (
            "Journals geladener Paper werden hier automatisch ergänzt. "
            "Du kannst jede Abkürzung per Doppelklick anpassen oder eigene Einträge hinzufügen."
        ),
        "set_journals_filter_ph": "Nach Journal oder Abkürzung filtern…",
        "set_journals_count": "{n} Einträge",
        "set_journals_col1": "Voller Journalname",
        "set_journals_col2": "Gewünschte Abkürzung",
        "set_journals_add": "Hinzufügen",
        "set_journals_rem": "Markierte entfernen",
    },
    "en": {
        "window_title": "ReNamePaper – Rename PDF Papers",
        "online_doi": "Online DOI / ISBN",
        "online_doi_tip": (
            "Looks up detected DOIs (Crossref), arXiv IDs (arXiv API), and book ISBNs (DNB, Open Library, Crossref as a last resort) online. "
            "Disable for strictly offline extraction."
        ),
        "lang_btn_tip": "Language: English (click for German)",
        "always_on_top": "Always on Top",
        "settings_btn": "Settings",
        "llm_off": "AI: Off",
        "llm_off_tip": "Local AI title summarization is disabled (offline rule fallback active).",
        "llm_ready": "● {model}",
        "llm_ready_tip": "Local AI model {display}{abs_hint} ready (titles > {max_len} chars).",
        "llm_missing": "○ AI Model Missing",
        "llm_missing_tip": (
            "{display} has not been downloaded yet (rule-based fallback active). "
            "Click to download in Settings."
        ),
        "llm_checking": "○ Checking AI",
        "llm_checking_tip": "Checking whether the AI starts on this computer.",
        "instance_no_answer_body": (
            "ReNamePaper is already running, but the open window does not respond. "
            "The files may not have been added.\n\n"
            "Wait a moment and try again. If that does not help, quit ReNamePaper and start it again."
        ),
        "drop_title": "Drop PDF papers or books here",
        "drop_sub": "Single files, multiple PDFs, or folders — or click to browse",
        "lock_banner": (
            "{count} PDF file(s) are currently open. Please close them in your PDF reader – "
            "the new filename will be applied automatically afterwards."
        ),
        "check_now": "Check Now",
        "preview_heading": "Preview",
        "preview_tip": "Right-click or double-click any row to edit",
        "col_status": "Status",
        "col_original": "Current Filename",
        "col_target": "New Filename",
        "col_info": "Source / Details",
        "no_files": "No files loaded",
        "sum_files": "{n} file(s)",
        "sum_analyzing": "{n} analyzing…",
        "sum_warnings": "{n} warning(s)",
        "sum_locked": "{n} locked",
        "sum_done": "{n} done",
        "clear_done": "Clear Done",
        "clear_all": "Clear All",
        "undo": "Undo",
        "accept_all": "Rename All",
        "accept_all_n": "Rename All ({n})",
        "accept_ready_n": "Rename Ready ({n})",
        "select_pdfs_title": "Select PDF Files",
        "pdf_filter": "PDF Files (*.pdf)",
        "analyzing_msg": "Analyzing PDF…",
        "updating_preview_msg": "Updating preview…",
        "ai_queued_msg": "Queued for AI (preview ready)…",
        "low_ram_fallback_tag": "Rule fallback · low RAM",
        "sched_progress": "Analyzing {done} / {total}",
        "sched_ai_queue": "AI queue: {n}",
        "sched_paused": "Paused ({done} / {total})",
        "sched_mode_fast": "CPU {cpu:.0f}% · {ram:.1f} GB RAM free (Fast)",
        "sched_mode_balanced": "CPU {cpu:.0f}% · {ram:.1f} GB RAM free (Balanced)",
        "sched_mode_throttled": "CPU {cpu:.0f}% – throttled ({ram:.1f} GB RAM free)",
        "sched_mode_low_ram": "Low RAM ({ram:.1f} GB free) – AI is waiting",
        "sched_mode_low_ram_no_ai": "Low RAM ({ram:.1f} GB free)",
        "low_ram_rules_body": (
            "Not enough free memory for the AI ({free:.1f} GB, {needed:.1f} GB needed). "
            "The title was shortened by fixed rules instead."
        ),
        "btn_pause": "Pause",
        "btn_resume": "Resume",
        "btn_cancel_analysis": "Cancel",
        "subfolder_title": "Subfolders Detected",
        "subfolder_body_both": (
            "Found {top} PDF file(s) directly in the dropped folder and "
            "{sub} more PDF file(s) across {dirs} subfolder(s).\n\n"
            "Include subfolders as well?"
        ),
        "subfolder_body_only": (
            "Found {sub} PDF file(s) inside {dirs} subfolder(s).\n\n"
            "Load all {sub} PDF files?"
        ),
        "subfolder_btn_all": "Include Subfolders ({n})",
        "subfolder_btn_top": "Top Level Only ({n})",
        "subfolder_btn_load_sub": "Load All {n} PDFs",
        "no_meta_msg": "No metadata detected – please edit manually",
        "no_text_layer_msg": "Scanned PDF without text layer (OCR required) – please edit manually",
        "no_text_layer_warn": "No text layer (OCR required)",
        "online_match_unsure": "DOI/arXiv ID may belong to a different work, please check the values",
        "online_failed_hint": "Online lookup failed, data taken from the PDF only (“Re-analyze” tries once more)",
        "ai_failed_hint": "AI failed, name created by fixed rules only (see the log for the cause)",
        "ai_token_limit_shortened": "AI token limit reached: only part of the PDF text was analyzed",
        "ai_token_limit_failed": "AI token limit reached: AI result missing or incomplete, please check the name",
        "already_matching": "{source} · Filename already matches",
        "book_badge": "Book",
        "doc_badge": "Document",
        "si_badge": "SI",
        "si_unpaired_warn": "Main paper not found",
        "si_paired_with": "Linked to: {name}",
        "title_short_tag": "Title ({via}: {full}→{short})",
        "title_abstract_tag": "Title from abstract (AI)",
        "via_ai": "AI",
        "via_rules": "Rules",
        "warn_ignored_tag": "Warning ignored",
        "ready_msg": "Ready",
        "renamed_msg": "Renamed",
        "renamed_auto_msg": "Renamed after closing",
        "config_damaged_title": "Settings File Damaged",
        "config_damaged_body": (
            "These files could not be read. ReNamePaper backed them up and starts with default values:\n\n"
            "{names}\n\nFolder: {folder}"
        ),
        "pending_unreachable_msg": "Folder not reachable – will be renamed once the drive is connected again",
        "restored_pending_msg": "Restored from previous session – waiting for close…",
        "missing_prefix": "Missing: {fields}",
        "tip_new_name": "New name: {name}",
        "tip_full_title": "Full title: {title}",
        "ctx_edit": "Edit…",
        "ctx_rename_one": "Rename this file only",
        "ctx_rename_selected": "Rename selected ({n})",
        "ctx_check_selected": "Check selected ({n})",
        "ctx_uncheck_selected": "Uncheck selected ({n})",
        "ctx_ignore_warn": "Ignore warning",
        "ctx_ignore_warn_n": "Ignore warnings ({n})",
        "ctx_retry_lock": "Retry rename now",
        "ctx_cancel_wait": "Cancel waiting for close",
        "ctx_as_paper": "Treat as Paper",
        "ctx_as_paper_n": "Treat as Paper ({n})",
        "ctx_as_book": "Treat as Book",
        "ctx_as_book_n": "Treat as Book ({n})",
        "ctx_as_document": "Treat as Document",
        "ctx_as_document_n": "Treat as Document ({n})",
        "ctx_mark_si": "Mark as Supplemental Info (SI)",
        "ctx_unmark_si": "Unmark as Supplemental Info",
        "ctx_link_main": "Link to Main Paper…",
        "ctx_link_main_pick": "Choose PDF File…",
        "link_main_dialog_title": "Select Matching Main Paper",
        "link_main_running_msg": "Reading main paper…",
        "link_main_failed": "The main paper could not be read (damaged or encrypted):\n{name}",
        "scan_running": "Searching folder…",
        "scan_no_pdfs": "No PDF files found in the folder",
        "edit_shorten_running": "Shortening title…",
        "link_main_self_warn": "A file cannot be linked to itself.",
        "ctx_reanalyze": "Re-analyze",
        "ctx_reanalyze_n": "Re-analyze ({n})",
        "ctx_open_pdf": "Open PDF",
        "ctx_reveal_win": "Show in Explorer",
        "ctx_reveal_mac": "Show in Finder",
        "ctx_reveal_unix": "Show in File Manager",
        "ctx_remove": "Remove from list",
        "ctx_remove_n": "Remove from list ({n})",
        "ctx_delete_disk": "Delete from disk…",
        "ctx_delete_disk_n": "Delete from disk ({n})…",
        "del_disk_title": "Delete from Disk",
        "del_disk_text_one": "Do you really want to delete this PDF file from disk?",
        "del_disk_text_many": "Do you really want to delete these {n} PDF files from disk?",
        "del_disk_body": (
            "{files}\n\n"
            "The file(s) will be moved to the Recycle Bin / Trash and removed from the list. "
            "ReNamePaper's Undo cannot restore deleted files."
        ),
        "del_disk_confirm_btn": "Delete from Disk",
        "del_perm_title": "Delete Permanently?",
        "del_perm_text_one": "The trash did not accept this file. Delete it permanently?",
        "del_perm_text_many": "The trash did not accept {n} files. Delete them permanently?",
        "del_perm_body": (
            "{files}\n\nThis happens on network and cloud drives, for example. "
            "Permanently deleted files cannot be restored."
        ),
        "del_perm_confirm_btn": "Delete Permanently",
        "del_err_not_pdf": "This is not a regular PDF file.",
        "del_err_denied": "No permission, or the file is still open.",
        "save_err_title": "Cannot Save",
        "save_err_body": (
            "Settings and the queue cannot be saved at the moment. "
            "You can keep working, but changes are lost when you quit.\n\n{reason}\n\nFolder: {folder}"
        ),
        "analysis_failed": "Analysis failed: {reason}",
        "del_disk_err_title": "Delete Failed",
        "del_disk_err_body": (
            "The following file(s) could not be deleted (they may still be open in a PDF reader):\n\n{failed}"
        ),
        "already_renamed_title": "Already Renamed",
        "already_renamed_body": "This file has already been renamed to:\n{name}",
        "file_missing_title": "File Missing",
        "file_missing_body": "The file no longer exists:\n{path}",
        "no_opener_title": "No PDF Opener Found",
        "no_opener_body": "Please install 'xdg-utils' (xdg-open) to open PDF files directly.",
        "warn_dialog_title": "Missing Metadata Detected",
        "warn_dialog_text": "Some metadata could not be detected automatically for {n} file(s).",
        "warn_dialog_more": "… and {n} more",
        "warn_dialog_info": (
            "{lines}\n\n"
            "Would you like to ignore the missing fields and rename anyway, "
            "or cancel to edit them first via right-click/double-click?"
        ),
        "warn_dialog_ignore_btn": "Ignore && Rename",
        "warn_dialog_cancel_btn": "Cancel (Edit First)",
        "invalid_target_msg": "No valid target filename – please edit.",
        "collision_title": "File Already Exists",
        "collision_body": (
            "A file with this name already exists in the folder:\n{name}\n\n"
            "Rename automatically to this unique name instead?\n{unique}"
        ),
        "collision_apply_all": "Apply to all",
        "locked_dialog_title": "PDF Is Still Open",
        "locked_dialog_body": (
            "The following PDF file(s) are currently open and cannot be renamed yet:\n\n"
            "{names}\n\n"
            "Please close the PDF file(s). ReNamePaper monitors them automatically in the background "
            "and will apply the new filename as soon as they are closed."
        ),
        "undo_partial_title": "Undo Partially Failed",
        "undo_partial_body": (
            "Restored {ok} file(s), but the following could not be reverted:\n\n{failed}"
        ),
        "clear_locked_title": "Pending Renames Active",
        "clear_locked_body": "{n} open PDF(s) are still waiting to be renamed. Clear the list anyway?",
        "close_locked_title": "Open PDFs Waiting to Be Renamed",
        "close_locked_body": (
            "{n} open PDF file(s) are still waiting to be closed.\n\n"
            "The queue will be saved and automatically resumed on next launch.\n"
            "Close ReNamePaper anyway?"
        ),
        # Edit dialog
        "edit_title": "Edit Metadata",
        "edit_orig_file": "<b>Original file:</b> {name}",
        "edit_source": "Source: {src}",
        "edit_pages_count": "{n} pages",
        "edit_shortener": "Title shortener: {by}",
        "edit_abstract_found": "Abstract detected",
        "edit_warn_banner": (
            "{warn} — Missing fields are highlighted. "
            "You can fill them in or leave them empty (ignore)."
        ),
        "edit_warn_banner_ai": "{warn} — Click “Apply” to confirm the values.",
        "edit_doc_type": "Document Type:",
        "edit_type_paper": "Paper (Year-Author-Journal-Volume-Pages-Title)",
        "edit_type_book": "Book (Year-Author-Title-Edition)",
        "edit_type_document": "Document (Date-Summary)",
        "edit_is_si": "Supplemental Info (append SI suffix)",
        "edit_year": "Year:",
        "edit_year_ph": "e.g. 2015",
        "edit_date_opt": "Date (optional):",
        "edit_date_ph": "e.g. 2026_12 or 2024 (leave empty if not needed)",
        "edit_author_paper": "First Author:",
        "edit_author_book": "Author(s):",
        "edit_author_ph": "First author surname, e.g. Ahrend or Bergmann-Schaefer",
        "edit_journal": "Journal (Abbr.):",
        "edit_journal_ph": "e.g. J. Magn. Magn. Mater. or J. Colloid Interface Sci.",
        "edit_journal_detected": "Detected journal: {name}",
        "edit_remember_journal": "Save to journal list && apply to all loaded papers",
        "edit_volume": "Volume:",
        "edit_volume_ph": "e.g. 381",
        "edit_pages": "Pages / Article ID:",
        "edit_pages_ph": "e.g. 292-296 or 153504",
        "edit_edition": "Edition:",
        "edit_edition_ph": "e.g. Auf.2 or 2 (leave empty for 1st edition)",
        "edit_title_lbl": "Title:",
        "edit_title_ph": "Title or summary for the filename",
        "edit_title_doc_lbl": "Summary:",
        "edit_title_doc_ph": "e.g. Invoice-Roestmarket or Manual-Coffee-Machine",
        "edit_title_len": "{cur} / {max} chars",
        "edit_use_full": "Use Full Title",
        "edit_ai_shorten": "AI Shorten (≤{max})",
        "edit_rule_shorten": "Shorten to ≤{max}",
        "edit_full_title": "Full title: {title}",
        "edit_direct_override": "Edit filename directly (overrides individual fields)",
        "edit_preview_lbl": "New Filename Preview:",
        "edit_preview_empty": "(Please fill in at least one field)",
        "edit_ignore_warn": "Ignore warning for missing fields",
        "btn_cancel": "Cancel",
        "btn_open_log": "Open log",
        "btn_open_log_tip": "Show the folder with the error logs (they contain no PDF text)",
        "btn_apply": "Apply",
        "btn_save": "Save",
        # Settings dialog
        "settings_title": "Settings – ReNamePaper",
        "tab_general": "General",
        "tab_formatting": "Formatting",
        "tab_journals": "Journal Abbreviations",
        "grp_appearance": "Appearance",
        "set_theme": "Theme:",
        "theme_light": "Light",
        "theme_dark": "Dark",
        "theme_system": "System (Auto)",
        "grp_extraction": "Metadata Extraction",
        "set_online_cb": "Enable online DOI, arXiv && ISBN lookup (Crossref, arXiv, DNB, Open Library)",
        "set_online_hint": (
            "Only detected DOI, arXiv, or ISBN identifiers are queried – never the PDF file itself. "
            "Falls back to offline parsing and local AI without an ID or internet."
        ),
        "grp_structure": "Fields and Order",
        "set_field_order": "Field order:",
        "set_field_order_hint": "Drag tiles: drop onto a tile to swap · drop between tiles to insert",
        "set_field_order_empty": "No fields selected",
        "set_paper_fields": "Paper fields:",
        "fld_year": "Year",
        "fld_author": "Author",
        "fld_journal": "Journal",
        "fld_volume": "Volume",
        "fld_pages": "Pages",
        "fld_title": "Title",
        "set_separator": "Separator:",
        "sep_dash": "Hyphen ( - )",
        "sep_underscore": "Underscore ( _ )",
        "sep_space": "Space",
        "sep_spaced_dash": "Spaced hyphen ( - )",
        "grp_details": "Details",
        "set_pages_format": "Page numbers:",
        "pages_full": "Full range (e.g. 16525-16528)",
        "pages_first": "Start page only (e.g. 16525)",
        "set_max_title": "Shorten titles above:",
        "set_max_title_tip": (
            "Soft guideline: titles longer than this are condensed semantically. "
            "A few extra characters are allowed so the final noun is never cut off mid-phrase."
        ),
        "set_chars_suffix": " chars",
        "set_always_abstract_title": "Always use summary of abstract as title",
        "set_always_abstract_title_tip": (
            "Ignores the length of the original title and always lets the local AI summarize "
            "the PDF abstract as the filename title (falls back to original title if no abstract exists)."
        ),
        "set_edition_format": "Book edition:",
        "set_edition_de": "DE:",
        "set_edition_en": "EN:",
        "set_edition_auto_hint": "(auto-detected)",
        "set_edition_auto_tip": (
            "Book language is detected automatically to select the matching German or English edition prefix."
        ),
        "ed_auf": "Auf.2",
        "ed_aufl": "Aufl.2",
        "ed_ed": "Ed.2",
        "ed_omit": "Omit",
        "set_si_suffix": "Supplemental Info:",
        "set_si_suffix_tip": (
            "Suffix appended to Supplemental Info / ESI filenames "
            "(customizable, default: _SI)."
        ),
        "set_underscores": "Use underscores (_) instead of spaces in title and journal",
        "set_strip_dots": "Remove dots in journal abbreviations (e.g. J Appl Phys)",
        "grp_preview": "Live Preview",
        "prev_paper": "Paper:",
        "prev_si": "SI:",
        "prev_book": "Book (DE):",
        "prev_book_en": "Book (EN):",
        "btn_reset_format": "Reset to Defaults",
        "set_confirm_warn": "Ask before renaming when metadata fields are missing",
        "grp_llm": "Local AI Model ({model})",
        "set_llm_model": "Model:",
        "llm_model_gemma": "Gemma 4 E2B (Default · ~3.1 GB · fast, needs ~3 GB free RAM)",
        "llm_model_4b": "Qwen3.5-4B (Optional · ~2.7 GB · more accurate, needs ~4 GB free RAM)",
        "set_llm_4b_ram_notice": (
            "Note: Qwen3.5-4B needs ~4 GB of free RAM (vs. ~3 GB for Gemma 4 E2B) and runs "
            "considerably slower on CPU, in exchange for somewhat better title and abstract summaries. "
            "The model is automatically unloaded from RAM after 60 s of inactivity."
        ),
        "set_llm_enable": "Summarize long titles locally with {model} (no Ollama needed)",
        "set_llm_abstract": "Include PDF abstract and keywords for better summaries",
        "set_llm_extract": "Use AI to extract missing metadata (when no DOI is found or for books)",
        "set_llm_general_docs": "Summarize non-academic PDFs (invoices, tax forms, manuals …) with AI",
        "set_llm_sources": (
            'Sources: <a style="color:{link_color};" href="https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF">'
            "Gemma 4 E2B</a> · "
            '<a style="color:{link_color};" href="https://huggingface.co/unsloth/Qwen3.5-4B-GGUF">'
            "Qwen3.5-4B</a> (Hugging Face, Apache-2.0) · "
            '<a style="color:{link_color};" href="https://github.com/ggml-org/llama.cpp/releases">'
            "llama.cpp (GitHub, MIT)</a>"
        ),
        "set_model_ready": "Status: Ready ({gb:.2f} GB) — {path}",
        "set_model_ready_btn": "Model && Engine Installed",
        "set_engine_missing": "Status: Model present, llama.cpp engine (~25 MB) is missing.",
        "set_engine_dl_btn": "Download AI Engine (~25 MB)",
        "set_model_missing": (
            "Status: Not downloaded (offline rule shortener active).\n"
            "Target path: {path}"
        ),
        "set_model_dl_btn": "Download AI Engine && Model ({size})",
        "set_pick_gguf": "Choose GGUF…",
        "set_delete_model": "Delete Model",
        "set_connecting": "Connecting to Hugging Face…",
        "set_cancelling": "Cancelling download…",
        "set_dl_waiting": "Waiting for the previous download to stop…",
        "set_dl_engine_pct": "Downloading AI engine (llama.cpp)… {dl:.0f} / {tot:.0f} MB ({pct}%)",
        "set_dl_engine_mb": "Downloading AI engine… {dl:.0f} MB",
        "set_dl_model_pct": "Downloading… {dl:.0f} / {tot:.0f} MB ({pct}%)",
        "set_dl_model_mb": "Downloading… {dl:.0f} MB",
        "set_dl_done_title": "Download Complete",
        "set_dl_done_body": "{model} was downloaded successfully:\n{path}",
        "set_dl_fail_title": "Model Download",
        "set_pick_gguf_title": "Select Local GGUF Model File",
        "set_custom_model_invalid": "Status: Custom model file is missing or invalid.\nPath: {path}",
        "set_unlink_model_title": "Stop Using Custom Model File",
        "set_unlink_model_body": (
            "This file is outside the app folder and will not be deleted.\n"
            "Should ReNamePaper stop using it?\n\n{path}"
        ),
        "set_del_model_title": "Delete Local Model",
        "set_del_model_body": "Do you really want to delete the local model file?\n\n{path}",
        "set_del_model_healthpy": "\n\nHealthpy uses this file as well and would have to download it again.",
        "set_del_err_title": "Delete Failed",
        "set_journals_hint": (
            "Journals from loaded papers are automatically added here. "
            "Double-click any entry to customize its abbreviation or add your own."
        ),
        "set_journals_filter_ph": "Filter by journal or abbreviation…",
        "set_journals_count": "{n} entries",
        "set_journals_col1": "Full Journal Name",
        "set_journals_col2": "Preferred Abbreviation",
        "set_journals_add": "Add Entry",
        "set_journals_rem": "Remove Selected",
    },
}

STATUS_LABELS: dict[str, dict[RenameStatus, str]] = {
    "de": {
        RenameStatus.ANALYZING: "Analysiere…",
        RenameStatus.READY: "Bereit",
        RenameStatus.WARNING: "Warnung",
        RenameStatus.LOCKED_PENDING: "Gesperrt",
        RenameStatus.RENAMED: "Umbenannt",
        RenameStatus.UNCHANGED: "Unverändert",
        RenameStatus.ERROR: "Fehler",
    },
    "en": {
        RenameStatus.ANALYZING: "Analyzing…",
        RenameStatus.READY: "Ready",
        RenameStatus.WARNING: "Warning",
        RenameStatus.LOCKED_PENDING: "Locked",
        RenameStatus.RENAMED: "Renamed",
        RenameStatus.UNCHANGED: "Unchanged",
        RenameStatus.ERROR: "Error",
    },
}

FIELD_LABELS_I18N: dict[str, dict[str, str]] = {
    "de": {
        "year": "Jahr",
        "first_author": "Erstautor",
        "author_book": "Autor",
        "journal": "Journal",
        "volume": "Volume",
        "pages": "Seiten / Artikel-ID",
        "title": "Titel",
        "edition": "Auflage",
    },
    "en": {
        "year": "Year",
        "first_author": "First Author",
        "author_book": "Author",
        "journal": "Journal",
        "volume": "Volume",
        "pages": "Pages / Article ID",
        "title": "Title",
        "edition": "Edition",
    },
}


def norm_lang(lang: str | None) -> str:
    return "en" if (lang or "").lower().startswith("en") else "de"


def tr(lang: str, key: str, **kwargs) -> str:
    table = TRANSLATIONS.get(norm_lang(lang), TRANSLATIONS["de"])
    text = table.get(key, TRANSLATIONS["de"].get(key, key))
    return text.format(**kwargs) if kwargs else text


def status_label(lang: str, status: RenameStatus) -> str:
    return STATUS_LABELS[norm_lang(lang)][status]


def localize_source(lang: str, source: str) -> str:
    """Übersetzt interne Quellen-Labels konsistent in beide Richtungen (DE <-> EN)."""
    if not source:
        return source
    s = source
    pairs = (
        ("(Lokal)", "(Local)"),
        ("(bearbeitet)", "(edited)"),
        ("DB-Sitzplatzreservierung", "DB Seat Reservation"),
        ("DB-Ticket", "DB Ticket"),
        ("Heuristik (Crossref nicht erreichbar)", "Heuristic (Crossref unreachable)"),
        ("Heuristik (DOI/arXiv-ID gehört zu anderer Arbeit)", "Heuristic (DOI/arXiv ID belongs to another work)"),
        ("Heuristik (Offline)", "Heuristic (Offline)"),
        ("PDF-Metadaten (Offline)", "PDF Metadata (Offline)"),
        ("Manuell", "Manual"),
        ("Warteschlange", "Queue"),
    )
    target_en = norm_lang(lang) == "en"
    for de_s, en_s in pairs:
        if target_en:
            s = s.replace(de_s, en_s)
        else:
            s = s.replace(en_s, de_s)
    return s


def format_missing_warning(lang: str, missing_fields: list[str], doc_type: DocumentType) -> str:
    if not missing_fields:
        return ""
    fl = FIELD_LABELS_I18N[norm_lang(lang)]
    labels = [
        fl["author_book"] if (f == "first_author" and doc_type == DocumentType.BOOK) else fl.get(f, f)
        for f in missing_fields
    ]
    return tr(lang, "missing_prefix", fields=", ".join(labels))


def format_token_limit_warning(lang: str, state: str) -> str:
    """Hinweis, dass das Token-Limit der lokalen KI erreicht wurde ("" ohne Limit)."""
    return tr(lang, f"ai_token_limit_{state}") if state else ""


def format_review_hints(lang: str, meta: PaperMetadata) -> str:
    """Hinweise, die unabhängig von fehlenden Feldern eine Prüfung durch den Nutzer verlangen."""
    parts = (
        tr(lang, "online_match_unsure") if meta.online_match_unsure else "",
        format_token_limit_warning(lang, meta.ai_token_limit),
        tr(lang, "ai_failed_hint") if meta.ai_failed else "",
        tr(lang, "online_failed_hint") if meta.online_failed else "",
    )
    return " · ".join(p for p in parts if p)


def format_metadata_warnings(lang: str, meta: PaperMetadata) -> str:
    """Fasst fehlende Felder und Prüfhinweise für Tabelle und Dialoge zusammen."""
    parts = (
        format_missing_warning(lang, meta.missing_fields, meta.doc_type),
        format_review_hints(lang, meta),
    )
    return " · ".join(p for p in parts if p)


def make_flag_icon(lang: str, width: int = 18, height: int = 12) -> QIcon:
    """Zeichnet eine kleine, schlichte Vektor-Flagge (Deutschland / UK Union Jack)."""
    scale = 2
    pw, ph = width * scale, height * scale
    pix = QPixmap(pw, ph)
    pix.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    rect = QRectF(1.0, 1.0, pw - 2.0, ph - 2.0)
    radius = 2.0 * scale

    clip = QPainterPath()
    clip.addRoundedRect(rect, radius, radius)
    painter.setClipPath(clip)

    if norm_lang(lang) == "en":
        blue = QColor("#012169")
        white = QColor("#FFFFFF")
        red = QColor("#C8102E")

        # 1. Navy blue field
        painter.fillRect(rect, blue)

        # 2. White diagonal saltire (St. Andrew's Cross)
        diag_white = ph * 0.22
        painter.setPen(QPen(white, diag_white, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        painter.drawLine(QLineF(0.0, 0.0, pw, ph))
        painter.drawLine(QLineF(0.0, ph, pw, 0.0))

        # 3. Red diagonal saltire (St. Patrick's Cross, korrekt rechtsdrehend: breites Weiß oben am Liek)
        cx, cy = pw / 2.0, ph / 2.0
        diag_red = ph * 0.08
        offset = diag_red * 0.55
        painter.setPen(QPen(red, diag_red, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))

        # Top-left (rot unter Diagonale) & bottom-right (rot über Diagonale)
        painter.drawLine(QLineF(0.0, offset, cx, cy + offset))
        painter.drawLine(QLineF(cx, cy - offset, pw, ph - offset))
        # Bottom-left (rot unter Diagonale) & top-right (rot über Diagonale)
        painter.drawLine(QLineF(0.0, ph + offset, cx, cy + offset))
        painter.drawLine(QLineF(cx, cy - offset, pw, -offset))

        # 4. White fimbriation (gerade Pixelbreite für knackige Kanten ohne Subpixel-Saum)
        cross_white = max(4.0, round(ph * 0.34 / 2.0) * 2.0)
        painter.fillRect(QRectF(cx - cross_white / 2.0, 0.0, cross_white, ph), white)
        painter.fillRect(QRectF(0.0, cy - cross_white / 2.0, pw, cross_white), white)

        # 5. Red St. George's Cross (pixelgenau zentriert)
        cross_red = max(2.0, round(ph * 0.20 / 2.0) * 2.0)
        painter.fillRect(QRectF(cx - cross_red / 2.0, 0.0, cross_red, ph), red)
        painter.fillRect(QRectF(0.0, cy - cross_red / 2.0, pw, cross_red), red)
    else:
        top = rect.top()
        y1 = float(round(top + rect.height() / 3.0))
        y2 = float(round(top + rect.height() * 2.0 / 3.0))
        painter.fillRect(QRectF(rect.left(), top, rect.width(), y1 - top), QColor("#111111"))
        painter.fillRect(QRectF(rect.left(), y1, rect.width(), y2 - y1), QColor("#DD0000"))
        painter.fillRect(QRectF(rect.left(), y2, rect.width(), rect.bottom() - y2), QColor("#FFCE00"))

    painter.setClipping(False)
    pen = QPen(QColor("#cbd5e1"), 1.0)
    pen.setCosmetic(True)
    painter.setPen(pen)
    painter.drawRoundedRect(rect, radius, radius)
    painter.end()

    pix.setDevicePixelRatio(scale)
    return QIcon(pix)
