"""ISO-4 Journal-Abkürzungen mit umfangreichem Wörterbuch, LTWA-Regeln und Nutzer-Overrides."""

from __future__ import annotations

import html
import re

# Häufige wissenschaftliche Journals (Physik, Materialwissenschaften, Chemie, Biologie, Medizin, Technik, CS)
KNOWN_JOURNALS: dict[str, str] = {
    # Magnetismus & Physik
    "journal of magnetism and magnetic materials": "J. Magn. Magn. Mater.",
    "applied physics letters": "Appl. Phys. Lett.",
    "journal of applied physics": "J. Appl. Phys.",
    "physical review letters": "Phys. Rev. Lett.",
    "physical review a": "Phys. Rev. A",
    "physical review b": "Phys. Rev. B",
    "physical review c": "Phys. Rev. C",
    "physical review d": "Phys. Rev. D",
    "physical review e": "Phys. Rev. E",
    "physical review x": "Phys. Rev. X",
    "physical review applied": "Phys. Rev. Appl.",
    "physical review materials": "Phys. Rev. Mater.",
    "physical review research": "Phys. Rev. Res.",
    "reviews of modern physics": "Rev. Mod. Phys.",
    "physics reports": "Phys. Rep.",
    "review of scientific instruments": "Rev. Sci. Instrum.",
    "new journal of physics": "New J. Phys.",
    "journal of physics: condensed matter": "J. Phys. Condens. Matter",
    "journal of physics condensed matter": "J. Phys. Condens. Matter",
    "journal of physics d: applied physics": "J. Phys. D Appl. Phys.",
    "journal of physics d applied physics": "J. Phys. D Appl. Phys.",
    "european physical journal b": "Eur. Phys. J. B",
    "the european physical journal b": "Eur. Phys. J. B",
    "europhysics letters": "EPL",
    "physica status solidi a": "Phys. Status Solidi A",
    "physica status solidi (a)": "Phys. Status Solidi A",
    "physica status solidi b": "Phys. Status Solidi B",
    "physica status solidi (b)": "Phys. Status Solidi B",
    "physica status solidi rrl": "Phys. Status Solidi RRL",
    "physica status solidi (rrl)": "Phys. Status Solidi RRL",
    "ieee transactions on magnetics": "IEEE Trans. Magn.",
    "ieee magnetics letters": "IEEE Magn. Lett.",
    "aip advances": "AIP Adv.",
    "apl materials": "APL Mater.",
    "applied physics reviews": "Appl. Phys. Rev.",
    "applied physics a": "Appl. Phys. A",
    "applied physics b": "Appl. Phys. B",
    "journal of vacuum science & technology a": "J. Vac. Sci. Technol. A",
    "journal of vacuum science & technology b": "J. Vac. Sci. Technol. B",
    "journal of vacuum science and technology a": "J. Vac. Sci. Technol. A",
    "journal of vacuum science and technology b": "J. Vac. Sci. Technol. B",
    "superconductor science and technology": "Supercond. Sci. Technol.",
    "surface science": "Surf. Sci.",
    "surface science reports": "Surf. Sci. Rep.",
    "thin solid films": "Thin Solid Films",
    "solid state communications": "Solid State Commun.",
    "journal of low temperature physics": "J. Low Temp. Phys.",
    "advances in physics": "Adv. Phys.",
    "reports on progress in physics": "Rep. Prog. Phys.",
    "annual review of condensed matter physics": "Annu. Rev. Condens. Matter Phys.",
    "annual review of materials research": "Annu. Rev. Mater. Res.",
    "annual review of materials science": "Annu. Rev. Mater. Sci.",
    # Materialwissenschaften & Nano
    "advanced materials": "Adv. Mater.",
    "advanced functional materials": "Adv. Funct. Mater.",
    "advanced energy materials": "Adv. Energy Mater.",
    "advanced science": "Adv. Sci.",
    "nano letters": "Nano Lett.",
    "acs nano": "ACS Nano",
    "acs applied materials & interfaces": "ACS Appl. Mater. Interfaces",
    "acs applied nano materials": "ACS Appl. Nano Mater.",
    "small": "Small",
    "nanoscale": "Nanoscale",
    "nanotechnology": "Nanotechnology",
    "acta materialia": "Acta Mater.",
    "scripta materialia": "Scr. Mater.",
    "materials today": "Mater. Today",
    "materials science and engineering: r: reports": "Mater. Sci. Eng. R",
    "journal of materials chemistry a": "J. Mater. Chem. A",
    "journal of materials chemistry b": "J. Mater. Chem. B",
    "journal of materials chemistry c": "J. Mater. Chem. C",
    "chemistry of materials": "Chem. Mater.",
    "mrs bulletin": "MRS Bull.",
    "carbon": "Carbon",
    "2d materials": "2D Mater.",
    # Mikrofluidik, Sensorik & Chemie
    "lab on a chip": "Lab Chip",
    "biomicrofluidics": "Biomicrofluidics",
    "microfluidics and nanofluidics": "Microfluid. Nanofluid.",
    "sensors and actuators a: physical": "Sens. Actuators A",
    "sensors and actuators b: chemical": "Sens. Actuators B",
    "biosensors and bioelectronics": "Biosens. Bioelectron.",
    "analytical chemistry": "Anal. Chem.",
    "journal of the american chemical society": "J. Am. Chem. Soc.",
    "angewandte chemie international edition": "Angew. Chem. Int. Ed.",
    "chemical reviews": "Chem. Rev.",
    "chemical society reviews": "Chem. Soc. Rev.",
    "chemical communications": "Chem. Commun.",
    "chemical science": "Chem. Sci.",
    "physical chemistry chemical physics": "Phys. Chem. Chem. Phys.",
    "journal of chemical physics": "J. Chem. Phys.",
    "the journal of chemical physics": "J. Chem. Phys.",
    "journal of physical chemistry a": "J. Phys. Chem. A",
    "journal of physical chemistry b": "J. Phys. Chem. B",
    "journal of physical chemistry c": "J. Phys. Chem. C",
    "the journal of physical chemistry a": "J. Phys. Chem. A",
    "the journal of physical chemistry b": "J. Phys. Chem. B",
    "the journal of physical chemistry c": "J. Phys. Chem. C",
    "journal of physical chemistry letters": "J. Phys. Chem. Lett.",
    "the journal of physical chemistry letters": "J. Phys. Chem. Lett.",
    "journal of physical and chemical reference data": "J. Phys. Chem. Ref. Data",
    "langmuir": "Langmuir",
    "soft matter": "Soft Matter",
    "chemical engineering science": "Chem. Eng. Sci.",
    "aiche journal": "AIChE J.",
    "journal of colloid and interface science": "J. Colloid Interface Sci.",
    "advances in colloid and interface science": "Adv. Colloid Interface Sci.",
    "colloids and surfaces a": "Colloids Surf. A",
    "colloids and surfaces a: physicochemical and engineering aspects": "Colloids Surf. A",
    "colloids and surfaces b": "Colloids Surf. B",
    "colloids and surfaces b: biointerfaces": "Colloids Surf. B",
    "journal of molecular liquids": "J. Mol. Liq.",
    "transactions of the faraday society": "Trans. Faraday Soc.",
    "annalen der physik": "Ann. Phys.",
    "journal de physique": "J. Phys. France",
    "journal of materials science research": "J. Mater. Sci. Res.",
    "particle & particle systems characterization": "Part. Part. Syst. Charact.",
    "particle and particle systems characterization": "Part. Part. Syst. Charact.",
    "part & part syst charact": "Part. Part. Syst. Charact.",
    "molecules": "Molecules",
    # Nature / Science / Multidisziplinär
    "nature": "Nature",
    "nature physics": "Nat. Phys.",
    "nature materials": "Nat. Mater.",
    "nature nanotechnology": "Nat. Nanotechnol.",
    "nature communications": "Nat. Commun.",
    "nature photonics": "Nat. Photonics",
    "nature electronics": "Nat. Electron.",
    "nature chemistry": "Nat. Chem.",
    "nature energy": "Nat. Energy",
    "nature methods": "Nat. Methods",
    "nature biotechnology": "Nat. Biotechnol.",
    "nature medicine": "Nat. Med.",
    "nature reviews physics": "Nat. Rev. Phys.",
    "nature reviews materials": "Nat. Rev. Mater.",
    "communications physics": "Commun. Phys.",
    "communications materials": "Commun. Mater.",
    "scientific reports": "Sci. Rep.",
    "npj quantum materials": "npj Quantum Mater.",
    "npj spintronics": "npj Spintronics",
    "science": "Science",
    "science advances": "Sci. Adv.",
    "proceedings of the national academy of sciences": "Proc. Natl. Acad. Sci. U.S.A.",
    "proceedings of the national academy of sciences of the united states of america": "Proc. Natl. Acad. Sci. U.S.A.",
    "plos one": "PLoS One",
    "philosophical transactions of the royal society a": "Philos. Trans. R. Soc. A",
    "philosophical transactions of the royal society of london. series a": "Philos. Trans. R. Soc. A",
    # Umwelt, Medizin & Biologie
    "international journal of hygiene and environmental health": "Int. J. Hyg. Environ. Health",
    "environmental science & technology": "Environ. Sci. Technol.",
    "environmental science and technology": "Environ. Sci. Technol.",
    "science of the total environment": "Sci. Total Environ.",
    "environment international": "Environ. Int.",
    "environmental health perspectives": "Environ. Health Perspect.",
    "environmental pollution": "Environ. Pollut.",
    "chemosphere": "Chemosphere",
    "water research": "Water Res.",
    "the lancet": "Lancet",
    "new england journal of medicine": "N. Engl. J. Med.",
    "the new england journal of medicine": "N. Engl. J. Med.",
    "cell": "Cell",
    "biophysical journal": "Biophys. J.",
    "journal of biological chemistry": "J. Biol. Chem.",
    "nucleic acids research": "Nucleic Acids Res.",
    # Optik, Elektrotechnik & Informatik
    "optics express": "Opt. Express",
    "optics letters": "Opt. Lett.",
    "optica": "Optica",
    "acs photonics": "ACS Photonics",
    "ieee transactions on pattern analysis and machine intelligence": "IEEE Trans. Pattern Anal. Mach. Intell.",
    "ieee transactions on electron devices": "IEEE Trans. Electron Devices",
    "ieee electron device letters": "IEEE Electron Device Lett.",
    "proceedings of the ieee": "Proc. IEEE",
    "journal of machine learning research": "J. Mach. Learn. Res.",
    "artificial intelligence": "Artif. Intell.",
    "communications of the acm": "Commun. ACM",
}

