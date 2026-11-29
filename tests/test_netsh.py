"""Saídas de exemplo montadas no formato do netsh (nomes e MACs fictícios)."""

import unittest
from unittest import mock

from wifimon import netsh

EN_CONNECTED = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Realtek 8852CE WiFi 6E PCI-E NIC
    GUID                   : 11111111-2222-3333-4444-555555555555
    Physical address       : aa:bb:cc:00:00:01
    State                  : connected
    SSID                   : Casa
    BSSID                  : AA:BB:CC:00:00:02
    Network type           : Infrastructure
    Radio type             : 802.11ac
    Authentication         : WPA2-Personal
    Cipher                 : CCMP
    Connection mode        : Auto Connect
    Channel                : 44
    Receive rate (Mbps)    : 866.7
    Transmit rate (Mbps)   : 780
    Signal                 : 82%
    Profile                : Casa

    Hosted network status  : Not available
"""

PT_CONNECTED = """
Há 1 interface no sistema:

    Nome                   : Wi-Fi
    Descrição              : Intel(R) Wi-Fi 6 AX201 160MHz
    GUID                   : 11111111-2222-3333-4444-555555555555
    Endereço físico        : aa:bb:cc:00:00:01
    Estado                 : conectado
    SSID                   : Casa-PC
    BSSID                  : aa:bb:cc:00:00:03
    Tipo de rede           : Infraestrutura
    Tipo de rádio          : 802.11n
    Autenticação           : WPA2-Personal
    Criptografia           : CCMP
    Modo de conexão        : Conexão Automática
    Canal                  : 6
    Taxa de recepção (Mbps)    : 144,4
    Taxa de transmissão (Mbps) : 72,2
    Sinal                  : 45%
    Perfil                 : Casa-PC

    Status da rede hospedada : Não disponível
"""

# Formato do Windows 11: "AP BSSID", linha de banda e RSSI.
WIN11_CONNECTED = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Wireless adapter
    GUID                   : 11111111-2222-3333-4444-555555555555
    Physical address       : aa:bb:cc:00:00:01
    Interface type         : Primary
    State                  : connected
    SSID                   : Casa
    AP BSSID               : aa:bb:cc:00:00:02
    Band                   : 6 GHz
    Channel                : 5
    Network type           : Infrastructure
    Radio type             : 802.11ax
    Authentication         : WPA3-Personal
    Cipher                 : CCMP
    Connection mode        : Profile
    Receive rate (Mbps)    : 1201
    Transmit rate (Mbps)   : 1201
    Signal                 : 90%
    Rssi                   : -49
    Profile                : Casa
"""

EN_DISCONNECTED = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Realtek 8852CE WiFi 6E PCI-E NIC
    GUID                   : 11111111-2222-3333-4444-555555555555
    Physical address       : aa:bb:cc:00:00:01
    State                  : disconnected
    Radio status           : Hardware On
                             Software On

    Hosted network status  : Not available
"""

EN_NETWORKS = """
Interface name : Wi-Fi
There are 3 networks currently visible.

SSID 1 :
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : aa:bb:cc:00:00:09
         Signal             : 36%
         Radio type         : 802.11ac
         Channel            : 124
         Basic rates (Mbps) : 6 12 24

SSID 2 : Casa
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : aa:bb:cc:00:00:02
         Signal             : 40%
         Radio type         : 802.11ac
         Channel            : 44
         Basic rates (Mbps) : 6
         Other rates (Mbps) : 9 12 18 24
    BSSID 2                 : aa:bb:cc:00:00:04
         Signal             : 88%
         Radio type         : 802.11ax
         Channel            : 1
         Basic rates (Mbps) : 1 2 5.5 11

SSID 3 : Casa-PC
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : aa:bb:cc:00:00:03
         Signal             : 70%
         Radio type         : 802.11n
         Channel            : 6
"""

PT_NETWORKS = """
Nome da interface : Wi-Fi
Há 2 redes visíveis no momento.

SSID 1 : Casa
    Tipo de rede            : Infraestrutura
    Autenticação            : WPA2-Personal
    Criptografia            : CCMP
    BSSID 1                 : aa:bb:cc:00:00:02
         Sinal              : 55%
         Tipo de rádio      : 802.11ac
         Canal              : 44
         Taxas básicas (Mbps) : 6 12 24

SSID 2 : Casa-PC
    Tipo de rede            : Infraestrutura
    Autenticação            : WPA2-Personal
    Criptografia            : CCMP
    BSSID 1                 : aa:bb:cc:00:00:03
         Sinal              : 99%
         Tipo de rádio      : 802.11n
         Canal              : 6
