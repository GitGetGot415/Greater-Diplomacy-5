"""A deliberately small, opaque relay for Greater Diplomacy 5 matches.

This module is copied verbatim into a temporary VPS by the desktop client.  It
must therefore remain standard-library only and must not import the game.  It
does not decrypt or understand the real-time game protocol: it authenticates a
short-lived room, pairs an outbound host connection with an outbound player
connection, then copies bytes in both directions.

Run it on a relay machine with ``python3 realtime_relay_service.py DIGEST``,
where DIGEST is ``host_key_digest`` of the only host that may open a room.  The
provisioner uses port 443 so ordinary outbound home-network traffic works.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import socket
import struct
import sys
import threading
import time


MAX_CONTROL_BYTES = 16 * 1024
ROOM_IDLE_SECONDS = 60 * 60 * 12
# The relay closes the host's control connection after this long without a heartbeat.
CONTROL_SECONDS = 60.0
# These limits match JOIN_SECONDS and MAX_UNJOINED_CONNECTIONS in session.py, which this
# standalone file cannot import. A connection must send its full first request within this
# time, and the relay refuses new connections while this many have not.
IDENTIFY_SECONDS = 30.0
MAX_UNIDENTIFIED_CONNECTIONS = 64
# The same limits for players who sent a valid invite and wait for the host to answer.
PENDING_SECONDS = 30.0
MAX_PENDING_CLIENTS = 64
# How long the relay waits before it accepts again after the machine runs out of resources.
ACCEPT_RETRY_SECONDS = 0.5


def host_key_digest(host_key):
    """The form of the host key that the relay machine stores."""
    return hashlib.sha256(host_key.encode("utf-8")).hexdigest()


def _receive_exactly(connection, count, deadline=None):
    chunks = []
    while count:
        if deadline is not None:
            # A socket timeout applies to each read, so shorten it to the time left in total.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ConnectionError("The request took too long.")
            connection.settimeout(remaining)
        part = connection.recv(count)
        if not part:
            raise ConnectionError("Connection closed.")
        chunks.append(part)
        count -= len(part)
    return b"".join(chunks)


def read_control(connection, deadline=None):
    size = struct.unpack("!I", _receive_exactly(connection, 4, deadline))[0]
    if not 2 <= size <= MAX_CONTROL_BYTES:
        raise ValueError("Invalid relay control frame.")
    value = json.loads(_receive_exactly(connection, size, deadline).decode("utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("kind"), str):
        raise ValueError("Invalid relay control request.")
    return value


def send_control(connection, value):
    raw = json.dumps(value, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_CONTROL_BYTES:
        raise ValueError("Relay control response is too large.")
    connection.sendall(struct.pack("!I", len(raw)) + raw)


def _copy(source, destination):
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            destination.sendall(data)
    except OSError:
        pass
    finally:
        for connection in (source, destination):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass


def bridge(first, second):
    """Pipe two opaque streams until either side leaves."""
    threading.Thread(target=_copy, args=(first, second), daemon=True).start()
    threading.Thread(target=_copy, args=(second, first), daemon=True).start()


class Relay:
    def __init__(self, allowed_host_digest):
        self.allowed_host_digest = allowed_host_digest
        self.rooms = {}
        # (session, peer_id) -> (player connection, event set when the wait ends)
        self.pending = {}
        self.unidentified = 0
        self.lock = threading.RLock()

    def _valid_text(self, value):
        return isinstance(value, str) and 8 <= len(value) <= 128

    def _is_host(self, host_key):
        return secrets.compare_digest(host_key_digest(host_key), self.allowed_host_digest)

    def accept_connections(self, listener):
        """Serve every connection until the listener closes."""
        while listener.fileno() != -1:
            connection = None
            try:
                connection, _ = listener.accept()
                threading.Thread(target=self.serve, args=(connection,), daemon=True).start()
            except (OSError, RuntimeError):
                # The machine is out of file descriptors or threads. An uncaught error here
                # would stop the relay and drop every joined player.
                if connection:
                    connection.close()
                time.sleep(ACCEPT_RETRY_SECONDS)

    def _read_first_request(self, connection):
        with self.lock:
            if self.unidentified >= MAX_UNIDENTIFIED_CONNECTIONS:
                raise ConnectionError("Too many connections have not identified themselves.")
            self.unidentified += 1
        try:
            return read_control(connection, time.monotonic() + IDENTIFY_SECONDS)
        finally:
            with self.lock:
                self.unidentified -= 1

    def serve(self, connection):
        try:
            request = self._read_first_request(connection)
            connection.settimeout(CONTROL_SECONDS)
            kind = request["kind"]
            if kind == "host_register":
                self._host_register(connection, request)
                return  # The control socket is owned by its reader.
            if kind == "client_connect":
                self._client_connect(connection, request)
                return  # Paired with a host peer, or closed.
            if kind == "host_peer":
                self._host_peer(connection, request)
                return  # bridge now owns the socket.
            send_control(connection, {"ok": False, "error": "Unknown relay request."})
        except (ConnectionError, OSError, ValueError, json.JSONDecodeError):
            try:
                connection.close()
            except OSError:
                pass

    def _host_register(self, connection, request):
        session, host_key, join_key = request.get("session"), request.get("host_key"), request.get("join_key")
        if not all(self._valid_text(value) for value in (session, host_key, join_key)):
            send_control(connection, {"ok": False, "error": "Invalid room registration."})
            connection.close(); return
        if not self._is_host(host_key):
            send_control(connection, {"ok": False, "error": "This relay belongs to another host."})
            connection.close(); return
        with self.lock:
            self.rooms[session] = {"join_key": join_key, "control": connection,
                                   "send_lock": threading.Lock(), "last_seen": time.monotonic()}
        send_control(connection, {"ok": True, "type": "registered"})
        try:
            while True:
                # A tiny host heartbeat detects a dropped control connection.
                message = read_control(connection)
                if message.get("kind") != "heartbeat":
                    raise ValueError("Unexpected host control message.")
                with self.lock:
                    room = self.rooms.get(session)
                    if room and room["control"] is connection:
                        room["last_seen"] = time.monotonic()
                        send_lock = room["send_lock"]
                    else:
                        send_lock = None
                if send_lock is None:
                    raise ConnectionError("Relay room was replaced.")
                with send_lock:
                    send_control(connection, {"ok": True, "type": "heartbeat"})
        except (ConnectionError, OSError, ValueError, json.JSONDecodeError):
            with self.lock:
                room = self.rooms.get(session)
                if room and room["control"] is connection:
                    self.rooms.pop(session, None)
                    # No host can answer these players now, so end their waits.
                    for (waiting_session, _), (_, wait_ended) in self.pending.items():
                        if waiting_session == session:
                            wait_ended.set()
        finally:
            try: connection.close()
            except OSError: pass

    def _client_connect(self, connection, request):
        session, join_key = request.get("session"), request.get("join_key")
        if not all(self._valid_text(value) for value in (session, join_key)):
            send_control(connection, {"ok": False, "error": "Invalid relay invite."})
            connection.close(); return
        with self.lock:
            room = self.rooms.get(session)
            if (not room or room["join_key"] != join_key
                    or time.monotonic() - room["last_seen"] > ROOM_IDLE_SECONDS):
                send_control(connection, {"ok": False, "error": "The host relay room is not available."})
                connection.close(); return
            if len(self.pending) >= MAX_PENDING_CLIENTS:
                send_control(connection, {"ok": False, "error": "Too many players are waiting to join."})
                connection.close(); return
            peer_id = secrets.token_urlsafe(18)
            wait_ended = threading.Event()
            self.pending[(session, peer_id)] = connection, wait_ended
            # Finish the relay control exchange before notifying the host.  As
            # soon as a host peer is paired, this socket becomes opaque inner
            # TLS bytes and no further relay frame may be written to it.
            try:
                send_control(connection, {"ok": True, "type": "waiting"})
                with room["send_lock"]:
                    send_control(room["control"], {"type": "peer", "peer_id": peer_id})
            except OSError:
                self.pending.pop((session, peer_id), None)
                connection.close(); return
        wait_ended.wait(PENDING_SECONDS)
        with self.lock:
            unanswered = self.pending.pop((session, peer_id), None)
        if unanswered:
            connection.close()

    def _host_peer(self, connection, request):
        session, host_key, peer_id = request.get("session"), request.get("host_key"), request.get("peer_id")
        if not all(self._valid_text(value) for value in (session, host_key, peer_id)):
            send_control(connection, {"ok": False, "error": "Invalid relay peer request."})
            connection.close(); return
        with self.lock:
            # Check the host before taking the player, so a refused request leaves the player waiting.
            waiting = self.pending.pop((session, peer_id), None) if self._is_host(host_key) else None
            if waiting is None:
                send_control(connection, {"ok": False, "error": "Relay peer is no longer waiting."})
                connection.close(); return
        client, wait_ended = waiting
        wait_ended.set()
        try:
            send_control(connection, {"ok": True, "type": "paired"})
        except OSError:
            client.close()
            raise
        # The setup handshake has a timeout; an idle Diplomacy turn may last
        # hours, so the opaque game stream itself must not inherit it.
        connection.settimeout(None)
        client.settimeout(None)
        bridge(connection, client)


def main():
    relay = Relay(sys.argv[1])
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("0.0.0.0", 443))
    listener.listen(64)
    relay.accept_connections(listener)


if __name__ == "__main__":
    main()
