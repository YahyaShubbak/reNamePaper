"""Tests für Titelbereinigung, lokalen LLM-Pfad und verbesserte Kürzung ab ~70 Zeichen."""

from renamepaper.local_llm import (
    LocalTitleLLM,
    _build_qwen3_non_thinking_prompt,
    _clean_llm_output,
    _truncate_abstract,
)
from renamepaper.title_shortener import clean_raw_title, shorten_title, summarize_title_detailed


def test_herbig_2026_question_title_offline_fallback():
    title = (
        "Do carbon dioxide, volatile organic compounds and atmospheric pressure "
        "affect the cognitive performance of occupants in indoor environments? "
        "Results of a large-scale experiment with simulated flights"
    )
    short, was_shortened, method = summarize_title_detailed(
        title, max_length=70, local_llm_enabled=False
    )
    assert was_shortened is True
    assert method == "Regeln (Offline)"
    assert len(short) <= 70
    assert "CO2" in short
    assert "VOCs" in short
    assert "cognitive performance" in short


def test_local_llm_used_with_abstract_and_keywords(monkeypatch):
    captured = {}

    def fake_summarize(cls, title, **kwargs):
        captured["title"] = title
        captured.update(kwargs)
        return "CO2, VOCs and pressure effects on cognitive performance in flights"

    monkeypatch.setattr(LocalTitleLLM, "summarize_title", classmethod(fake_summarize))

    title = (
        "Do carbon dioxide, volatile organic compounds and atmospheric pressure "
        "affect the cognitive performance of occupants in indoor environments? "
        "Results of a large-scale experiment with simulated flights"
    )
    short, was_short, method = summarize_title_detailed(
        title,
        max_length=70,
        abstract="We conducted a randomized controlled trial with 398 healthy adults during simulated flights.",
        keywords=["Indoor air quality", "Carbon dioxide", "VOCs"],
        local_llm_enabled=True,
        local_llm_use_abstract=True,
    )
    assert was_short is True
    assert method == "Gemma 4 E2B (Lokal)"
    assert short == "CO2, VOCs and pressure effects on cognitive performance in flights"
    assert len(short) <= 70
    assert "398 healthy adults" in captured["abstract"]
    assert captured["use_abstract"] is True


def test_clean_llm_output_strips_think_blocks_and_truncates_abstract():
    assert _clean_llm_output('Short title: "CO2 & VOCs: Flight Cognition."\nExtra line') == "CO2 & VOCs Flight Cognition"
    assert (
        _clean_llm_output("<think>\nLet me summarize this carefully...\n</think>\n\nCO2 and VOCs effects on cognition")
        == "CO2 and VOCs effects on cognition"
    )
    prompt = _build_qwen3_non_thinking_prompt(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "usr"}]
    )
    assert prompt.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")
    long_abs = "First sentence is here. " + ("word " * 250)
    trunc = _truncate_abstract(long_abs, max_chars=120)
    assert len(trunc) <= 120


def test_short_title_preserved_completely():
    title = "Stray fields above artificial magnetic in-plane domains"
    short, was_shortened = shorten_title(title, max_length=70)
    assert short == title
    assert was_shortened is False


def test_long_aip_2012_title_condensed_cleanly():
    title = "Controlled movement of superparamagnetic bead rows for microfluid mixing"
    short, was_shortened = shorten_title(title, max_length=70)
    assert was_shortened is True
    assert len(short) <= 70
    assert "superparamagnetic bead rows" in short
    assert "microfluid mixing" in short


def test_long_aip_2013_title_condensed_semantically():
    title = (
        "Tailored domain wall charges by individually set in-plane magnetic domains "
        "for magnetic field landscape design"
    )
    short, was_shortened = shorten_title(title, max_length=70)
    assert was_shortened is True
    assert len(short) <= 70
    assert short == "Tailored domain wall charges for magnetic field landscape design"


def test_colon_subtitle_keeps_substantive_main_title():
    title = "Exchange bias patterning in thin films: A very long experimental and theoretical review of mechanisms"
    short, was_shortened = shorten_title(title, max_length=70)
    assert was_shortened is True
    assert short == "Exchange bias patterning in thin films"


def test_weak_colon_prefix_not_used_alone():
    title = "Review: Quantitative magnetic force microscopy and scanning Hall probe measurements of thin film systems"
    short, was_shortened = shorten_title(title, max_length=70)
    assert was_shortened is True
    assert short != "Review"
    assert len(short) <= 70


