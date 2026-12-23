"""スマホ閲覧URLに使うローカルNICとIPv4アドレス。"""

from dataclasses import dataclass
from ipaddress import IPv4Address

from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface
from stream_helper_core.network_info import IPv4Discovery


@dataclass(frozen=True)
class NetworkInterface:
    name: str
    label: str
    address: str


def get_local_ipv4_interfaces() -> list[NetworkInterface]:
    """稼働中のNICを列挙し、複数アドレスがある場合はLAN向けIPv4を優先する。"""
    flags = QNetworkInterface.InterfaceFlag
    candidates = []
    for nic in QNetworkInterface.allInterfaces():
        if not nic.flags() & flags.IsUp or nic.flags() & flags.IsLoopBack:
            continue
        for entry in nic.addressEntries():
            address = entry.ip()
            if address.protocol() != QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                continue
            ip = IPv4Address(address.toIPv4Address())
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
                continue
            interface = NetworkInterface(nic.name(), nic.humanReadableName() or nic.name(), str(ip))
            virtual = nic.type() == QNetworkInterface.InterfaceType.Virtual
            candidates.append((not ip.is_private, virtual, int(ip), interface))
    candidates.sort(key=lambda item: item[:3])
    by_name = {}
    for *_, interface in candidates:
        by_name.setdefault(interface.name, interface)
    return list(by_name.values())


def get_mobile_score_url(
    port: int, interface_name: str = "", host: str = "0.0.0.0", *, interfaces=None,
) -> str | None:
    # NICは表示先の選択。特定のIPv4で待ち受けている場合は実際のアドレスを表示する。
    if host != "0.0.0.0":
        return f"http://{IPv4Address(host)}:{port}/"
    if interfaces is None:
        interfaces = get_local_ipv4_interfaces()
    for interface in interfaces:
        if not interface_name or interface.name == interface_name:
            return f"http://{interface.address}:{port}/"
    return None


class MobileScoreURLDiscovery:
    """UIのポーリングと、保存済みQt NIC識別子の選択を分離する。"""

    def __init__(self, *, enumerate_interfaces=get_local_ipv4_interfaces, **options):
        self._discovery = IPv4Discovery(enumerate_interfaces=enumerate_interfaces, **options)
        self._selection = None

    def disable(self):
        if self._selection is not None:
            self._selection = None
            self._discovery.poll(enabled=False)

    def url(self, port, interface_name="", host="0.0.0.0"):
        if host != "0.0.0.0":
            self.disable()
            return get_mobile_score_url(port, interface_name, host)
        key = port, interface_name
        interfaces = self._discovery.poll(refresh=key != self._selection)
        self._selection = key
        return get_mobile_score_url(port, interface_name, host, interfaces=interfaces)

    def close(self):
        self._discovery.close()
