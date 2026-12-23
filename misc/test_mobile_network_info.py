"""スマホ閲覧URLのNIC選択を検証する。"""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtNetwork import QHostAddress, QNetworkInterface

from src.network_info import get_local_ipv4_interfaces, get_mobile_score_url


def interface(name, label, addresses, *, virtual=False, up=True):
    flags = QNetworkInterface.InterfaceFlag
    interface_type = QNetworkInterface.InterfaceType
    return SimpleNamespace(
        name=lambda: name,
        humanReadableName=lambda: label,
        flags=lambda: flags.IsUp if up else flags(0),
        type=lambda: interface_type.Virtual if virtual else interface_type.Ethernet,
        addressEntries=lambda: [
            SimpleNamespace(ip=lambda address=address: QHostAddress(address)) for address in addresses
        ],
    )


class MobileNetworkInfoTests(unittest.TestCase):
    def test_up_interfaces_with_lan_ipv4_and_stable_identifiers(self):
        interfaces = [
            interface('vm', 'Virtual', ['10.0.0.2'], virtual=True),
            interface('wifi', 'Wi-Fi', ['fe80::1', '169.254.3.1', '127.0.0.1', '192.168.1.7']),
            interface('down', 'Disconnected', ['192.168.1.4'], up=False),
        ]
        with patch('src.network_info.QNetworkInterface.allInterfaces', return_value=interfaces):
            found = get_local_ipv4_interfaces()
            self.assertEqual([(nic.name, nic.label) for nic in found], [('wifi', 'Wi-Fi'), ('vm', 'Virtual')])
            self.assertEqual(get_mobile_score_url(8787), 'http://192.168.1.7:8787/')
            self.assertEqual(get_mobile_score_url(9000, 'vm'), 'http://10.0.0.2:9000/')
            self.assertIsNone(get_mobile_score_url(8787, 'down'))

    def test_explicit_bind_address_reports_the_running_listener(self):
        self.assertEqual(get_mobile_score_url(3123, 'wifi', '127.0.0.1'), 'http://127.0.0.1:3123/')


class BackgroundMobileNetworkInfoTests(unittest.TestCase):
    def test_pending_old_selection_never_overwrites_new_address(self):
        from threading import Event
        from time import monotonic, sleep
        from src.network_info import MobileScoreURLDiscovery, NetworkInterface

        first_entered, first_release, second_entered, second_release = (Event() for _ in range(4))
        calls = []
        def query():
            calls.append(len(calls) + 1)
            if len(calls) == 1:
                first_entered.set()
                first_release.wait(2)
                return [NetworkInterface("wifi", "Wi-Fi", "192.168.1.7"),
                        NetworkInterface("vm", "Virtual", "10.0.0.1")]
            second_entered.set()
            second_release.wait(2)
            return [NetworkInterface("vm", "Virtual", "10.0.0.2")]

        discovery = MobileScoreURLDiscovery(enumerate_interfaces=query)
        try:
            self.assertIsNone(discovery.url(8787, "wifi"))
            self.assertTrue(first_entered.wait(1))
            self.assertIsNone(discovery.url(9000, "vm"))
            self.assertEqual(len(calls), 1)
            first_release.set()
            deadline = monotonic() + 1
            while not second_entered.is_set() and monotonic() < deadline:
                self.assertIsNone(discovery.url(9000, "vm"))
                sleep(.002)
            self.assertTrue(second_entered.is_set())
            self.assertIsNone(discovery.url(9000, "vm"))
            second_release.set()
            deadline = monotonic() + 1
            url = None
            while not url and monotonic() < deadline:
                url = discovery.url(9000, "vm")
                sleep(.002)
            self.assertEqual(url, "http://10.0.0.2:9000/")
            self.assertEqual(calls, [1, 2])
        finally:
            first_release.set()
            second_release.set()
            discovery.close()

    def test_fixed_bind_and_disable_do_not_wait_or_launch_a_second_lookup(self):
        from threading import Event
        from src.network_info import MobileScoreURLDiscovery
        entered, release, done = Event(), Event(), Event()
        calls = []
        def query():
            calls.append(True)
            entered.set()
            try:
                release.wait(2)
                raise OSError
            finally:
                done.set()

        discovery = MobileScoreURLDiscovery(enumerate_interfaces=query)
        self.addCleanup(release.set)
        self.assertEqual(discovery.url(9000, "missing", "127.0.0.1"), "http://127.0.0.1:9000/")
        self.assertEqual(calls, [])
        self.assertIsNone(discovery.url(9000))
        self.assertTrue(entered.wait(1))
        discovery.disable()
        discovery.close()
        self.assertFalse(done.is_set())
        self.assertIsNone(discovery.url(9000))
        self.assertEqual(calls, [True])
        release.set()
        self.assertTrue(done.wait(1))
