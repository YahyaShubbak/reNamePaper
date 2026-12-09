# RenamePaper

Kleines lokales Desktop-Tool (**Windows & Linux**) zum automatischen Umbenennen wissenschaftlicher PDF-Paper in ein sauberes, einheitliches Format:

```text
Paper: Jahr-Erstautor-Journal (ISO-4)-Volume-Pages-Titel.pdf
Buch:  Jahr-Autor-Titel-Auflage.pdf
```

**Beispiele:**
- `2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Stray fields above artificial magnetic in-plane domains.pdf`
- `1981-Gregory-J. Colloid Interface Sci.-83-138-145-Approximate expressions for retarded van der waals interaction.pdf`
- `2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Auf.2.pdf`
- `1983-Happel-Brenner-Low Reynolds number hydrodynamics-Auf.2.pdf`

## Funktionen

- **Hybrid-Extraktion (Paper & Bücher):** Liest PDFs lokal mit `PyMuPDF` aus (inkl. Abstract, Keywords, Buch-Impressum und Konvertierung alter Elsevier-PIIs wie `PII: 0021-9797(81)90018-7` → DOI `10.1016/...`), erkennt Bücher automatisch (über Seitenzahl, ISBN, Verlag, Crossref-Buchtyp) und nutzt bei fehlender DOI oder fehlenden Feldern automatisch **`Qwen3.5-2B` lokal als KI-Metadaten-Fallback**.
- **Integrierte lokale KI-Titelzusammenfassung (`Qwen3.5-2B`, non-thinking):** Kurze Titel (≤ 70 Zeichen) bleiben unverändert (0 ms). Lange Titel werden lokal über die offizielle `llama.cpp`-Engine (ohne Ollama, mit automatischer CPU-Erkennung für SSE4.2/AVX2/AVX-512/ARM64) **unter Einbezug von Abstract und Keywords** inhaltlich zusammengefasst. Ist das Modell noch nicht geladen, greift ein 9-stufiger Offline-Regelkürzer.
- **ISO-4 Journal-Abkürzungen:** Eingebautes Wörterbuch, ISO-4-Regelwerk und eigene dauerhafte Overrides in den Einstellungen.
- **Drag & Drop + Vorschau:** Ein oder mehrere PDFs (oder Ordner) ablegen, Vorschau prüfen, per **Rechtsklick / Doppelklick** nachbearbeiten oder **Alle akzeptieren & umbenennen**.
- **Warnungen & geöffnete PDFs (Windows & Linux):**
  - Fehlende Felder werden gelb markiert (nachtragbar oder ignorierbar).
  - Noch geöffnete PDFs werden erkannt (unter Windows via Restart Manager API, unter Linux über `/proc/<pid>/fd`, z. B. Evince, Okular, Firefox), lösen eine Warnung inkl. Programmnamen aus und werden automatisch umbenannt, sobald die PDF geschlossen wird (Warteschlange bleibt auch über Neustarts erhalten).
- **Sicherheitsnetz:** Kollisionsschutz, UTF-8-/Pfadlängen-Begrenzung und **Rückgängig**-Button.

---

## Installation, Update & Remove

Voraussetzung auf beiden Systemen: Python **3.11 – 3.14** (die Installer wählen automatisch die neueste kompatible Version auf dem System).

### Windows (`install.bat` / `start.bat`)

1. Doppelklick auf **`install.bat`**:
   - **Neuinstallation:** Erklärt jeden Schritt vorab und fragt per **`Y` (oder Enter) / `n`** nach deiner Bestätigung. Erstellt `.venv` sauber über `python -m venv`, installiert alle Pakete und bietet optional den Download der offiziellen `llama.cpp`-Engine (~25 MB) + **Qwen3.5-2B (~1,3 GB)** sowie eine Desktop-Verknüpfung an.
   - **Bereits installiert (`update` / `remove`):**
     - **Update:** Prüft per `pip`-Abhängigkeits-Resolver (Dry-Run), welche Pakete sich **ohne Verletzung von Abhängigkeiten** aktualisieren lassen, holt deine Bestätigung ein und prüft danach mit `pip check`.
     - **Remove:** Entfernt `.venv` und Desktop-Verknüpfung sauber; fragt separat, ob auch KI-Modell & Einstellungen in `%APPDATA%\RenamePaper` gelöscht werden sollen.
2. Starten über **`start.bat`** (PDFs können auch direkt auf `start.bat` gezogen werden).

### Linux (`install.sh` / `start.sh`)

```bash
chmod +x install.sh start.sh
./install.sh
```

- **Neuinstallation:** Sucht automatisch die neueste kompatible Python-Version (`3.14` → `3.11`), prüft `venv`/`ensurepip` (mit passendem Distro-Hinweis falls `python3.X-venv` fehlt), erklärt alle Schritte mit **`Y` (oder Enter) / `n`**-Bestätigung, installiert alle Pakete, bietet den Download der offiziellen `llama.cpp`-Engine (~25 MB, `x86_64` / `aarch64`) + **Qwen3.5-2B (~1,3 GB)** an und erstellt auf Wunsch einen **Anwendungsmenü-Starter** (`~/.local/share/applications/renamepaper.desktop`, inkl. Rechtsklick-Integration *„Mit RenamePaper öffnen“* für PDFs).
- **Bereits installiert (`update` / `remove`):** Identischer konfliktfreier Update-Resolver (`pip --dry-run --report` + `pip check`) sowie sauberes Entfernen von `.venv`, `.desktop`-Starter und optional `~/.local/share/renamepaper`.
- Starten über **`./start.sh`** oder über das Linux-Anwendungsmenü.
- *Hinweis für Debian/Ubuntu (X11):* Falls Qt6 beim Start eine fehlende XCB-Bibliothek meldet, einmalig `sudo apt install libxcb-cursor0 libegl1` installieren.

---

## Lokale Daten & Modellpfad

- **Windows:** `%APPDATA%\RenamePaper\` (Modell: `models\Qwen3.5-2B-Q4_K_M.gguf`)
- **Linux (XDG):** `${XDG_DATA_HOME:-~/.local/share}/renamepaper/` (Modell: `models/Qwen3.5-2B-Q4_K_M.gguf`)
