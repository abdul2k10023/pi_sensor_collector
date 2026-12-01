import sys
import types
import unittest
from unittest.mock import patch

from sensor_collector import Collector, MAX_U32, REOPEN_AFTER, resolve_service

NODE = "0123456789abcdef"
NAME = f"moist-{NODE}._moisture._udp.local."
PEER = ("fd00::123", 4242, 0, 0)


class FakeSocket:
    def __init__(self):
        self.sent = []

    def sendto(self, packet, peer):
        self.sent.append((packet, peer))


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.sock = FakeSocket()
        self.collector = Collector(self.sock)
        self.collector.discovered(NODE, [PEER], NAME, 0)
        self.session = self.collector.sessions[NODE]

    def opened(self, session_id=123):
        packet = (f"OPEN_ACK version=1 request={self.session.request} "
                  f"session={session_id} interval_ms=300000 node={NODE}").encode()
        self.collector.receive(packet, PEER, 1)

    def data(self, node=NODE, session=123, seq=1, average_us=640, moisture_pct=42, status=0):
        return (f"DATA version=2 node={node} session={session} seq={seq} "
                f"status={status} average_us={average_us} moisture_pct={moisture_pct}").encode()

    def test_dns_discovery_opens_and_retries_same_request(self):
        self.collector.tick(0)
        self.collector.tick(4)
        self.assertEqual(len(self.sock.sent), 1)
        self.collector.tick(5)
        self.assertEqual(self.sock.sent[0], self.sock.sent[1])
        self.assertEqual(self.sock.sent[0][0],
                         f"OPEN version=1 request={self.session.request} interval_ms=300000".encode())

    def test_ack_stops_open_retries(self):
        self.opened()
        self.collector.tick(300)
        self.assertTrue(self.session.opened)
        self.assertEqual(self.sock.sent, [])

    def test_duplicate_data_acknowledged_but_logged_once(self):
        self.opened()
        with patch("sensor_collector.logging.info") as log:
            self.collector.receive(self.data(), PEER, 2)
            self.collector.receive(self.data(), PEER, 3)
        self.assertEqual(log.call_count, 1)
        self.assertEqual(self.sock.sent, [(b"DATA_ACK session=123 seq=1", PEER)] * 2)

    def test_lost_open_ack_requests_same_handshake_before_accepting_data(self):
        self.collector.tick(0)
        self.collector.receive(self.data(), PEER, 6)
        self.assertEqual(self.sock.sent[0], self.sock.sent[1])
        self.assertEqual(self.session.last_sequence, 0)
        self.opened()
        self.collector.receive(self.data(), PEER, 7)
        self.assertEqual(self.sock.sent[-1][0], b"DATA_ACK session=123 seq=1")

    def test_wrong_request_or_endpoint_rejected(self):
        wrong_request = (self.session.request % MAX_U32) + 1
        packet = (f"OPEN_ACK version=1 request={wrong_request} session=123 "
                  f"interval_ms=300000 node={NODE}").encode()
        self.collector.receive(packet, PEER, 1)
        self.assertFalse(self.session.opened)
        self.opened()
        self.collector.receive(self.data(), ("fd00::999", 4242, 0, 0), 2)
        self.assertEqual(self.sock.sent, [])

    def test_bad_values_not_acknowledged(self):
        self.opened()
        for packet in (self.data(seq=0), self.data(seq=MAX_U32 + 1),
                       self.data(status=1), self.data(status=-(1 << 31) - 1),
                       self.data(average_us=-2), self.data(average_us=1 << 63),
                       self.data(moisture_pct=-2), self.data(moisture_pct=101),
                       self.data(average_us=-1, moisture_pct=-1),
                       self.data(status=-5, average_us=-1, moisture_pct=42),
                       self.data(moisture_pct=-1), self.data() + b" extra=1",
                       f"DATA version=1 node={NODE} session=123 seq=1 status=0 us=1,2,3,4,5".encode()):
            self.collector.receive(packet, PEER, 2)
        self.assertEqual(self.sock.sent, [])

    def test_partial_failure_with_valid_average_is_logged_and_acknowledged(self):
        self.opened()
        packet = self.data(status=-5)
        with patch("sensor_collector.logging.info") as log:
            self.collector.receive(packet, PEER, 2)
        log.assert_called_once_with("%s", packet.decode("ascii"))
        self.assertEqual(self.sock.sent[-1][0], b"DATA_ACK session=123 seq=1")

    def test_unavailable_values_with_error_are_acknowledged(self):
        self.opened()
        for seq, average_us, moisture_pct in ((1, -1, -1), (2, 640, -1)):
            with self.subTest(seq=seq):
                self.collector.receive(self.data(seq=seq, status=-22,
                                                average_us=average_us,
                                                moisture_pct=moisture_pct), PEER, seq + 1)
                self.assertEqual(self.sock.sent[-1][0],
                                 f"DATA_ACK session=123 seq={seq}".encode())

    def test_percentage_endpoints_are_valid(self):
        self.opened()
        for seq, average_us, moisture_pct in ((1, 0, 0), (2, 1450, 100)):
            self.collector.receive(self.data(seq=seq, average_us=average_us,
                                            moisture_pct=moisture_pct), PEER, seq + 1)
        self.assertEqual(len(self.sock.sent), 2)

    def test_new_session_resets_sequence(self):
        self.opened()
        self.collector.receive(self.data(seq=20), PEER, 2)
        self.opened(session_id=456)
        self.collector.receive(self.data(session=456), PEER, 3)
        self.assertEqual(self.session.last_sequence, 1)
        self.assertEqual(self.sock.sent[-1][0], b"DATA_ACK session=456 seq=1")

    def test_missing_reports_reopen_without_waiting_for_new_discovery(self):
        self.opened()
        self.collector.tick(REOPEN_AFTER + 2)
        self.assertFalse(self.session.opened)
        self.assertTrue(self.sock.sent[-1][0].startswith(b"OPEN "))

    def test_multiple_nodes_have_independent_sessions(self):
        other_node = "fedcba9876543210"
        other_peer = ("fd00::456", 4242, 0, 0)
        self.collector.discovered(other_node, [other_peer], "other service", 0)
        self.collector.tick(0)
        self.assertEqual({peer for packet, peer in self.sock.sent}, {PEER, other_peer})
        self.opened()
        self.assertFalse(self.collector.sessions[other_node].opened)

    def test_legacy_discovery_still_opens(self):
        collector = Collector(self.sock)
        collector.receive(f"DISCOVER version=1 node={NODE}".encode(), PEER, 0)
        collector.tick(0)
        self.assertTrue(self.sock.sent[-1][0].startswith(b"OPEN "))

    def test_resolver_uses_advertised_ipv6_and_port(self):
        class Info:
            port = 4242
            properties = {b"version": b"1"}

            def parsed_addresses(self, version):
                return ["fd00::123", "fe80::1", "::1", "ff03::1"]

        zc = types.SimpleNamespace(get_service_info=lambda *args, **kwargs: Info())
        module = types.SimpleNamespace(IPVersion=types.SimpleNamespace(V6Only=6))
        with patch.dict(sys.modules, zeroconf=module):
            self.assertEqual(resolve_service(zc, NAME), [PEER])


if __name__ == "__main__":
    unittest.main()
