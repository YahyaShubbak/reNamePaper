"""Sorgt dafür, dass nur ein Fenster läuft; weitere Starts reichen ihre Dateien an dieses weiter."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time

from PySide6.QtCore import QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
import shiboken6

_MAX_MESSAGE_BYTES = 4 * 1024 * 1024
_ACK = b"ok"


class SingleInstance(QObject):
    """Die Sperrdatei entscheidet, wer das Hauptfenster ist; ein lokaler Socket überträgt die Dateipfade.

    Settings, Journal-Liste und Warteschlange würden sich bei zwei laufenden Prozessen gegenseitig überschreiben.
    """

    files_received = Signal(list)

    def __init__(self, config_dir: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        digest = hashlib.sha256(os.path.normcase(str(config_dir.resolve())).encode("utf-8")).hexdigest()[:16]
        self._name = f"renamepaper-{digest}"
        self._lock = QLockFile(str(config_dir / "instance.lock"))
        self._lock.setStaleLockTime(0)  # nur ein beendeter Prozess macht die Sperre ungültig, nicht ihr Alter
        self._server: QLocalServer | None = None
        self._buffers: dict[QLocalSocket, bytearray] = {}

    def acquire(self) -> bool:
        """True, wenn dieser Prozess das Hauptfenster öffnen soll."""
        if not self._lock.tryLock(0):
            # Nur eine wirklich gehaltene Sperre bedeutet eine zweite Instanz (nicht z. B. fehlende Schreibrechte)
            return self._lock.error() != QLockFile.LockError.LockFailedError
        QLocalServer.removeServer(self._name)  # Rest eines abgestürzten Prozesses
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_connection)
        self._server.listen(self._name)
        return True

    def release(self) -> None:
        """Gibt die Rolle ab, damit ein neuer Start ein eigenes Fenster öffnet."""
        if self._server is not None:
            self._server.close()
            # Sofort löschen statt per deleteLater(): Verschwindet der Server, solange eine Verbindung noch zum
            # Löschen vorgemerkt ist, gibt Qt sie doppelt frei und stürzt ab.
            for socket in self._server.findChildren(QLocalSocket):
                socket.blockSignals(True)
                shiboken6.delete(socket)
            self._buffers.clear()
            shiboken6.delete(self._server)
            self._server = None
        self._lock.unlock()

    def send_files(self, paths: list[str], timeout_ms: int = 3000) -> bool:
        """Übergibt Dateien an das laufende Fenster. True, wenn es den Empfang bestätigt hat."""
        message = json.dumps([os.path.abspath(p) for p in paths]).encode("utf-8") + b"\n"
        deadline = time.monotonic() + timeout_ms / 1000
        socket = QLocalSocket()
        while True:
            socket.connectToServer(self._name)
            if socket.waitForConnected(200):
                break
            if time.monotonic() > deadline:
                return False
            time.sleep(0.05)  # Das andere Fenster startet vielleicht gerade erst
        socket.write(message)
        reply = b""
        while time.monotonic() < deadline and _ACK not in reply:
            if socket.bytesToWrite():
                socket.waitForBytesWritten(200)
            if socket.waitForReadyRead(200):
                reply += bytes(socket.readAll().data())
        socket.disconnectFromServer()
        return _ACK in reply

    def _on_connection(self) -> None:
        while self._server is not None and self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            self._buffers[socket] = bytearray()
            socket.readyRead.connect(lambda s=socket: self._on_ready_read(s))
            socket.disconnected.connect(lambda s=socket: self._forget(s))
            self._on_ready_read(socket)

    def _forget(self, socket: QLocalSocket) -> None:
        if self._buffers.pop(socket, None) is not None:
            socket.deleteLater()

    def _on_ready_read(self, socket: QLocalSocket) -> None:
        buffer = self._buffers.get(socket)
        if buffer is None:
            return
        buffer += bytes(socket.readAll().data())
        if len(buffer) > _MAX_MESSAGE_BYTES:
            socket.abort()
            return
        if not buffer.endswith(b"\n"):
            return
        try:
            paths = json.loads(buffer)
        except ValueError:
            socket.abort()
            return
        buffer.clear()
        if not isinstance(paths, list):
            socket.abort()
            return
        socket.write(_ACK)
        socket.flush()
        self.files_received.emit([p for p in paths if isinstance(p, str)])
