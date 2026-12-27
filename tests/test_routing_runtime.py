"""Real hooks, ipset, iptables and SmartDNS inside a throwaway network namespace.

Skipped unless run as root with ip, ipset, iptables, dig and SmartDNS available.
A plain tun device stands in for WireGuard and a local server for upstream DNS,
so neither the host network nor any external service is touched.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_installer import FUNCTIONS
from test_smartdns_runtime import SMARTDNS


UPSTREAM = '''
import socket, struct
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("127.0.0.9", 53))
while True:
    query, client = s.recvfrom(4096)
    end = query.index(0, 12) + 5
    qtype = struct.unpack("!H", query[end - 4:end - 2])[0]
    address = {1: socket.inet_aton("192.0.2.7"), 28: b"\\x20\\x01\\x0d\\xb8" + bytes(11) + b"\\x07"}.get(qtype)
    reply = query[:2] + struct.pack("!5H", 0x8180, 1, 1 if address else 0, 0, 0) + query[12:end]
    if address:
        reply += b"\\xc0\\x0c" + struct.pack("!HHIH", qtype, 1, 300, len(address)) + address
    s.sendto(reply, client)
'''

SCENARIO = r'''
cd "$WORK"
HOOK_DIR="$WORK" SMARTDNS_CONF="$WORK/smartdns.conf" SMARTDNS_RULES="$WORK/rules.conf" STACK_MODE=ipv4 WG_IF=wgtest
ip link set lo up
python3 -I upstream.py & upstream=$!
dns=""
trap 'kill $upstream $dns 2>/dev/null || true' EXIT
systemctl() { :; }
export -f systemctl
start_dns() {
  if [ -n "$dns" ]; then kill "$dns"; wait "$dns" 2>/dev/null || true; fi
  sed -i -e 's/^server 1.1.1.1$/server 127.0.0.9/' -e '/^server 8.8.8.8$/d' \
    -e "s#/var/log/smartdns.log#$WORK/smartdns.log#" smartdns.conf
  "$SMARTDNS_BIN" -f -c "$WORK/smartdns.conf" -p "$WORK/smartdns.pid" >/dev/null 2>&1 &
  dns=$!
  local attempt
  for attempt in {1..50}; do
    if [ -n "$(dig @127.0.0.1 ready.example A +short +time=1 +tries=1 2>/dev/null | grep '^192')" ]; then return 0; fi
    sleep 0.1
  done
  return 1
}
lookup() { dig @127.0.0.1 "$1" "$2" +short +time=3 +tries=1; }
routed() { ipset test warp 192.0.2.7 >/dev/null 2>&1; }
tunnel_up() { ip tuntap add wgtest mode tun; ip address add 172.16.0.2/32 dev wgtest; ip link set wgtest up; bash -c "$(declare -f systemctl); source '$WORK/up'"; }
tunnel_down() { bash "$WORK/down"; ip link delete wgtest; }
step() { echo "STEP $1"; }

parse_services netflix,claude
write_wireguard_hooks >/dev/null
write_smartdns_conf >/dev/null
tunnel_up
start_dns

step resolve
[ "$(lookup www.netflix.com A)" = 192.0.2.7 ]
routed
[ -z "$(lookup www.netflix.com AAAA)" ]
[ -n "$(lookup www.example.org AAAA)" ]
check_policy_route 4 >/dev/null

step restart-keeps-routing
tunnel_down
[ -z "$(ip rule show | grep fwmark)" ]
tunnel_up
[ "$(lookup www.netflix.com A)" = 192.0.2.7 ]
routed

step unselected-service
ipset flush warp
[ "$(lookup www.disneyplus.com A)" = 192.0.2.7 ]
! routed || exit 1
[ "$(lookup claude.ai A)" = 192.0.2.7 ]
routed

step append-to-existing-config
printf 'bind 127.0.0.1:53\nserver 1.1.1.1\naddress /mine.example/198.51.100.9\nresponse-mode fastest-response\n' > smartdns.conf
SMARTDNS_PLAN=append
write_smartdns_conf >/dev/null
ipset flush warp
start_dns
[ "$(lookup mine.example A)" = 198.51.100.9 ]
[ "$(lookup claude.ai A)" = 192.0.2.7 ]
routed

step remove-previous
# Leftovers as left by older versions: hooks gone, rules still present.
ip rule add fwmark 7 table 251
iptables -t nat -A POSTROUTING -m mark --mark 7 -j MASQUERADE
sed -i -e 's/^MARK=.*/MARK="7"/' -e 's/^TABLE_ID=.*/TABLE_ID="251"/' up
remove_previous_setup
[ -z "$(ip rule show | grep fwmark)" ]
[ -z "$(iptables -t nat -S | grep MASQUERADE)" ]
[ -z "$(iptables -t mangle -S | grep fwmark)" ]
[ -z "$(ipset list -n)" ]
step done
'''


def supported():
    if os.geteuid() != 0 or not SMARTDNS:
        return False
    if any(shutil.which(tool) is None for tool in ("ip", "ipset", "iptables", "dig", "unshare")):
        return False
    probe = ("ip tuntap add probe mode tun && ipset create probe hash:ip && "
             "iptables -t mangle -A OUTPUT -m set --match-set probe dst -j MARK --set-mark 1")
    return subprocess.run(["unshare", "-n", "sh", "-c", probe], capture_output=True).returncode == 0


@unittest.skipUnless(supported(), "Needs root, network namespaces, ipset, iptables, dig and SmartDNS")
class RoutingRuntimeTests(unittest.TestCase):
    def test_routing_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "upstream.py").write_text(UPSTREAM)
            result = subprocess.run(
                ["unshare", "-n", "bash", "-c", FUNCTIONS + "\n" + SCENARIO], text=True,
                capture_output=True, timeout=50,
                env={**os.environ, "WORK": directory, "SMARTDNS_BIN": SMARTDNS},
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("STEP done", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
