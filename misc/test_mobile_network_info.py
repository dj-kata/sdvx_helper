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