"""


class InterfaceTests(unittest.TestCase):
    def test_english(self):
        [iface] = netsh.parse_interfaces(EN_CONNECTED)
        self.assertEqual(iface, netsh.Interface(
            "Wi-Fi", "Casa", "aa:bb:cc:00:00:02", 44, "5 GHz", 82, 866.7, 780.0))
        self.assertTrue(iface.connected)
        self.assertEqual(iface.dbm, -59)

    def test_portuguese(self):
        [iface] = netsh.parse_interfaces(PT_CONNECTED)
        self.assertEqual(iface, netsh.Interface(
            "Wi-Fi", "Casa-PC", "aa:bb:cc:00:00:03", 6, "2.4 GHz", 45, 144.4, 72.2))
        self.assertEqual(iface.dbm, -77.5)

    def test_windows_11_with_band(self):
        [iface] = netsh.parse_interfaces(WIN11_CONNECTED)
        self.assertEqual(
            (iface.ssid, iface.band, iface.channel, iface.signal,
             iface.rx_mbps, iface.tx_mbps),
            ("Casa", "6 GHz", 5, 90, 1201.0, 1201.0))

    def test_disconnected(self):
        [iface] = netsh.parse_interfaces(EN_DISCONNECTED)
        self.assertEqual(iface.name, "Wi-Fi")
        self.assertFalse(iface.connected)
        self.assertIsNone(iface.dbm)

    def test_two_adapters(self):
        second = EN_CONNECTED.split("system:\n")[1].replace("Wi-Fi\n", "Wi-Fi 2\n")
        first = EN_DISCONNECTED.split("    Hosted")[0]
        ifaces = netsh.parse_interfaces(first + second)
        self.assertEqual([(i.name, i.connected) for i in ifaces],
                         [("Wi-Fi", False), ("Wi-Fi 2", True)])

    def test_no_adapter(self):
        self.assertEqual(netsh.parse_interfaces(
            "There is no wireless interface on the system."), [])
        self.assertEqual(netsh.parse_interfaces(""), [])


class NetworkTests(unittest.TestCase):
    def test_english(self):
        networks = netsh.parse_networks(EN_NETWORKS)
        self.assertEqual([(n.ssid, n.signal, n.channel) for n in networks], [
            ("", 36, 124), ("Casa", 40, 44), ("Casa", 88, 1), ("Casa-PC", 70, 6)])
        best = netsh.best_dbm_by_ssid(networks)
        self.assertEqual((best["Casa"], best["Casa-PC"]), (-56, -65))

    def test_portuguese(self):
        best = netsh.best_dbm_by_ssid(netsh.parse_networks(PT_NETWORKS))
        self.assertEqual(best, {"Casa": -72.5, "Casa-PC": -50.5})

    def test_empty(self):
        self.assertEqual(netsh.parse_networks(""), [])

    def test_accented_ssid_is_repaired(self):
        self.assertEqual(netsh.fix_ssid("EscritÃ³rio"), "Escritório")
        self.assertEqual(netsh.fix_ssid("Escritório"), "Escritório")


def fake_popen(code, output):
    process = mock.MagicMock(returncode=code)
    process.__enter__.return_value = process
    process.communicate.return_value = (output.encode(), b"")
    return mock.patch("subprocess.Popen", return_value=process)


class CommandTests(unittest.TestCase):
    def test_connect_command(self):
        with fake_popen(0, "ok") as popen:
            netsh.connect("Meu Perfil", "Casa-PC")
        self.assertEqual(popen.call_args.args[0], [
            "netsh", "wlan", "connect", "name=Meu Perfil", "ssid=Casa-PC"])

    def test_failure_becomes_netsh_error(self):
        with fake_popen(1, "The Wireless AutoConfig Service\n is not running."):
            with self.assertRaisesRegex(netsh.NetshError, "Service is not running"):
                netsh.read_interfaces()

    def test_missing_netsh_becomes_netsh_error(self):
        with mock.patch("subprocess.Popen", side_effect=FileNotFoundError):
            with self.assertRaises(netsh.NetshError):
                netsh.scan_networks()

    def test_no_adapter_becomes_netsh_error(self):
        with fake_popen(0, "There is no wireless interface on the system."):
            with self.assertRaisesRegex(netsh.NetshError, "nenhum adaptador"):
                netsh.read_interfaces()


if __name__ == "__main__":
    unittest.main()