# Gängige Kurzformen / Varianten -> saubere ISO-4-Abkürzung
ABBR_NORMALIZATION: dict[str, str] = {
    "jmmm": "J. Magn. Magn. Mater.",
    "j magn magn mater": "J. Magn. Magn. Mater.",
    "apl": "Appl. Phys. Lett.",
    "appl phys lett": "Appl. Phys. Lett.",
    "jap": "J. Appl. Phys.",
    "j appl phys": "J. Appl. Phys.",
    "prl": "Phys. Rev. Lett.",
    "phys rev lett": "Phys. Rev. Lett.",
    "prb": "Phys. Rev. B",
    "phys rev b": "Phys. Rev. B",
    "pra": "Phys. Rev. A",
    "phys rev a": "Phys. Rev. A",
    "pre": "Phys. Rev. E",
    "phys rev e": "Phys. Rev. E",
    "prx": "Phys. Rev. X",
    "phys rev x": "Phys. Rev. X",
    "pnas": "Proc. Natl. Acad. Sci. U.S.A.",
    "jacs": "J. Am. Chem. Soc.",
    "pccp": "Phys. Chem. Chem. Phys.",
    "adv mater": "Adv. Mater.",
    "adv funct mater": "Adv. Funct. Mater.",
    "nat commun": "Nat. Commun.",
    "nat nanotechnol": "Nat. Nanotechnol.",
    "nat mater": "Nat. Mater.",
    "nat phys": "Nat. Phys.",
    "sci rep": "Sci. Rep.",
    "sci adv": "Sci. Adv.",
    "nano lett": "Nano Lett.",
    "rev sci instrum": "Rev. Sci. Instrum.",
    "ieee trans magn": "IEEE Trans. Magn.",
    "phys status solidi a": "Phys. Status Solidi A",
    "phys status solidi b": "Phys. Status Solidi B",
    "int j hyg environ health": "Int. J. Hyg. Environ. Health",
    "trans faraday soc": "Trans. Faraday Soc.",
    "annalen physik": "Ann. Phys.",
    "j mol liquids": "J. Mol. Liq.",
    "j colloid interface sci": "J. Colloid Interface Sci.",
    "adv colloid interface sci": "Adv. Colloid Interface Sci.",
    "colloids surf b biointerfaces": "Colloids Surf. B",
}

