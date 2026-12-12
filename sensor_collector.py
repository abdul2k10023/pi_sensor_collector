#!/usr/bin/env python3
"""Collect ten raw moisture charge times per DATA v2 batch via OTBR DNS-SD discovery."""

import argparse
import ipaddress
import logging
from logging.handlers import RotatingFileHandler
import queue
import re
import secrets
import sqlite3
import socket
import time
from dataclasses import dataclass
from decimal import Decimal

PORT = 4242
SERVICE_TYPE = "_moisture._udp.local."
MIN_INTERVAL_MS = 1000
MAX_INTERVAL_MS = 1_200_000
OPEN_RETRY = 5
REPORT_GRACE = 120  # Two minutes beyond each sensor's announced interval.
SESSION_TTL = MAX_INTERVAL_MS / 1000 + REPORT_GRACE + 60
MAX_U32 = (1 << 32) - 1
MAX_NODES = 64
SERVICE_NAME = re.compile(r"moist-([0-9a-f]{16})\._moisture\._udp\.local\.")
OPEN_ACK = re.compile(
    rb"OPEN_ACK version=2 request=(?P<request>[0-9]{1,10})"
    rb" session=(?P<session>[0-9]{1,10}) interval_ms=(?P<interval_ms>[0-9]{1,10})"
    rb" node=(?P<node>[0-9a-f]{16})"
)
DATA = re.compile(
    rb"DATA version=2 node=(?P<node>[0-9a-f]{16})"
    rb" session=(?P<session>[0-9]{1,10}) seq=(?P<seq>[0-9]{1,10})"
    rb" status=(?P<status>-?[0-9]{1,10})"
    rb" us=(?P<samples>-?[0-9]{1,5}(?:\.[0-9]{1,4})?(?:,-?[0-9]{1,5}(?:\.[0-9]{1,4})?){9})"
)


def peer_key(peer):
    address = ipaddress.IPv6Address(peer[0].split("%")[0])
    return address, peer[1], peer[3] if address.is_link_local else 0


@dataclass
class Session:
    peer: tuple
    request: int
    last_seen: float
    candidates: tuple
    service_name: str = ""
    session_id: int = 0
    last_sequence: int = 0
    opened: bool = False
    next_open: float = 0
    attempts: int = 0
    interval_ms: int = 0
    data_deadline: float = 0