def test_html_tags_and_entities_cleaned():
    raw = "Magnetic stray fields of <i>in-plane</i> Co<sub>70</sub>Fe<sub>30</sub> &amp; IrMn\n bilayers."
    cleaned = clean_raw_title(raw)
    assert cleaned == "Magnetic stray fields of in-plane Co70Fe30 & IrMn bilayers"


def test_no_dangling_preposition_on_hard_truncation():
    title = (
        "Characterization of superparamagnetic nanoparticles suspended within microfluidic "
        "channels under alternating magnetic fields for biomedical separation applications"
    )
    short, was_shortened = shorten_title(title, max_length=55)
    assert was_shortened is True
    assert len(short) <= 55
    last_word = short.split()[-1].lower()
    assert last_word not in {"of", "for", "in", "by", "under", "within", "the", "and"}


def test_always_use_abstract_overrides_short_title_and_falls_back_without_abstract(monkeypatch):
    captured = {}

    def fake_summarize(
        cls,
        title,
        *,
        abstract="",
        keywords=None,
        max_length=70,
        use_abstract=True,
        from_abstract_only=False,
        custom_model_path="",
    ):
        captured["title"] = title
        captured["abstract"] = abstract
        captured["from_abstract_only"] = from_abstract_only
        return "Rotating magnetic fields for microfluidic bead mixing"

    monkeypatch.setattr(LocalTitleLLM, "summarize_title", classmethod(fake_summarize))

    short, was_short, method = summarize_title_detailed(
        "Shaken, not stirred",
        max_length=70,
        abstract="We demonstrate rotating magnetic fields driving superparamagnetic bead rows for rapid microfluidic mixing.",
        local_llm_enabled=True,
        always_use_abstract=True,
    )
    assert was_short is True
    assert short == "Rotating magnetic fields for microfluidic bead mixing"
    assert method.endswith("(Abstract)")
    assert captured["from_abstract_only"] is True

    # Ohne Abstract bleibt kurzer Titel unverändert (Fallback)
    captured.clear()
    short2, was_short2, method2 = summarize_title_detailed(
        "Short title",
        max_length=70,
        abstract="",
        local_llm_enabled=True,
        always_use_abstract=True,
    )
    assert short2 == "Short title"
    assert was_short2 is False
    assert method2 == ""
    assert captured == {}


def test_looks_german_ignores_umlauts_in_english_names():
    from renamepaper.local_llm import _looks_german

    # Englische Paper mit deutschen Eigennamen (Mössbauer, Schrödinger, Häfeli) dürfen NICHT als Deutsch erkannt werden!
    assert _looks_german("Characterisation of Dynabeads by magnetization measurements and Mössbauer spectroscopy") is False
    assert _looks_german("Numerical solution of the time-dependent Schrödinger equation for quantum wells") is False
    # Echte deutsche Titel bleiben Deutsch
    assert _looks_german("Der Widerstand gegen die Bewegung einer starren Kugel in einer zähen Flüssigkeit") is True
    assert _looks_german("Über die von der molekularkinetischen Theorie der Wärme geforderte Bewegung") is True


def test_soft_limit_preserves_final_noun_and_detects_incomplete_endings(monkeypatch):
    from renamepaper.local_llm import _detect_incomplete_ending

    # 1) Erkennung abgeschnittener Nominalphrasen (Adjektive, deutsche Präpositionen, dynamischer Original-Abgleich)
    assert _detect_incomplete_ending("Magnetic susceptibility characterization of superparamagnetic") is not None
    assert _detect_incomplete_ending("Ion bombardment induces exchange bias modifications in polycrystalline") is not None
    assert _detect_incomplete_ending("Widerstand Bewegung starrer Kugel in zäher Flüssigkeit zwischen") is not None
    assert (
        _detect_incomplete_ending(
            "Controlled movement of beads for microfluid",
            "Controlled movement of superparamagnetic bead rows for microfluid mixing",
        )
        is not None
    )
    assert (
        _detect_incomplete_ending(
            "Magnetic susceptibility of superparamagnetic microspheres",
            "Magnetic susceptibility characterisation of superparamagnetic microspheres",
        )
        is None
    )

    # 2) Mittel-Kompression: 74-Zeichen-LLM-Antwort mit Füllwort "characterization" wird in der Mitte gekürzt statt "microspheres" zu kappen!
    monkeypatch.setattr(
        LocalTitleLLM,
        "summarize_title",
        classmethod(lambda cls, *a, **kw: "Magnetic susceptibility characterization of superparamagnetic microspheres"),
    )
    short, was_short, _ = summarize_title_detailed(
        "Magnetic susceptibility characterisation of superparamagnetic microspheres",
        max_length=70,
        local_llm_enabled=True,
    )
    assert was_short is True
    assert short == "Magnetic susceptibility of superparamagnetic microspheres"
    assert len(short) <= 70

    # 3) Weiches Limit: Vollständiger, sinnvoller 76-Zeichen-Titel ohne Füllwörter wird NICHT am Ende abgeschnitten!
    complete_76 = "Ion bombardment induces exchange bias shifts in polycrystalline NiO bilayers"
    assert 70 < len(complete_76) <= 85
    monkeypatch.setattr(LocalTitleLLM, "summarize_title", classmethod(lambda cls, *a, **kw: complete_76))
    short2, _, _ = summarize_title_detailed(
        "On the origin of ion bombardment induced exchange bias modifications in polycrystalline NiO bilayers",
        max_length=70,
        local_llm_enabled=True,
    )
    assert short2 == complete_76
    assert short2.endswith("bilayers")

    # 4) Führendes "Characterization of ..." darf kein führendes "Of ..." übrig lassen
    monkeypatch.setattr(
        LocalTitleLLM,
        "summarize_title",
        classmethod(
            lambda cls, *a, **kw: "Characterization of magnetic beads by magnetization measurements and Mössbauer spectroscopy"
        ),
    )
    short3, _, _ = summarize_title_detailed(
        "Characterisation of Dynabeads by magnetization measurements and Mössbauer spectroscopy",
        max_length=70,
        local_llm_enabled=True,
    )
    assert not short3.lower().startswith("of ")
    assert "Mössbauer spectroscopy" in short3


