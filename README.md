# ReNamePaper

Kleines, lokales Desktop-Tool (**Windows & Linux**) zum automatischen Umbenennen wissenschaftlicher PDF-Paper und Bücher in ein sauberes, frei anpassbares Format:

```text
Paper: Jahr-Erstautor-Journal (ISO-4)-Volume-Pages-Titel.pdf
Buch:  Jahr-Autor-Titel-Auflage.pdf
```

**Beispiele:**
- `2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Stray fields above artificial magnetic in-plane domains.pdf`
- `1981-Gregory-J. Colloid Interface Sci.-83-138-145-Approximate expressions for retarded van der waals interaction.pdf`
- `2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Auf.2.pdf`
- `1983-Happel-Brenner-Low Reynolds number hydrodynamics-Auf.2.pdf`

---

## Funktionen

- **Hybrid-Extraktion (Paper & Bücher):** Liest PDFs lokal mit `PyMuPDF` aus (inkl. Abstract, Keywords, Buch-Impressum und automatischer Konvertierung alter Elsevier-PIIs wie `PII: 0021-9797(81)90018-7` → DOI `10.1016/...`), erkennt Bücher automatisch und nutzt bei fehlender DOI oder fehlenden Feldern optional **`Qwen3.5-2B` lokal als KI-Metadaten-Fallback**.
- **Integrierte lokale KI-Titelzusammenfassung (`Qwen3.5-2B`, non-thinking):** Kurze Titel bleiben unverändert. Lange Titel werden lokal über die offizielle `llama.cpp`-Engine (ohne Ollama, mit automatischer CPU-Erkennung für SSE4.2/AVX2/AVX-512/ARM64) **unter Einbezug von Abstract und Keywords** in der Originalsprache zusammengefasst. Ohne Modell greift ein 9-stufiger Offline-Regelkürzer.
- **Personalisierbare Formatierung (mit Live-Vorschau):**
  - Seitenzahlen vollständig (`16525-16528`) oder nur Startseite (`16525`)
  - Enthaltene Felder einzeln wählbar (Jahr, Autor, Journal, Volume, Seiten, Titel)
  - Feldreihenfolge (`Jahr–Autor–…`, `Autor–Jahr–…`, `Jahr–Autor–Titel–Journal–…`)
  - Trennzeichen (`-`, `_`, Leerzeichen, ` - `), Unterstriche statt Leerzeichen, Journal-Punkte entfernen, Buch-Auflagenstil (`Auf.2`, `Aufl.2`, `Ed.2`, weglassen)
- **Automatisch wachsende Journal-Liste (ISO-4):** Eingebautes Wörterbuch + LTWA-Regelwerk. Journals geladener Paper werden automatisch in den Einstellungen ergänzt (mit Filter) und können jederzeit individuell überschrieben werden.
- **Zweisprachige Oberfläche (DE / EN):** Direkter Sprachumschalter (Flagge) in der Kopfzeile.
- **Drag & Drop (inkl. Unterordner) & adaptiver Ressourcen-Scheduler:**
  - Einzelne PDFs, ganze Ordner oder verschachtelte Unterordner ablegen (bei Unterordnern mit Rückfrage).
  - **Zweistufige Queue (Fast Lane + KI Lane):** Schnelle PDFs (PyMuPDF/Crossref) werden sofort fertig, ohne hinter KI-Jobs zu warten. Ein eingebauter CPU-/RAM-Monitor (ohne Zusatzpakete) passt Parallelität und Pacing dynamisch an die Systemlast an, weicht bei knappem RAM (< 2 GB frei) automatisch auf den 0-MB-Regelkürzer aus, bietet **Pause / Abbrechen** und gibt den Modell-RAM nach 60 s Leerlauf automatisch wieder frei.
  - Vorschau prüfen, per **Rechtsklick / Doppelklick** bearbeiten.
  - Fehlende Felder werden hervorgehoben (nachtragbar oder ignorierbar).
  - Noch geöffnete PDFs werden erkannt (Windows: Restart Manager API; Linux: `/proc/<pid>/fd`, z. B. Evince, Okular, Firefox), lösen eine Warnung inkl. Programmnamen aus und werden automatisch umbenannt, sobald die Datei geschlossen wird (Warteschlange bleibt auch über Neustarts erhalten).
