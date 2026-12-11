import sys
import types
import unittest
from unittest.mock import patch

from sensor_collector import Collector, MAX_U32, REPORT_GRACE, resolve_service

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

    def opened(self, session_id=123, interval_ms=300000, now=1):
        packet = (f"OPEN_ACK version=2 request={self.session.request} "
                  f"session={session_id} interval_ms={interval_ms} node={NODE}").encode()
        self.collector.receive(packet, PEER, now)

    def data(self, node=NODE, session=123, seq=1, samples=None, status=0):
        if samples is None:
            samples = [62, 63, 61, 62, 63, 62, 61, 62, 63, 62]
        values = ",".join(map(str, samples))
        return (f"DATA version=2 node={node} session={session} seq={seq} "
                f"status={status} us={values}").encode()

    def test_dns_discovery_opens_and_retries_same_request(self):
        self.collector.tick(0)
        self.collector.tick(4)
        self.assertEqual(len(self.sock.sent), 1)
        self.collector.tick(5)
        self.assertEqual(self.sock.sent[0], self.sock.sent[1])
        self.assertEqual(self.sock.sent[0][0],
                         f"OPEN version=2 request={self.session.request}".encode())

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
        packet = (f"OPEN_ACK version=2 request={wrong_request} session=123 "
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
                       self.data(samples=[-2] + [10] * 9, status=-5),
                       self.data(samples=[10001] + [10] * 9),
                       self.data(samples=[-1] + [10] * 9),
                       self.data(samples=[10] * 9), self.data(samples=[10] * 11),
                       self.data() + b" extra=1",
                       f"DATA version=1 node={NODE} session=123 seq=1 status=0 us=1,2,3,4,5".encode(),
                       f"DATA version=2 node={NODE} session=123 seq=1 status=0 average_us=62 moisture_pct=2".encode()):
            self.collector.receive(packet, PEER, 2)
        self.assertEqual(self.sock.sent, [])

    def test_partial_failure_is_logged_and_acknowledged(self):
        self.opened()
        packet = self.data(status=-5, samples=[-1] + [62] * 9)
        with patch("sensor_collector.logging.info") as log:
            self.collector.receive(packet, PEER, 2)
        log.assert_called_once_with("%s", packet.decode("ascii"))
        self.assertEqual(self.sock.sent[-1][0], b"DATA_ACK session=123 seq=1")

    def test_all_failed_samples_with_error_are_acknowledged(self):
        self.opened()
        self.collector.receive(self.data(status=-5, samples=[-1] * 10), PEER, 2)
        self.assertEqual(self.sock.sent[-1][0], b"DATA_ACK session=123 seq=1")

    def test_raw_timing_endpoints_are_valid(self):
        self.opened()
        for seq, value in ((1, 0), (2, 10000)):
            self.collector.receive(self.data(seq=seq, samples=[value] * 10), PEER, seq + 1)
        self.assertEqual(len(self.sock.sent), 2)

    def test_thirty_second_interval_reopens_after_150_seconds_without_data(self):
        self.opened(interval_ms=30000)
        self.collector.receive(self.data(), PEER, 2)
        self.assertEqual(self.session.data_deadline, 152)
        self.collector.tick(151.9)
        self.assertTrue(self.session.opened)
        self.collector.tick(152)
        self.assertFalse(self.session.opened)

    def test_fractional_microseconds_preserve_16mhz_ticks(self):
        self.opened()
        values = ["0.0625", "0.1250", "0.1875", "8.0625", "8.1250",
                  "187.9375", "9999.9375", "10000.0000", "8", "0.0000"]
        packet = self.data(samples=values)
        with patch("sensor_collector.logging.info") as log:
            self.collector.receive(packet, PEER, 2)
        log.assert_called_once_with("%s", packet.decode("ascii"))
        self.assertEqual(self.sock.sent[-1][0], b"DATA_ACK session=123 seq=1")

    def test_invalid_fractional_microseconds_are_rejected(self):
        self.opened()
        for value in ("-0.0625", "8.0001", "8.01", "10000.0625", "8.06250", "nan"):
            self.collector.receive(self.data(samples=[value] + [8] * 9), PEER, 2)
        self.assertEqual(self.sock.sent, [])

    def test_new_session_resets_sequence(self):
        self.opened()
        self.collector.receive(self.data(seq=20), PEER, 2)
        self.opened(session_id=456)
        self.collector.receive(self.data(session=456), PEER, 3)
        self.assertEqual(self.session.last_sequence, 1)
        self.assertEqual(self.sock.sent[-1][0], b"DATA_ACK session=456 seq=1")

    def test_missing_reports_reopen_without_waiting_for_new_discovery(self):
        self.opened()
        self.collector.tick(300 + REPORT_GRACE + 2)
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

    def test_legacy_discovery_is_ignored(self):
        collector = Collector(self.sock)
        collector.receive(f"DISCOVER version=1 node={NODE}".encode(), PEER, 0)
        collector.tick(0)
        self.assertEqual(self.sock.sent, [])
        self.assertEqual(collector.sessions, {})

    def test_two_minute_sensor_reopens_at_four_minutes_after_data(self):
        self.opened(interval_ms=120000)
        self.collector.receive(self.data(), PEER, 2)
        self.sock.sent.clear()
        self.collector.tick(241.9)
        self.assertEqual(self.sock.sent, [])
        self.collector.tick(242)
        self.assertEqual(self.sock.sent[-1][0],
                         f"OPEN version=2 request={self.session.request}".encode())
        self.assertFalse(self.session.opened)

    def test_duplicate_ack_and_data_do_not_postpone_missing_data_recovery(self):
        self.opened(interval_ms=120000)
        self.collector.receive(self.data(), PEER, 2)
        self.opened(interval_ms=120000, now=200)
        self.collector.receive(self.data(), PEER, 220)
        self.assertEqual(self.session.data_deadline, 242)
        self.collector.tick(242)
        self.assertFalse(self.session.opened)
        self.opened(interval_ms=120000, now=243)
        self.collector.tick(244)
        self.assertTrue(self.session.opened)  # No immediate recovery loop.
        self.assertEqual(self.session.data_deadline, 482)

    def test_twenty_minute_interval_keeps_session_until_22_minute_deadline(self):
        self.opened(interval_ms=1200000)
        self.collector.receive(self.data(), PEER, 2)
        self.assertEqual(self.session.data_deadline, 1322)
        self.collector.tick(1202)
        self.assertTrue(self.session.opened)
        self.collector.tick(1321.9)
        self.assertTrue(self.session.opened)
        self.collector.tick(1322)
        self.assertFalse(self.session.opened)

    def test_discovery_gap_does_not_prune_twenty_minute_session_early(self):
        self.opened(interval_ms=1200000)
        self.collector.receive(self.data(), PEER, 2)
        self.session.service_name = None
        self.collector.tick(1202)
        self.assertIn(NODE, self.collector.sessions)
        self.assertTrue(self.session.opened)

    def test_invalid_interval_or_old_ack_does_not_open_session(self):
        for interval in (0, 999, 1200001, MAX_U32 + 1):
            self.opened(interval_ms=interval)
            self.assertFalse(self.session.opened)
        old_ack = (f"OPEN_ACK version=1 request={self.session.request} session=123 "
                   f"interval_ms=300000 node={NODE}").encode()
        self.collector.receive(old_ack, PEER, 1)
        self.assertFalse(self.session.opened)

    def test_each_sensor_has_its_own_interval(self):
        self.opened(interval_ms=120000)
        other_node = "fedcba9876543210"
        other_peer = ("fd00::456", 4242, 0, 0)
        self.collector.discovered(other_node, [other_peer], "other service", 0)
        other = self.collector.sessions[other_node]
        packet = (f"OPEN_ACK version=2 request={other.request} session=456 "
                  f"interval_ms=300000 node={other_node}").encode()
        self.collector.receive(packet, other_peer, 1)
        self.collector.tick(241)
        self.assertFalse(self.session.opened)
        self.assertTrue(other.opened)

    def test_new_session_learns_new_interval_and_restarts_deadline(self):
        self.opened(interval_ms=300000)
        self.collector.receive(self.data(seq=20), PEER, 2)
        self.opened(session_id=456, interval_ms=120000, now=100)
        self.assertEqual(self.session.interval_ms, 120000)
        self.assertEqual(self.session.data_deadline, 340)
        self.assertEqual(self.session.last_sequence, 0)

    def test_resolver_uses_advertised_ipv6_and_port(self):
        class Info:
            port = 4242
            properties = {b"version": b"2"}

            def parsed_addresses(self, version):
                return ["fd00::123", "fe80::1", "::1", "ff03::1"]

        zc = types.SimpleNamespace(get_service_info=lambda *args, **kwargs: Info())
        module = types.SimpleNamespace(IPVersion=types.SimpleNamespace(V6Only=6))
        with patch.dict(sys.modules, zeroconf=module):
            self.assertEqual(resolve_service(zc, NAME), [PEER])
            Info.properties = {b"version": b"1"}
            self.assertEqual(resolve_service(zc, NAME), [])


if __name__ == "__main__":
    unittest.main()