def test_model_catalog_and_4b_title_shortener_routing(monkeypatch):
    from renamepaper.local_llm import MODEL_CATALOG, get_model_spec, infer_model_short_name, resolve_model_path

    assert list(MODEL_CATALOG) == ["gemma-4-e2b", "qwen3.5-4b"]
    spec_4b = get_model_spec("qwen3.5-4b")
    assert spec_4b.short_name == "Qwen3.5-4B"
    assert spec_4b.max_parallel_slots == 1
    assert spec_4b.min_free_ram_mb >= 3500.0
    assert infer_model_short_name("", "qwen3.5-4b") == "Qwen3.5-4B"
    assert infer_model_short_name("C:/models/Qwen3.5-4B-Q4_K_M.gguf", "gemma-4-e2b") == "Qwen3.5-4B"
    assert resolve_model_path("", "qwen3.5-4b").name == "Qwen3.5-4B-Q4_K_M.gguf"

    captured = {}

    def fake_summarize(cls, *args, **kwargs):
        captured["custom_model_path"] = kwargs.get("custom_model_path")
        return "Magnetophoretic mobility and SQUID relaxometry"

    monkeypatch.setattr(LocalTitleLLM, "summarize_title", classmethod(fake_summarize))
    short, was_short, method = summarize_title_detailed(
        "Magnetic susceptibility characterization of superparamagnetic microspheres for biomedical applications",
        max_length=70,
        abstract="Magnetophoretic mobility and SQUID relaxometry characterize magnetic beads.",
        local_llm_enabled=True,
        local_llm_model="qwen3.5-4b",
        always_use_abstract=True,
    )
    assert was_short is True
    assert short == "Magnetophoretic mobility and SQUID relaxometry"
    assert method == "Qwen3.5-4B (Abstract)"
    assert captured["custom_model_path"].endswith("Qwen3.5-4B-Q4_K_M.gguf")


def test_default_model_is_gemma_and_custom_gguf_is_supported(tmp_path):
    from renamepaper.local_llm import DEFAULT_MODEL_KEY, infer_model_short_name, is_model_ready, resolve_model_path
    from renamepaper.models import AppSettings

    assert DEFAULT_MODEL_KEY == AppSettings().local_llm_model == "gemma-4-e2b"
    assert resolve_model_path("").name == "gemma-4-E2B-it-Q4_K_M.gguf"
    assert infer_model_short_name("C:/models/gemma-4-E2B-it-Q5_K_M.gguf", "qwen3.5-4b") == "Gemma 4 E2B"
    # Frühere / eigene Modelle bleiben als frei gewählte GGUF-Datei nutzbar und werden sinnvoll benannt
    assert infer_model_short_name("C:/models/Qwen3.5-2B-Q4_K_M.gguf") == "Qwen3.5-2B"

    # Die Mindestgröße eigener GGUFs darf nicht vom (großen) Standardmodell abhängen
    custom = tmp_path / "small-model-Q4_K_M.gguf"
    with open(custom, "wb") as fh:
        fh.write(b"GGUF")
        fh.truncate(400_000_000)
    assert is_model_ready(str(custom)) is True