# ISO-4 LTWA Stoppwörter, die in Abkürzungen entfallen
_STOP_WORDS: set[str] = {
    "of", "the", "and", "for", "in", "on", "to", "a", "an", "at", "by", "with", "&",
    "de", "du", "des", "la", "le", "les", "et", "der", "die", "das", "und", "für", "fur",
}

# ISO-4 Wort-Abkürzungen (Auswahl der wichtigsten akademischen Wörter)
_ISO4_WORDS: dict[str, str] = {
    "academy": "Acad.",
    "acoustics": "Acoust.",
    "actuators": "Actuators",
    "advanced": "Adv.",
    "advances": "Adv.",
    "american": "Am.",
    "analysis": "Anal.",
    "analytical": "Anal.",
    "angewandte": "Angew.",
    "annals": "Ann.",
    "annual": "Annu.",
    "applied": "Appl.",
    "archives": "Arch.",
    "artificial": "Artif.",
    "association": "Assoc.",
    "astronomy": "Astron.",
    "astrophysical": "Astrophys.",
    "atomic": "At.",
    "biochemical": "Biochem.",
    "biochemistry": "Biochem.",
    "bioelectronics": "Bioelectron.",
    "biological": "Biol.",
    "biology": "Biol.",
    "biomaterials": "Biomater.",
    "biomedical": "Biomed.",
    "biophysical": "Biophys.",
    "biophysics": "Biophys.",
    "biosensors": "Biosens.",
    "biotechnology": "Biotechnol.",
    "british": "Br.",
    "bulletin": "Bull.",
    "canadian": "Can.",
    "catalysis": "Catal.",
    "cellular": "Cell.",
    "chemical": "Chem.",
    "chemie": "Chem.",
    "chemistry": "Chem.",
    "clinical": "Clin.",
    "colloid": "Colloid",
    "communications": "Commun.",
    "computational": "Comput.",
    "computer": "Comput.",
    "computing": "Comput.",
    "condensed": "Condens.",
    "conference": "Conf.",
    "control": "Control",
    "crystal": "Cryst.",
    "crystallography": "Crystallogr.",
    "current": "Curr.",
    "development": "Dev.",
    "devices": "Devices",
    "diagnostics": "Diagn.",
    "dynamics": "Dyn.",
    "earth": "Earth",
    "ecology": "Ecol.",
    "education": "Educ.",
    "electrical": "Electr.",
    "electrochemical": "Electrochem.",
    "electrochemistry": "Electrochem.",
    "electromagnetic": "Electromagn.",
    "electron": "Electron",
    "electronic": "Electron.",
    "electronics": "Electron.",
    "energy": "Energy",
    "engineering": "Eng.",
    "environment": "Environ.",
    "environmental": "Environ.",
    "european": "Eur.",
    "experimental": "Exp.",
    "express": "Express",
    "fluid": "Fluid",
    "fluidics": "Fluid.",
    "functional": "Funct.",
    "fundamental": "Fundam.",
    "general": "Gen.",
    "genetics": "Genet.",
    "geophysical": "Geophys.",
    "german": "Ger.",
    "health": "Health",
    "high": "High",
    "hygiene": "Hyg.",
    "imaging": "Imaging",
    "immunology": "Immunol.",
    "industrial": "Ind.",
    "information": "Inf.",
    "inorganic": "Inorg.",
    "institute": "Inst.",
    "instrumentation": "Instrum.",
    "instruments": "Instrum.",
    "intelligence": "Intell.",
    "interface": "Interface",
    "interfaces": "Interfaces",
    "international": "Int.",
    "japanese": "Jpn.",
    "journal": "J.",
    "laboratory": "Lab.",
    "laser": "Laser",
    "learning": "Learn.",
    "letter": "Lett.",
    "letters": "Lett.",
    "liquid": "Liq.",
    "machine": "Mach.",
    "macromolecular": "Macromol.",
    "magnetic": "Magn.",
    "magnetics": "Magn.",
    "magnetism": "Magn.",
    "material": "Mater.",
    "materialia": "Mater.",
    "materials": "Mater.",
    "mathematical": "Math.",
    "mathematics": "Math.",
    "measurement": "Meas.",
    "mechanical": "Mech.",
    "mechanics": "Mech.",
    "medical": "Med.",
    "medicine": "Med.",
    "metallurgical": "Metall.",
    "methods": "Methods",
    "microbiology": "Microbiol.",
    "microelectronic": "Microelectron.",
    "microelectronics": "Microelectron.",
    "microfluidics": "Microfluid.",
    "microscopy": "Microsc.",
    "microwave": "Microw.",
    "modern": "Mod.",
    "molecular": "Mol.",
    "nanofluidics": "Nanofluid.",
    "nanomaterials": "Nanomater.",
    "nanoscience": "Nanosci.",
    "nanotechnology": "Nanotechnol.",
    "national": "Natl.",
    "natural": "Nat.",
    "nature": "Nat.",
    "networks": "Netw.",
    "neuroscience": "Neurosci.",
    "nuclear": "Nucl.",
    "numerical": "Numer.",
    "optical": "Opt.",
    "optics": "Opt.",
    "organic": "Org.",
    "particle": "Part.",
    "pattern": "Pattern",
    "perspectives": "Perspect.",
    "pharmaceutical": "Pharm.",
    "philosophical": "Philos.",
    "photonics": "Photonics",
    "physical": "Phys.",
    "physics": "Phys.",
    "physiological": "Physiol.",
    "plasma": "Plasma",
    "pollution": "Pollut.",
    "polymer": "Polym.",
    "polymers": "Polym.",
    "proceedings": "Proc.",
    "processing": "Process.",
    "progress": "Prog.",
    "public": "Public",
    "quantum": "Quantum",
    "quarterly": "Q.",
    "radiation": "Radiat.",
    "reference": "Ref.",
    "reports": "Rep.",
    "research": "Res.",
    "review": "Rev.",
    "reviews": "Rev.",
    "robotics": "Rob.",
    "royal": "R.",
    "science": "Sci.",
    "sciences": "Sci.",
    "scientific": "Sci.",
    "scripta": "Scr.",
    "semiconductor": "Semicond.",
    "sensors": "Sens.",
    "signal": "Signal",
    "simulation": "Simul.",
    "society": "Soc.",
    "software": "Softw.",
    "solar": "Sol.",
    "solid": "Solid",
    "spectroscopy": "Spectrosc.",
    "statistical": "Stat.",
    "statistics": "Stat.",
    "structural": "Struct.",
    "structure": "Struct.",
    "studies": "Stud.",
    "superconductor": "Supercond.",
    "surface": "Surf.",
    "surfaces": "Surf.",
    "surgery": "Surg.",
    "symposium": "Symp.",
    "systems": "Syst.",
    "technical": "Tech.",
    "technology": "Technol.",
    "temperature": "Temp.",
    "theoretical": "Theor.",
    "thermal": "Therm.",
    "toxicology": "Toxicol.",
    "transactions": "Trans.",
    "transport": "Transp.",
    "vacuum": "Vac.",
    "water": "Water",
    "wireless": "Wirel.",
}


