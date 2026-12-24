"""Online-Abfragen: Regeln der Dienste, Größenlimit, Zwischenspeicher und Ausfälle."""

from __future__ import annotations

import http.server
import os
import socketserver
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pymupdf
import pytest
import requests

from renamepaper import extractor
from renamepaper.cancellation import cancellable
from renamepaper.config import ConfigStore
from renamepaper.gui.scheduler import AnalysisScheduler
from renamepaper.i18n import format_review_hints
from renamepaper.models import AppSettings

DOI = "10.1000/xyz123"
COMPLETE = {
    "type": "journal-article",
    "published-print": {"date-parts": [[2020]]},
    "author": [{"given": "A.", "family": "Muster"}],
    "container-title": ["Journal of Tests"],
    "volume": "12",
    "page": "1-9",
    "title": ["Ein vollständiger Titel über Messungen"],
}
ONLINE_FIRST = {k: v for k, v in COMPLETE.items() if k not in ("volume", "page")}


class Resp:
    def __init__(self, status: int = 200, body: dict | None = None, text: str = "", **headers: str) -> None:
        self.status_code = status
        self.body = body or {}
        self.text = text
        self.headers = {k.replace("_", "-"): v for k, v in headers.items()}

    def iter_content(self, _size):
        return iter(())

    def json(self):
        return self.body


