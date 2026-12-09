# RenamePaper

Kleines lokales Desktop-Tool (Windows) zum automatischen Umbenennen wissenschaftlicher PDF-Paper in ein sauberes, einheitliches Format:

```text
Jahr-Erstautor-Journal (ISO-4)-Volume-Pages-Titel.pdf
```

**Beispiele:**
- `2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Stray fields above artificial magnetic in-plane domains.pdf`
- `2012-Holzinger-Appl. Phys. Lett.-100-153504-Movement of superparamagnetic bead rows for microfluid mixing.pdf`
- `2013-Holzinger-J. Appl. Phys.-114-013908-Tailored domain wall charges for magnetic field landscape design.pdf`

## Funktionen

- **Hybrid-Extraktion:** Liest PDFs lokal mit `PyMuPDF` aus (inkl. Abstract & Keywords), erkennt Deckblätter („Related Articles“ werden ignoriert), fragt gefundene DOIs bei Crossref ab (ohne Upload der PDF) und fällt sonst automatisch auf den Offline-Parser zurück.
- **Integrierte lokale KI-Titelzusammenfassung (`Qwen3.5-2B`, non-thinking):** Kurze Titel (≤ 70 Zeichen) bleiben unverändert (0 ms). Lange Titel werden lokal über `llama-cpp-python` (ohne Ollama) **unter Einbezug von Abstract und Keywords** inhaltlich zusammengefasst. Ist das Modell noch nicht geladen, greift ein verbesserter Offline-Regelkürzer.
- **ISO-4 Journal-Abkürzungen:** Eingebautes Wörterbuch, ISO-4-Regelwerk und eigene dauerhafte Overrides in den Einstellungen.
- **Drag & Drop + Vorschau:** Ein oder mehrere PDFs (oder Ordner) ablegen, Vorschau prüfen, per **Rechtsklick / Doppelklick** nachbearbeiten oder **Alle akzeptieren & umbenennen**.
- **Warnungen & geöffnete PDFs:** Fehlende Felder werden gelb markiert (nachtragbar oder ignorierbar). Noch geöffnete PDFs lösen eine Warnung inkl. blockierendem Programm aus und werden automatisch umbenannt, sobald sie geschlossen werden (Warteschlange bleibt auch über Neustarts hinweg erhalten).
- **Sicherheitsnetz:** Kollisionsschutz und **Rückgängig**-Button.

## Installation, Update & Remove (`install.bat`)

Voraussetzung: Python **3.11 – 3.14** (der Installer wählt automatisch die neueste kompatible Version auf dem System).

1. **`install.bat`** starten:
   - **Neuinstallation:** Erklärt jeden Schritt vorab und fragt per **`Y` (oder Enter) / `n`** nach deiner Bestätigung. Erstellt `.venv` sauber über `python -m venv`, installiert alle Pakete inkl. `llama-cpp-python` (prebuilt Windows-Wheel, kein Compiler nötig) und bietet optional den Download von **Qwen3.5-2B (~1,3 GB)** sowie eine Desktop-Verknüpfung an.
   - **Bereits installiert (`update` / `remove`):**
     - **Update:** Prüft mit dem `pip`-Abhängigkeits-Resolver (Dry-Run), welche Pakete sich **ohne Verletzung von Abhängigkeiten** aktualisieren lassen, zeigt sie an, holt deine Bestätigung ein und prüft danach mit `pip check`.
     - **Remove:** Entfernt `.venv` und Verknüpfung sauber; fragt separat, ob auch das KI-Modell und Einstellungen in `%APPDATA%\RenamePaper` gelöscht werden sollen.
2. Zum Starten **`start.bat`** ausführen (PDFs lassen sich auch direkt auf `start.bat` ziehen).

## Lokale Daten

Einstellungen, Journal-Kürzel, DOI-Cache, offene Warteschlangen und das lokale KI-Modell (`models\Qwen3.5-2B-Q4_K_M.gguf`) liegen unter `%APPDATA%\RenamePaper\`.