def _unescape_html(text: str) -> str:
    s = text or ""
    for _ in range(2):
        nxt = html.unescape(s)
        if nxt == s:
            break
        s = nxt
    return s


def _normalize_key(name: str) -> str:
    cleaned = _unescape_html(name)
    cleaned = re.sub(r"[\s]+", " ", cleaned.strip().lower())
    return cleaned


def _strip_dots_key(name: str) -> str:
    cleaned = _unescape_html(name)
    cleaned = re.sub(r"[.:,;()]", " ", cleaned.strip().lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def abbreviate_journal(
    journal_name: str,
    short_hint: str = "",
    custom_overrides: dict[str, str] | None = None,
) -> str:
    """Erzeugt eine saubere ISO-4-Abkürzung für einen Journalnamen.

    Priorität:
    1. Nutzerdefinierte Overrides (custom_journals.json)
    2. Bekanntes Journal-Wörterbuch (exakter Match auf vollen Namen oder Hint)
    3. Crossref short-container-title (falls vorhanden und bereits abgekürzt)
    4. Regelbasierte ISO-4-Abkürzung (LTWA-Wortliste)
    """
    full = re.sub(r"\s+", " ", _unescape_html(journal_name or "").strip())
    hint = re.sub(r"\s+", " ", _unescape_html(short_hint or "").strip())

    # 1. Custom Overrides prüfen (case-insensitive)
    if custom_overrides:
        lower_custom = {_normalize_key(k): v.strip() for k, v in custom_overrides.items() if v.strip()}
        for candidate in (full, hint):
            if candidate and _normalize_key(candidate) in lower_custom:
                return lower_custom[_normalize_key(candidate)]

    # 2. Bekanntes Wörterbuch prüfen
    for candidate in (full, hint):
        if not candidate:
            continue
        norm = _normalize_key(candidate)
        if norm in KNOWN_JOURNALS:
            return KNOWN_JOURNALS[norm]
        no_dots = _strip_dots_key(candidate)
        if no_dots in KNOWN_JOURNALS:
            return KNOWN_JOURNALS[no_dots]
        if no_dots in ABBR_NORMALIZATION:
            return ABBR_NORMALIZATION[no_dots]

    # 3. Wenn Crossref bereits eine echte Abkürzung (mit Punkten oder kürzer als Volltitel) geliefert hat
    if hint:
        if "." in hint or (full and len(hint) < len(full) * 0.85):
            return _normalize_abbreviation_punctuation(hint)
        # Wenn Hint nur unpunktierte Abkürzung wie "Appl Phys Lett" ist
        no_dots_hint = _strip_dots_key(hint)
        if no_dots_hint in ABBR_NORMALIZATION:
            return ABBR_NORMALIZATION[no_dots_hint]

    target = full or hint
    if not target:
        return ""

    # Einzelwort-Journals (z. B. "Nature", "Science", "Biomicrofluidics") werden nach ISO-4 nicht abgekürzt
    raw_words = [w for w in re.split(r"\s+", target) if w]
    if len(raw_words) == 1:
        return raw_words[0]

    # 4. Regelbasierte ISO-4-Abkürzung
    return _abbreviate_by_iso4_rules(target)


def _normalize_abbreviation_punctuation(abbr: str) -> str:
    """Bereinigt Doppelpunkte/Mehrfach-Leerzeichen in vorhandenen Abkürzungen."""
    text = abbr.replace(":", " ").strip()
    text = re.sub(r"\s+", " ", text)
    return text


def _abbreviate_by_iso4_rules(name: str) -> str:
    cleaned = name.replace(":", " ").replace("—", " ").replace("–", " ")
    tokens = re.findall(r"[A-Za-zÀ-ÿ0-9\-&\.]+", cleaned)
    result: list[str] = []

    for idx, token in enumerate(tokens):
        low = token.lower().rstrip(".")
        if low in _STOP_WORDS:
            continue
        # Akronyme wie IEEE, ACS, AIP, OSA, DNA, RNA, RRL beibehalten
        if token.isupper() and len(token) >= 2:
            result.append(token)
            continue
        # Einzelbuchstaben-Sektionen wie A, B, C, D, E, X (z. B. Phys. Rev. B)
        if len(token) == 1 and token.isalpha():
            result.append(token.upper())
            continue
        # Schon abgekürzte Tokens mit Punkt beibehalten
        if token.endswith(".") and len(token) >= 2:
            result.append(token[0].upper() + token[1:])
            continue

        # Bindestrich-Wörter einzeln abkürzen
        if "-" in token:
            parts = token.split("-")
            abbr_parts = []
            for p in parts:
                pl = p.lower()
                if pl in _ISO4_WORDS:
                    abbr_parts.append(_ISO4_WORDS[pl])
                else:
                    abbr_parts.append(p)
            result.append("-".join(abbr_parts))
            continue

        if low in _ISO4_WORDS:
            result.append(_ISO4_WORDS[low])
        else:
            # Unbekanntes Wort im Titel-Case belassen
            if idx == 0 or token[0].isupper():
                result.append(token)
            else:
                result.append(token.capitalize())

    return " ".join(result) if result else name