class Collector:
    def __init__(self, sock, publisher=None):
        self.publisher = publisher
        self.sock = sock
        self.sessions = {}

    def discovered(self, node, peers, service_name, now):
        if not peers:
            return
        session = self.sessions.get(node)
        if session is None or peer_key(session.peer) not in {peer_key(p) for p in peers}:
            if session is None and len(self.sessions) >= MAX_NODES:
                logging.warning("Sensor capacity reached; ignoring %s", node)
                return
            session = Session(peers[0], secrets.randbelow(MAX_U32) + 1, now,
                              tuple(peers), service_name)
            self.sessions[node] = session
            logging.info("Discovered node=%s peer=[%s]:%s service=%s",
                         node, *session.peer[:2], service_name)
        else:
            session.candidates = tuple(peers)
            session.service_name = service_name or session.service_name

    def send(self, text, peer):
        try:
            self.sock.sendto(text.encode("ascii"), peer)
            return True
        except OSError as error:
            logging.warning("Send to [%s]:%s failed: %s", *peer[:2], error)
            return False

    def send_open(self, node, session, now):
        if session.attempts and session.attempts % 3 == 0:
            index = (session.attempts // 3) % len(session.candidates)
            session.peer = session.candidates[index]
        message = f"OPEN version=2 request={session.request}"
        self.send(message, session.peer)
        session.attempts += 1
        session.next_open = now + OPEN_RETRY
        logging.info("OPEN node=%s attempt=%d peer=[%s]:%s",
                     node, session.attempts, *session.peer[:2])

    def tick(self, now):
        for node, session in list(self.sessions.items()):
            if not session.service_name and now - session.last_seen >= SESSION_TTL:
                del self.sessions[node]
                continue
            if session.opened and now >= session.data_deadline:
                session.opened = False
                session.attempts = 0
                session.next_open = now
                # Bound repeated recovery cycles even when OPEN_ACK arrives but
                # DATA remains missing. Duplicate ACKs never extend this deadline.
                session.data_deadline = now + session.interval_ms / 1000 + REPORT_GRACE
                logging.warning("No recent DATA from %s; reopening session", node)
            if not session.opened and now >= session.next_open:
                self.send_open(node, session, now)

    def receive(self, packet, peer, now):
        opened = OPEN_ACK.fullmatch(packet)
        message = opened or DATA.fullmatch(packet)
        if message is None:
            if packet == b"ERROR busy":
                logging.warning("Sensor at [%s]:%s belongs to another receiver session", *peer[:2])
            return
        node = message["node"].decode("ascii")
        session = self.sessions.get(node)
        session_id = int(message["session"])
        if (session is None or peer_key(session.peer) != peer_key(peer)
                or not 0 < session_id <= MAX_U32):
            return
        if opened:
            interval_ms = int(opened["interval_ms"])
            if not MIN_INTERVAL_MS <= interval_ms <= MAX_INTERVAL_MS:
                return
            if int(opened["request"]) == session.request:
                if session.session_id != session_id:
                    session.last_sequence = 0
                    session.interval_ms = interval_ms
                    session.data_deadline = now + interval_ms / 1000 + REPORT_GRACE
                elif session.interval_ms != interval_ms:
                    return  # A fixed sensor interval cannot change mid-session.
                session.session_id = session_id
                session.opened = True
                session.attempts = 0
                session.last_seen = now
                logging.info("OPEN_ACK node=%s session=%d interval_ms=%d timeout_s=%g",
                             node, session_id, interval_ms, interval_ms / 1000 + REPORT_GRACE)
            return
        if session.session_id != session_id:
            # Recover a lost OPEN_ACK without changing the request or sample schedule.
            session.opened = False
            if now >= session.next_open:
                self.send_open(node, session, now)
            return
        sequence = int(message["seq"])
        status = int(message["status"])
        samples = [Decimal(value.decode("ascii")) for value in message["samples"].split(b",")]
        if (not 0 < sequence <= MAX_U32 or not -(1 << 31) <= status <= 0
                or any(value != -1 and (not 0 <= value <= 10000 or
                        value * 16 != (value * 16).to_integral_value()) for value in samples)
                or (status == 0 and -1 in samples)):
            return
        if sequence > session.last_sequence:
            if self.publisher is not None:
                try:
                    self.publisher.enqueue(node, session_id, sequence, status, samples)
                except sqlite3.Error:
                    logging.exception("Could not persist batch; waiting for sensor retry")
                    return
            logging.info("%s", packet.decode("ascii"))
            session.last_sequence = sequence
            session.data_deadline = now + session.interval_ms / 1000 + REPORT_GRACE
        self.send(f"DATA_ACK session={session_id} seq={sequence}", peer)
        session.opened = True
        session.last_seen = now


class DiscoveryListener:
    """Browser callbacks enqueue names; only the collector thread owns sessions."""

    def __init__(self, events):
        self.events = events

    def event(self, name, removed=False):
        if SERVICE_NAME.fullmatch(name):
            try:
                self.events.put_nowait((name, removed))
            except queue.Full:
                logging.warning("Discovery event queue full")

    def add_service(self, zeroconf, service_type, name):
        self.event(name)

    def update_service(self, zeroconf, service_type, name):
        self.event(name)

    def remove_service(self, zeroconf, service_type, name):
        self.event(name, removed=True)


def resolve_service(zeroconf, name):
    from zeroconf import IPVersion

    info = zeroconf.get_service_info(SERVICE_TYPE, name, timeout=500)
    if info is None or info.properties.get(b"version") != b"2" or not 0 < info.port <= 65535:
        return []
    peers = []
    for text in info.parsed_addresses(IPVersion.V6Only):
        address = ipaddress.IPv6Address(text.split("%")[0])
        # Thread devices should advertise routable OMR or mesh-local addresses.
        if address.is_link_local or address.is_multicast or address.is_unspecified or address.is_loopback:
            continue
        peers.append((str(address), info.port, 0, 0))
    return sorted(set(peers))


def discovery_interfaces(name):
    import ifaddr

    index = socket.if_nametoindex(name)
    interfaces = [index]
    for adapter in ifaddr.get_adapters():
        if name in (adapter.name, adapter.nice_name):
            interfaces.extend(ip.ip for ip in adapter.ips if isinstance(ip.ip, str))
    return interfaces


def collect(sock, zeroconf, events, publisher=None):
    collector = Collector(sock, publisher)
    services = {}
    while True:
        now = time.monotonic()
        while True:
            try:
                name, removed = events.get_nowait()
            except queue.Empty:
                break
            if removed:
                services.pop(name, None)
                node = SERVICE_NAME.fullmatch(name)[1]
                session = collector.sessions.get(node)
                if session and session.service_name == name:
                    session.service_name = ""  # Let inactive sessions expire normally.
                logging.info("Service removed: %s", name)
            elif name in services or len(services) < MAX_NODES:
                services[name] = now
        # Resolve at most one service per pass, keeping UDP processing responsive.
        for name, deadline in list(services.items()):
            if now >= deadline:
                peers = resolve_service(zeroconf, name)
                if peers:
                    collector.discovered(SERVICE_NAME.fullmatch(name)[1], peers, name, now)
                services[name] = now + (60 if peers else 5)
                break
        collector.tick(time.monotonic())
        try:
            packet, peer = sock.recvfrom(512)
        except socket.timeout:
            continue
        collector.receive(packet, peer, time.monotonic())


def main():
    parser = argparse.ArgumentParser(description="Collect SRP/DNS-SD Thread sensor batches")
    parser.add_argument("--interface", default="wpan0", help="Required Thread interface")
    parser.add_argument("--discovery-interface", default="wlan0", help="OTBR mDNS uplink")
    parser.add_argument("--log-file", help="Also append to a rotating log (5 MiB, three backups)")
    parser.add_argument("--push", action="store_true", help="Queue accepted batches for HTTPS delivery")
    args = parser.parse_args()
    handlers = [logging.StreamHandler()]
    if args.log_file:
        try:
            handlers.append(RotatingFileHandler(args.log_file, maxBytes=5 * 1024 * 1024,
                                               backupCount=3, encoding="utf-8"))
        except OSError as error:
            parser.exit(1, f"Collector log: {error}\n")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers)
    try:
        from zeroconf import IPVersion, ServiceBrowser, Zeroconf
    except ImportError:
        parser.exit(1, "Install discovery support: sudo apt-get install python3-zeroconf\n")
    browser = zeroconf = publisher = None
    try:
        socket.if_nametoindex(args.interface)
        zeroconf = Zeroconf(interfaces=discovery_interfaces(args.discovery_interface),
                            ip_version=IPVersion.All)
        events = queue.Queue(maxsize=128)
        browser = ServiceBrowser(zeroconf, SERVICE_TYPE, listener=DiscoveryListener(events))
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind(("::", PORT))
            sock.settimeout(0.5)
            logging.info("UDP [::]:%d; discovering version 2 %s on %s; Thread interface %s",
                         PORT, SERVICE_TYPE, args.discovery_interface, args.interface)
            if args.push:
                from push_batches import BatchPublisher
                publisher = BatchPublisher()
            collect(sock, zeroconf, events, publisher)
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError) as error:
        parser.exit(1, f"Collector: {error}\n")
    finally:
        if publisher is not None:
            publisher.close()
        if browser is not None:
            browser.cancel()
        if zeroconf is not None:
            zeroconf.close()


if __name__ == "__main__":
    main()
