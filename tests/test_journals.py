"""Tests für ISO-4 Journal-Abkürzungen."""

from renamepaper.journals import abbreviate_journal


def test_known_physics_journals():
    assert abbreviate_journal("Journal of Magnetism and Magnetic Materials") == "J. Magn. Magn. Mater."
    assert abbreviate_journal("Applied Physics Letters") == "Appl. Phys. Lett."
    assert abbreviate_journal("Journal of Applied Physics") == "J. Appl. Phys."
    assert abbreviate_journal("Physical Review Letters") == "Phys. Rev. Lett."
    assert abbreviate_journal("International Journal of Hygiene and Environmental Health") == (
        "Int. J. Hyg. Environ. Health"
    )


def test_short_hint_and_unpunctuated_normalization():
    assert abbreviate_journal("Applied Physics Letters", short_hint="Appl Phys Lett") == "Appl. Phys. Lett."
    assert abbreviate_journal("", short_hint="JMMM") == "J. Magn. Magn. Mater."
    assert abbreviate_journal("Journal of Physics: Condensed Matter") == "J. Phys. Condens. Matter"


def test_single_word_journals_unchanged():
    assert abbreviate_journal("Nature") == "Nature"
    assert abbreviate_journal("Biomicrofluidics") == "Biomicrofluidics"


def test_iso4_rule_based_fallback():
    assert abbreviate_journal("International Journal of Magnetic Engineering") == "Int. J. Magn. Eng."
    assert abbreviate_journal("European Journal of Applied Nanotechnology") == "Eur. J. Appl. Nanotechnol."


def test_custom_override_takes_priority():
    overrides = {"Journal of Magnetism and Magnetic Materials": "JMMM"}
    assert (
        abbreviate_journal("Journal of Magnetism and Magnetic Materials", custom_overrides=overrides)
        == "JMMM"
    )


def test_html_entities_in_journal_names_unescaped():
    assert abbreviate_journal("Particle &amp; Particle Systems Characterization", short_hint="Part &amp; Part Syst Charact") == (
        "Part. Part. Syst. Charact."
    )
    assert abbreviate_journal("", short_hint="Part &amp;amp; Part Syst Charact") == "Part. Part. Syst. Charact."
    assert "&amp;" not in abbreviate_journal("Sensors &amp; Actuators B: Chemical")