class Clock:
    """Ersetzt time im Extraktor: Schlafen stellt nur die Uhr vor."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.today = 1_700_000_000.0
        self.slept = 0.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.today

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept += seconds


@pytest.fixture
def net(monkeypatch):
    """Antworten der Reihe nach je Host; die letzte wiederholt sich."""
    clock = Clock()
    monkeypatch.setattr(extractor, "time", clock)
    for name in ("_CROSSREF_LIMITER", "_DNB_LIMITER", "_OPENLIBRARY_LIMITER", "_ARXIV_LIMITER"):
        old = getattr(extractor, name)
        monkeypatch.setattr(
            extractor, name, extractor._RateLimiter(old._min_interval, slot_timeout=old.slot_timeout)
        )
    answers: dict[str, list] = {}
    calls: list[tuple[str, float]] = []

    def get(url, **_k):
        host = url.split("/")[2]
        calls.append((host, clock.now))
        queue = answers[host]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(extractor.requests, "get", get)
    return SimpleNamespace(clock=clock, answers=answers, calls=calls)


def _crossref(body: dict) -> Resp:
    return Resp(200, {"message": body})


# --- Regeln der Dienste ---


def test_arxiv_is_asked_at_most_every_three_seconds(net):
    net.answers["export.arxiv.org"] = [Resp(404)]
    for i in range(4):
        extractor.fetch_arxiv_metadata(f"2401.0000{i}")
    times = [t for _h, t in net.calls]
    assert all(b - a >= 3.0 for a, b in zip(times, times[1:]))
    assert extractor._ARXIV_LIMITER.slot_timeout is None  # nie zwei Verbindungen gleichzeitig


@pytest.mark.parametrize("status", [429, 503])
def test_full_pause_is_kept_and_request_repeated(net, status):
    net.answers["api.crossref.org"] = [Resp(status, Retry_After="25"), _crossref(COMPLETE)]
    record = extractor.fetch_crossref_metadata(DOI)
    assert record["year"] == "2020"
    (_, first), (_, second) = net.calls
    assert second - first >= 25


def test_waiting_requests_also_respect_a_new_pause():
    limiter = extractor._RateLimiter(0.05)
    limiter.wait()
    started = time.monotonic()
    done: list[float] = []
    thread = threading.Thread(target=lambda: (limiter.wait(), done.append(time.monotonic() - started)))
    limiter._next_allowed = time.monotonic() + 0.2
    thread.start()
    time.sleep(0.05)
    limiter.backoff(0.6)
    thread.join(5)
    assert done[0] >= 0.6


def test_minimum_interval_is_kept_when_waiting_requests_wake_up_late(monkeypatch):
    """Auf ausgelasteten Rechnern wachen mehrere Wartende verspätet und deshalb zugleich auf."""
    late = SimpleNamespace(monotonic=time.monotonic, sleep=lambda seconds: time.sleep(seconds + 0.3))
    monkeypatch.setattr(extractor, "time", late)
    limiter = extractor._RateLimiter(0.05)
    limiter.backoff(0.5)
    sent: list[float] = []
    threads = [threading.Thread(target=lambda: sent.append(limiter.wait())) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    sent.sort()
    assert len(sent) == 4 and all(b - a >= 0.05 for a, b in zip(sent, sent[1:]))


def test_blocked_service_does_not_delay_every_file(net):
    net.answers["api.crossref.org"] = [Resp(429, Retry_After="300")]
    for i in range(20):
        assert extractor.fetch_crossref_metadata(f"10.1000/{i}") is None
    assert len(net.calls) == 1 and net.clock.slept < 1
    net.clock.now += 301
    net.answers["api.crossref.org"] = [_crossref(COMPLETE)]
    assert extractor.fetch_crossref_metadata(DOI) is not None


# --- Größenlimit ---


@pytest.mark.parametrize("with_length", [True, False])
def test_huge_answer_is_aborted_early(with_length):
    sent = [0]

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            if with_length:
                self.send_header("Content-Length", str(100 * 1024 * 1024))
            self.end_headers()
            try:
                for _ in range(1600):
                    self.wfile.write(b"x" * 65536)
                    sent[0] += 65536
            except OSError:
                pass

        def log_message(self, *_a):
            pass


    class Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
        daemon_threads = True

    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(requests.RequestException):
            extractor._http_get(f"http://127.0.0.1:{server.server_address[1]}/", max_bytes=256 * 1024, timeout=5)
    finally:
        server.shutdown()
        server.server_close()
    # Puffer des Betriebssystems füllen sich zusätzlich, aber nie die ganze Antwort
    assert sent[0] < 20 * 1024 * 1024


# --- Zwischenspeicher ---


def test_incomplete_record_expires_but_complete_one_stays(net, tmp_path):
    store = ConfigStore(config_dir=tmp_path)
    net.answers["api.crossref.org"] = [_crossref(ONLINE_FIRST), _crossref(COMPLETE)]
    assert extractor.fetch_crossref_metadata(DOI, config_store=store)["volume"] == ""
    net.clock.today += 6 * 86400
    extractor.fetch_crossref_metadata(DOI, config_store=store)
    assert len(net.calls) == 1
    net.clock.today += 2 * 86400
    store = ConfigStore(config_dir=tmp_path)  # auch nach einem Neustart
    assert extractor.fetch_crossref_metadata(DOI, config_store=store)["volume"] == "12"
    net.clock.today += 900 * 86400
    record = extractor.fetch_crossref_metadata(DOI, config_store=store)
    assert len(net.calls) == 2 and "_cached_at" not in record


def test_old_record_survives_when_the_service_is_down(net, tmp_path):
    store = ConfigStore(config_dir=tmp_path)
    store.save_doi_cache_entry(DOI, {"doc_type": "paper", "year": "2019"})  # Eintrag einer älteren Version
    net.answers["api.crossref.org"] = [requests.ConnectionError("weg")]
    assert extractor.fetch_crossref_metadata(DOI, config_store=store)["year"] == "2019"
    assert len(net.calls) == 1


def test_book_gaps_from_an_outage_are_not_kept(net, tmp_path):
    store = ConfigStore(config_dir=tmp_path)
    isbn = "9783527341733"
    partial = Resp(200, {f"ISBN:{isbn}": {"title": "Handbuch der Oberflächenphysik"}})
    full = Resp(
        200,
        {f"ISBN:{isbn}": {"title": "Handbuch der Oberflächenphysik", "authors": [{"name": "Eva Muster"}],
                          "publish_date": "2012"}},
    )
    net.answers["services.dnb.de"] = [requests.ConnectTimeout("weg"), Resp(200, text="<r/>")]
    net.answers["openlibrary.org"] = [partial, full]
    if not extractor.is_valid_isbn(isbn):
        pytest.fail("Test-ISBN ungültig")
    assert extractor.fetch_isbn_metadata(isbn, config_store=store)["year"] == ""
    assert store.load_doi_cache() == {}
    assert extractor.fetch_isbn_metadata(isbn, config_store=store)["year"] == "2012"
    asked = len(net.calls)
    assert extractor.fetch_isbn_metadata(isbn, config_store=store)["year"] == "2012"
    assert len(net.calls) == asked


@pytest.mark.parametrize("how", ["cancel", "online_off"])
def test_book_gaps_from_a_cancelled_lookup_are_not_kept(net, tmp_path, monkeypatch, how):
    store = ConfigStore(config_dir=tmp_path)
    isbn = "9783527341733"
    signal, settings = threading.Event(), AppSettings()
    monkeypatch.setattr(extractor._current_analysis, "settings", settings, raising=False)

    def partial_then_stop(*_a, **_k):
        if how == "cancel":
            signal.set()
        else:
            settings.online_doi_lookup = False
        return {"isbn": isbn, "doc_type": "book", "full_title": "Handbuch der Oberflächenphysik"}

    monkeypatch.setattr(extractor, "_fetch_dnb_isbn", partial_then_stop)
    with cancellable(signal):
        extractor.fetch_isbn_metadata(isbn, config_store=store)
    assert net.calls == [] and store.load_doi_cache() == {}


def test_old_rejections_do_not_count(net):
    limiter = extractor._RateLimiter(0.0)
    for _ in range(2):
        assert not limiter.rejected(1.0, net.clock.now)
        net.clock.now += 2
    net.clock.now += 3600
    assert not limiter.rejected(1.0, net.clock.now)


def test_cached_book_gap_is_not_renewed_by_reading(net, tmp_path):
    store = ConfigStore(config_dir=tmp_path)
    isbn = "9783527341733"
    net.answers["services.dnb.de"] = [Resp(200, text="<r/>")]
    net.answers["openlibrary.org"] = [Resp(200, {f"ISBN:{isbn}": {"title": "Handbuch der Oberflächenphysik"}})]
    for _ in range(4):  # alle drei Tage gelesen, trotzdem nach einer Woche neu abgefragt
        extractor.fetch_isbn_metadata(isbn, config_store=store)
        net.clock.today += 3 * 86400
    assert len([h for h, _t in net.calls if h == "openlibrary.org"]) == 2


# --- Analyse ---


@pytest.fixture
def pdf(tmp_path):
    path = tmp_path / "paper.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 80), "Ein vollständiger Titel über Messungen", fontsize=18)
        page.insert_text((50, 120), "Anna Muster", fontsize=11)
        page.insert_text((50, 160), f"https://doi.org/{DOI}", fontsize=9)
        doc.save(path)
    return path


def test_analyze_again_bypasses_the_cache(net, tmp_path, pdf):
    store = ConfigStore(config_dir=tmp_path / "cfg")
    settings = AppSettings(online_doi_lookup=True, local_llm_enabled=False)
    net.answers["api.crossref.org"] = [_crossref(COMPLETE), _crossref({**COMPLETE, "volume": "99"})]
    assert extractor.extract_fast_stage(pdf, settings, config_store=store).metadata.volume == "12"
    assert extractor.extract_fast_stage(pdf, settings, config_store=store).metadata.volume == "12"
    assert extractor.extract_fast_stage(pdf, settings, config_store=store, refresh=True).metadata.volume == "99"
    assert extractor.extract_fast_stage(pdf, settings, config_store=store).metadata.volume == "99"
    assert len(net.calls) == 2


def test_refresh_reaches_the_worker(tmp_path, monkeypatch):
    seen: list[bool] = []
    from renamepaper.gui import workers

    def fake(_path, **kwargs):
        seen.append(kwargs["refresh"])
        raise ValueError("Ende")

    monkeypatch.setattr(workers, "extract_fast_stage", fake)
    sched = AnalysisScheduler(ConfigStore(config_dir=tmp_path))
    app = QApplication.instance() or QApplication([])

    def wait() -> None:
        end = time.monotonic() + 10
        while sched.is_busy and time.monotonic() < end:
            app.processEvents()  # auf ausgelasteten Rechnern startet „b“ erst nach der Rückmeldung von „a“
            time.sleep(0.01)

    sched.enqueue("a", tmp_path / "a.pdf", AppSettings(), {}, refresh=True)
    wait()
    sched.enqueue_many([("b", tmp_path / "b.pdf")], AppSettings(), {})
    wait()
    sched.shutdown()
    assert seen == [True, False]


def test_outage_is_visible_but_missing_doi_is_not(net, tmp_path, pdf):
    settings = AppSettings(online_doi_lookup=True, local_llm_enabled=False)
    net.answers["api.crossref.org"] = [requests.ConnectionError("weg")]
    meta = extractor.extract_fast_stage(pdf, settings).metadata
    assert meta.online_failed and "Online-Abfrage fehlgeschlagen" in format_review_hints("de", meta)
    net.answers["api.crossref.org"] = [Resp(404)]
    assert not extractor.extract_fast_stage(pdf, settings).metadata.online_failed
    settings.online_doi_lookup = False
    net.answers["api.crossref.org"] = [requests.ConnectionError("weg")]
    assert not extractor.extract_fast_stage(pdf, settings).metadata.online_failed