- **Sicherheitsnetz & Datenintegrität:** Kein Überschreiben bestehender Dateien (atomares Umbenennen ohne Overwrite auf Linux/macOS & Windows), Schutz vor Path-Traversal/Symlink-Überschreibungen, Windows-/Linux-Pfad- und UTF-8-Byte-Limits sowie **Rückgängig**-Funktion.

---

## Datenschutz & Sicherheit

- **PDF-Dateien bleiben immer lokal:** Es werden niemals PDF-Inhalte oder Dateinamen ins Internet hochgeladen.
- **Nur optionale DOI-Abfrage:** Wenn *Online DOI* aktiv ist, wird ausschließlich die erkannte DOI-Zeichenkette an `api.crossref.org` gesendet (abschaltbar für 100 % Offline-Betrieb).
- **Gekapselte lokale KI:** Der optionale Download der offiziellen `llama.cpp`-Engine (~25 MB, GitHub) und von `Qwen3.5-2B` (~1,3 GB, Hugging Face) erfolgt ausschließlich über HTTPS mit Archiv-/Path-Traversal-Schutz, SHA-256-Prüfung (sofern von GitHub bereitgestellt) und GGUF-Header-Validierung. `llama-server` läuft ausschließlich auf `127.0.0.1` mit zufälligem Sitzungs-API-Key, ohne WebUI und ohne System-Proxy.
- **Keine Veränderung am PDF-Inhalt:** ReNamePaper liest PDFs nur lesend aus und ändert ausschließlich Dateinamen innerhalb desselben Ordners.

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

- **Neuinstallation:** Sucht automatisch die neueste kompatible Python-Version (`3.14` → `3.11`), prüft `venv`/`ensurepip` (mit passendem Distro-Hinweis falls `python3.X-venv` fehlt), erklärt alle Schritte auf Englisch mit **`Y` (oder Enter) / `n`**-Bestätigung, installiert alle Pakete, bietet den Download der offiziellen `llama.cpp`-Engine (~25 MB, `x86_64` / `aarch64`) + **Qwen3.5-2B (~1,3 GB)** an und erstellt auf Wunsch einen **Anwendungsmenü-Starter** (`~/.local/share/applications/renamepaper.desktop`, inkl. Rechtsklick-Integration *„Open with ReNamePaper“* für PDFs).
- **Bereits installiert (`update` / `remove`):** Identischer konfliktfreier Update-Resolver (`pip --dry-run --report` + `pip check`) sowie sauberes Entfernen von `.venv`, `.desktop`-Starter und optional `~/.local/share/renamepaper`.
- Starten über **`./start.sh`** oder über das Linux-Anwendungsmenü.
- *Hinweis für Debian/Ubuntu (X11):* Falls Qt6 beim Start eine fehlende XCB-Bibliothek meldet, einmalig `sudo apt install libxcb-cursor0 libegl1` installieren.

---

## Lokale Daten & Modellpfad

- **Windows:** `%APPDATA%\RenamePaper\` (Modell: `models\Qwen3.5-2B-Q4_K_M.gguf`)
- **Linux (XDG):** `${XDG_DATA_HOME:-~/.local/share}/renamepaper/` (Modell: `models/Qwen3.5-2B-Q4_K_M.gguf`)

---

## Lizenz & Drittanbieter-Komponenten

Dieses Projekt steht unter der **GNU Affero General Public License v3.0 (AGPL-3.0)** – siehe [LICENSE](LICENSE).

Verwendete Drittanbieter-Komponenten:
- [PyMuPDF](https://github.com/pymupdf/PyMuPDF) – **AGPL-3.0**
- [PySide6-Essentials](https://doc.qt.io/qtforpython-6/) – **LGPL-3.0**
- [requests](https://github.com/psf/requests) – **Apache-2.0**
- [llama.cpp](https://github.com/ggml-org/llama.cpp) (optionaler Download) – **MIT**
- [Qwen3.5-2B](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF) (optionaler Download) – **Apache-2.0**
