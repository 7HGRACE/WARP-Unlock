"""Isolated configuration and failure-injection regressions; no installation."""
import os
import ipaddress
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "run.sh").read_text()
FUNCTIONS = SOURCE.rsplit('\ncase "${1:-install}" in', 1)[0]


def bash(code, directory):
    return subprocess.run(
        ["bash", "-c", FUNCTIONS + "\n" + code], cwd=directory,
        text=True, capture_output=True, timeout=10,
        env={**os.environ, "STACK_MODE": "dual"},
    )


# These fakes model external results, including commands that exit 0 on errors.
FAKES = r'''
systemctl() { [ "${FAIL:-}" != service ]; }
wg() {
  [ "${FAIL:-}" != wg ] || return 1
  if [ "${3:-}" = latest-handshakes ]; then
    if [ "${FAIL:-}" = handshake ]; then printf 'peer\t0\n'; else printf 'peer\t1700000000\n'; fi
  fi
}
dig() {
  [ "${FAIL:-}" != dig ] || return 1
  [ "${FAIL:-}" != dns-empty ] || return 0
  if [ "${FAIL:-}" = servfail ]; then
    echo ';; ->>HEADER<<- opcode: QUERY, status: SERVFAIL, id: 1'
    return 0
  fi
  echo ';; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 1'
  if [ "$3" = AAAA ]; then echo 'youtube.com. 60 IN AAAA 2001:db8::1'; else echo 'youtube.com. 60 IN A 192.0.2.1'; fi
}
ip() {
  [ "${FAIL:-}" != ip ] || return 1
  [ "${FAIL:-}" != route-empty ] || return 0
  if [[ " $* " == *' rule '* ]]; then
    if [ "${FAIL:-}" = wrong-mark ]; then echo '100: from all fwmark 0x3 lookup 250'; else echo '100: from all fwmark 0x2 lookup 250'; fi
  else
    if [ "${FAIL:-}" = wrong-interface ]; then echo 'default dev eth0'; else echo 'default dev wg'; fi
  fi
}
ipset() {
  [ "${FAIL:-}" != ipset ] || return 1
  if [ "${FAIL:-}" = ipset-missing ] && [ "$1" = test ]; then return 1; fi
}
iptables() { [ "${FAIL:-}" != firewall ]; }
ip6tables() { iptables "$@"; }
curl() {
  [ "${FAIL:-}" != curl ] || return 1
  [ "${FAIL:-}" != http-empty ] || return 0
  if [ "${FAIL:-}" = http-error ]; then echo '<html>HTTP error</html>'; return 0; fi
  # Ensure connection attempts have an overall timeout and reject HTTP errors.
  [[ " $* " == *' --max-time 20 '* ]] || return 1
  [[ " $* " == *' -fsS '* ]] || return 1
  if [ "$1" = -6 ]; then echo '2001:db8::2'; else echo '192.0.2.2'; fi
}
'''


class InstallerTests(unittest.TestCase):
    def test_single_stack_address_forms(self):
        forms = [
            "Address = 172.16.0.2/32, 2606:4700:110::2/128\n",
            "Address = 2606:4700:110::2/128,172.16.0.2/32\n",
            "Address = 172.16.0.2/32\nAddress = 2606:4700:110::2/128\n",
            "  Address\t= 172.16.0.2/32 , 2606:4700:110::2/128 # comment\n",
            "Address=172.16.0.2/32,2606:4700:110::2/128,172.16.0.3/32,2606:4700:110::3/128\n",
        ]
        for mode in ("ipv4", "ipv6"):
            for form in forms:
                with self.subTest(mode=mode, form=form), tempfile.TemporaryDirectory() as directory:
                    path = Path(directory)
                    profile = "[Interface]\nPrivateKey = test-key\n" + form + "[Peer]\nAllowedIPs = 0.0.0.0/0, ::/0\n"
                    (path / "input").write_text(profile)
                    result = bash(f'STACK_MODE={mode}\nfilter_wireguard_addresses input output', directory)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    output = (path / "output").read_text()
                    addresses = [item.strip() for line in output.splitlines() if line.startswith("Address =") for item in line.split("=", 1)[1].split(",")]
                    self.assertTrue(addresses)
                    self.assertTrue(all(ipaddress.ip_interface(item).version == (4 if mode == "ipv4" else 6) for item in addresses))
                    self.assertIn("PrivateKey = test-key", output)
                    self.assertIn("AllowedIPs = 0.0.0.0/0, ::/0", output)
                    self.assertEqual(len(addresses), 2 if form == forms[-1] else 1)

    def test_dual_and_plain_preserve_profile(self):
        profile = '[Interface]\nAddress = 172.16.0.2/32, 2606:4700:110::2/128\n'
        for mode in ("dual", "none"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                (path / "input").write_text(profile)
                result = bash(f'STACK_MODE={mode}\nfilter_wireguard_addresses input output', directory)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((path / "output").read_text(), profile)

    def test_generated_profiles_and_endpoint(self):
        for mode in ("dual", "ipv4", "ipv6", "none"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                (path / "account").touch()
                (path / "fixture").write_text('[Interface]\nPrivateKey = test\nAddress = 172.16.0.2/32, 2606:4700:110::2/128\nDNS = 1.1.1.1\n[Peer]\nPublicKey = test\nAllowedIPs = 0.0.0.0/0, ::/0\nEndpoint = old.example:2408\n')
                (path / "wgcf").write_text('#!/bin/bash\nwhile [ "$#" -gt 0 ]; do\n if [ "$1" = --profile ]; then cp fixture "$2"; exit; fi\n shift\ndone\nexit 1\n')
                (path / "wgcf").chmod(0o700)
                result = bash(f'''STACK_MODE={mode}
WG_DIR="$PWD"
WG_CONF="$PWD/wg.conf"
WGCF_ACCOUNT="$PWD/account"
WGCF_BIN="$PWD/wgcf"
WARP_ENDPOINT=162.159.193.1:2408
generate_warp_profile
install_warp_profile
''', directory)
                self.assertEqual(result.returncode, 0, result.stderr)
                output = (path / "wg.conf").read_text()
                self.assertEqual((path / "wg.conf").stat().st_mode & 0o777, 0o600)
                # No other file may keep a copy of the private key.
                self.assertEqual(sorted(item.name for item in path.iterdir()), ['account', 'fixture', 'wg.conf', 'wgcf'])
                self.assertIn('Endpoint = 162.159.193.1:2408', output)
                self.assertEqual('172.16.0.2/32' in output, mode != "ipv6")
                self.assertEqual('2606:4700:110::2/128' in output, mode != "ipv4")
                self.assertEqual('Table = off' in output, mode != "none")

    def test_smartdns_default_upstreams_all_modes(self):
        for mode in ("dual", "ipv4", "ipv6", "none"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                result = bash(f'''STACK_MODE={mode}
SMARTDNS_CONF="$PWD/smartdns.conf" SMARTDNS_RULES="$PWD/rules.conf"
# Avoid all fixed system paths used by the writer.
mkdir() {{ :; }}
touch() {{ :; }}
chmod() {{ :; }}
write_smartdns_conf
''', directory)
                self.assertEqual(result.returncode, 0, result.stderr)
                config = (Path(directory) / "smartdns.conf").read_text()
                self.assertIn(f"conf-file {directory}/rules.conf\n", config)
                config += (Path(directory) / "rules.conf").read_text()
                servers = [line.split() for line in config.splitlines() if line.startswith("server ")]
                self.assertEqual(servers, [["server", "1.1.1.1"], ["server", "8.8.8.8"]])
                self.assertNotIn('server-quic', config)
                self.assertNotIn('server-h3', config)
                self.assertNotIn('-bootstrap-dns', config)
                self.assertNotIn('-fallback', config)
                self.assertIn('dualstack-ip-selection no', config)
                self.assertIn('speed-check-mode none\n', config)
                self.assertEqual('response-mode first-ping\n' in config, mode != "none")
                self.assertEqual('cache-persist no\n' in config, mode != "none")
                self.assertEqual('ipset /youtube.com/' in config, mode != "none")

    def checks(self, mode="dual", failure="", main=False, all_fail=False):
        code = FAKES + f'\nSTACK_MODE={mode}\nFAIL={shlex.quote(failure)}\n'
        if all_fail:
            code += '\n' + '\n'.join(f'{name}() {{ return 1; }}' for name in ['systemctl', 'wg', 'dig', 'ip', 'ipset', 'iptables', 'ip6tables', 'curl'])
        if main:
            for name in ['require_root', 'select_stack_mode', 'detect_arch', 'apt_install_base', 'install_smartdns', 'check_ipv6_support', 'select_services', 'select_smartdns_mode', 'switch_system_dns', 'install_wgcf', 'generate_warp_profile', 'remove_previous_setup', 'install_warp_profile', 'configure_sysctl', 'write_smartdns_conf', 'write_wireguard_hooks', 'enable_services']:
                code += f'\n{name}() {{ :; }}'
            code += '\nmain\n'
        else:
            code += '\nrun_checks\n'
        with tempfile.TemporaryDirectory() as directory:
            return bash(code, directory)

    def test_checks_success_each_mode(self):
        for mode in ("dual", "ipv4", "ipv6", "none"):
            with self.subTest(mode=mode):
                result = self.checks(mode=mode, main=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('Done.', result.stdout)

    def test_each_critical_failure_blocks_done(self):
        for failure in ['service', 'wg', 'dig', 'servfail', 'dns-empty', 'ip', 'route-empty', 'wrong-mark', 'wrong-interface', 'ipset', 'ipset-missing', 'firewall', 'curl', 'http-empty', 'http-error', 'handshake']:
            with self.subTest(failure=failure):
                result = self.checks(failure=failure, main=True)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertNotIn('Done.', result.stdout)
                self.assertIn('verification failed', result.stderr)

    def test_all_external_checks_fail(self):
        for mode in ("dual", "ipv4", "ipv6", "none"):
            with self.subTest(mode=mode):
                result = self.checks(mode=mode, main=True, all_fail=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('Done.', result.stdout)
                self.assertIn('check(s) failed', result.stderr)

    def run_ok(self, code, directory="/"):
        result = bash(code, directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_service_parsing(self):
        cases = {
            "1": "disney", "2,3": "google netflix", "6 4  5": "tiktok chatgpt claude",
            "Claude, netflix,claude": "netflix claude",
            "a": "disney google netflix tiktok chatgpt claude",
            "all": "disney google netflix tiktok chatgpt claude",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                output = self.run_ok(f'parse_services {shlex.quote(text)}; echo "${{SELECTED_SERVICES[*]}}"')
                self.assertEqual(output.strip(), expected)
        for text in ("", "0", "7", "hulu", "1,hulu", "*"):
            with self.subTest(text=text):
                output = self.run_ok(f'parse_services {shlex.quote(text)} || echo "bad ${{SELECTED_SERVICES[*]}}"')
                self.assertEqual(output.strip(), "bad google netflix")

    def test_routing_rules_follow_selection(self):
        domains = {"disney": "disneyplus.com", "google": "youtube.com", "netflix": "netflix.com",
                   "tiktok": "tiktok.com", "chatgpt": "chatgpt.com", "claude": "claude.ai"}
        for mode in ("dual", "ipv4", "ipv6"):
            for service, domain in domains.items():
                with self.subTest(mode=mode, service=service):
                    lines = self.run_ok(f"STACK_MODE={mode}\nparse_services {service}\nwrite_routing_rules").splitlines()
                    self.assertEqual(f"ipset /{domain}/#4:warp" in lines, mode != "ipv6")
                    self.assertEqual(f"ipset /{domain}/#6:warp6" in lines, mode != "ipv4")
                    # IPv4-only mode must not leave a native IPv6 way around WARP.
                    self.assertEqual(f"address /{domain}/#6" in lines, mode == "ipv4")
                    for other in domains.values():
                        self.assertEqual(any(f"/{other}/" in line for line in lines), other == domain)
                    self.assertTrue(any("/cloudflare.com/" in line for line in lines))

    def test_ipv6_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            for scope in ("all", "default"):
                (Path(directory) / scope).mkdir()
                (Path(directory) / scope / "disable_ipv6").write_text("0\n")
            check = 'IPV6_PROC="$PWD"; check_ipv6_support; echo "MODE=$STACK_MODE"'
            self.assertIn("MODE=dual", self.run_ok(check, directory))
            (Path(directory) / "default/disable_ipv6").write_text("1\n")
            self.assertIn("MODE=ipv4", self.run_ok(check, directory))
            for mode in ("ipv6", "none"):
                self.assertNotEqual(bash(f"STACK_MODE={mode}\n{check}", directory).returncode, 0)

    def test_ra_interfaces_are_kept_before_forwarding(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, value in {"eth0": 1, "eth1": 0, "eth2.5": 2}.items():
                (Path(directory) / name).mkdir()
                (Path(directory) / name / "accept_ra").write_text(f"{value}\n")
            output = self.run_ok('''
ip() {
  if [ "$1" = -4 ]; then echo 'default via 192.0.2.1 dev eth0'; return; fi
  echo 'default via fe80::1 dev eth1 proto ra metric 100'
  echo 'default via fe80::1 dev eth2.5 proto ra metric 1024'
  echo 'default dev wg proto ra'
}
sysctl() { :; }
IPV6_PROC="$PWD"
SYSCTL_CONF="$PWD/sysctl"
configure_sysctl >/dev/null
cat sysctl
''', directory).splitlines()
            self.assertEqual(output[1:4], ["net/ipv6/conf/eth0/accept_ra=2", "net/ipv6/conf/eth2.5/accept_ra=2",
                                           "net.ipv6.conf.all.forwarding=1"])

    # Redirects every system path of the DNS code into the current directory.
    DNS_PATHS = '''
RESOLV_CONF="$PWD/resolv.conf" STATE_DIR="$PWD/state" NM_DNS_CONF="$PWD/nm/warp.conf"
DHCLIENT_HOOK="$PWD/dhclient/warp" DHCPCD_HOOK="$PWD/dhcpcd.enter-hook"
dhcpcd() { :; }
systemctl() { echo "$*" >> calls; }
'''

    def test_failure_restores_dns(self):
        for symlink in (True, False):
            with self.subTest(symlink=symlink), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                (path / "nm").mkdir()
                (path / "dhclient").mkdir()
                (path / "stub").write_text("nameserver 127.0.0.53\n")
                if symlink:
                    (path / "resolv.conf").symlink_to("stub")
                else:
                    (path / "resolv.conf").write_text("nameserver 9.9.9.9\n")
                result = bash(self.DNS_PATHS + '''
trap 'on_exit $?' EXIT
switch_system_dns
cp resolv.conf during; ls nm dhclient dhcpcd.enter-hook > hooks
false
''', directory)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("nameserver 127.0.0.1", (path / "during").read_text())
                self.assertEqual((path / "hooks").read_text().count("warp"), 2)
                self.assertEqual((path / "stub").read_text(), "nameserver 127.0.0.53\n")
                self.assertEqual((path / "resolv.conf").is_symlink(), symlink)
                self.assertEqual((path / "resolv.conf").read_text(), "nameserver 127.0.0.53\n" if symlink else "nameserver 9.9.9.9\n")
                self.assertFalse(list((path / "nm").iterdir()) + list((path / "dhclient").iterdir()))
                self.assertFalse((path / "dhcpcd.enter-hook").exists())
                calls = (path / "calls").read_text()
                self.assertIn("start systemd-resolved", calls)
                self.assertIn("disable --now smartdns", calls)

    SMARTDNS_PATHS = '''
SMARTDNS_CONF="$PWD/smartdns.conf" SMARTDNS_RULES="$PWD/rules.conf"
mkdir() { :; }
touch() { :; }
chmod() { :; }
systemctl() { return 1; }
dpkg-query() { echo " $SMARTDNS_CONF $(printf 'package default\\n' | md5sum | cut -d' ' -f1)"; }
'''

    def test_smartdns_config_detection(self):
        cases = [
            (None, "write"), ("", "write"), ("package default\n", "write"),
            ("server 1.1.1.1\nipset /ip.sb/#4:warp\n", "write"),
            ("server 1.1.1.1\n# STACK_MODE=none: no ipset routing rules are written.\n", "write"),
            ("server 9.9.9.9\n", "append"), ("ipset /ip.sb/mine\n", "append"),
            ("server 9.9.9.9\nconf-file RULES\n", "update"),
            ("server 9.9.9.9\n#conf-file RULES\n", "append"),
        ]
        for config, plan in cases:
            with self.subTest(config=config), tempfile.TemporaryDirectory() as directory:
                if config is not None:
                    (Path(directory) / "smartdns.conf").write_text(config.replace("RULES", f"{directory}/rules.conf"))
                output = self.run_ok(self.SMARTDNS_PATHS + 'SMARTDNS_MODE=append\nselect_smartdns_mode >&2\necho "$SMARTDNS_PLAN"', directory)
                self.assertEqual(output.strip(), plan)

    def test_plain_mode_keeps_existing_smartdns(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "smartdns.conf").write_text("server 9.9.9.9\n")
            output = self.run_ok(self.SMARTDNS_PATHS + 'STACK_MODE=none SMARTDNS_MODE=append\nselect_smartdns_mode >&2\necho "$SMARTDNS_PLAN"', directory)
            self.assertEqual(output.strip(), "manual")

    def test_existing_smartdns_append_and_manual(self):
        for bind, adds_bind in (("bind [::]:53", False), ("bind 127.0.0.1:53", False), ("bind :53", False),
                                ("bind 127.0.0.1:5353", True), ("bind 192.0.2.1:53", True)):
            with self.subTest(bind=bind), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                original = f"{bind}\nserver 9.9.9.9"  # no final newline
                (path / "smartdns.conf").write_text(original)
                code = self.SMARTDNS_PATHS + "SMARTDNS_MODE=append\nselect_smartdns_mode\nwrite_smartdns_conf\n"
                self.run_ok(code, directory)
                config = (path / "smartdns.conf").read_text()
                self.assertTrue(config.startswith(original + "\n"))
                self.assertIn(f"\nconf-file {directory}/rules.conf\n", config)
                self.assertEqual("\nbind 127.0.0.1:53\n# WARP" in config or "\nbind 127.0.0.1:53\nconf-file" in config, adds_bind)
                self.assertEqual([item.read_text() for item in path.glob("*.backup.*")], [original])
                # A second run only refreshes the rules and never appends twice.
                self.run_ok(code + "SELECTED_SERVICES=(claude)\nwrite_smartdns_conf", directory)
                self.assertEqual((path / "smartdns.conf").read_text(), config)
                self.assertIn("/claude.ai/", (path / "rules.conf").read_text())

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "smartdns.conf").write_text("server 9.9.9.9\n")
            self.run_ok(self.SMARTDNS_PATHS + "SMARTDNS_MODE=manual\nselect_smartdns_mode\nwrite_smartdns_conf", directory)
            self.assertEqual((path / "smartdns.conf").read_text(), "server 9.9.9.9\n")
            self.assertIn("/netflix.com/", (path / "rules.conf").read_text())

    def test_manual_mode_never_touches_dns(self):
        steps = ['require_root', 'select_stack_mode', 'check_ipv6_support', 'select_services', 'detect_arch',
                 'apt_install_base', 'install_smartdns', 'install_wgcf', 'generate_warp_profile', 'remove_previous_setup',
                 'install_warp_profile', 'configure_sysctl', 'write_smartdns_conf', 'write_wireguard_hooks']
        code = FAKES + '\n'.join(f'{name}() {{ :; }}' for name in steps) + '''
select_smartdns_mode() { SMARTDNS_PLAN=manual; }
switch_system_dns() { echo "CHANGED dns"; }
dig() { echo "CHANGED dig"; return 1; }
systemctl() { [[ "$*" != *smartdns* ]] || echo "CHANGED $*"; }
main
'''
        output = self.run_ok(code)
        self.assertNotIn("CHANGED", output)
        self.assertIn("Done.", output)
        self.assertIn("conf-file /etc/smartdns/warp-unlock.conf", output)

    def test_failure_restores_existing_smartdns(self):
        for existing in (True, False):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                (path / "resolv.conf").write_text("nameserver 127.0.0.1\n")
                (path / "smartdns.conf").write_text("original\n")
                result = bash(self.DNS_PATHS + f'''
EXISTING={int(existing)}
SMARTDNS_CONF="$PWD/smartdns.conf" SMARTDNS_RULES="$PWD/rules.conf"
mkdir() {{ [ "$2" = /etc/smartdns ] || command mkdir "$@"; }}
touch() {{ :; }}
chmod() {{ :; }}
systemctl() {{
  echo "$*" >> calls
  case "$1 ${{3:-}}" in "is-enabled smartdns"|"is-active smartdns") [ "$EXISTING" = 1 ] ;; is-*) return 1 ;; esac
}}
smartdns() {{ :; }}
trap 'on_exit $?' EXIT
install_smartdns
write_smartdns_conf
switch_system_dns
false
''', directory)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual((path / "resolv.conf").read_text(), "nameserver 127.0.0.1\n")
                self.assertEqual((path / "smartdns.conf").read_text(), "original\n")
                calls = (path / "calls").read_text().splitlines()
                stopped = calls.index("disable --now smartdns")
                self.assertEqual("enable smartdns" in calls[stopped:], existing)
                self.assertEqual("start smartdns" in calls[stopped:], existing)

    def test_rerun_keeps_original_dns_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "resolv.conf").write_text("nameserver 9.9.9.9\n")
            self.run_ok(self.DNS_PATHS + '''
switch_system_dns; [ "$DNS_ROLLBACK" = 1 ]
DNS_ROLLBACK=0
switch_system_dns; [ "$DNS_ROLLBACK" = 0 ]
''', directory)
            self.assertEqual((path / "state/resolv.conf").read_text(), "nameserver 9.9.9.9\n")
            self.assertEqual((path / "dhcpcd.enter-hook").read_text().count("WARP-Unlock"), 1)

    def test_download_failures_are_explained(self):
        for version, message in (("latest", "Failed to detect"), ("9.9.9", "Failed to download")):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                (Path(directory) / "wgcf").write_text("old")
                result = bash(f'curl() {{ return 22; }}\nWGCF_ARCH=amd64 WGCF_VERSION={version} WGCF_BIN="$PWD/wgcf"\ninstall_wgcf', directory)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual((Path(directory) / "wgcf").read_text(), "old")

    def test_early_stop_is_explained(self):
        steps = ['require_root', 'select_stack_mode', 'check_ipv6_support', 'select_services', 'select_smartdns_mode', 'detect_arch', 'install_smartdns']
        base = '\n'.join(f'{name}() {{ :; }}' for name in steps) + '\nwant_hooks() { return 0; }\nmkdir() { :; }\n'
        for apt, status, reason in (
            ('[[ "$*" != *ipset* ]]', 1, "apt-get install -y ipset iptables"),
            ('[[ "$*" != *ipset* ]] || kill -INT $$', 130, "interrupted by Ctrl+C"),
            ('[[ "$*" != *ipset* ]] || kill -HUP $$', 129, "terminal closed"),
        ):
            with self.subTest(reason=reason):
                # Newer bash reports the innermost command, so run apt-get as a real program.
                with tempfile.TemporaryDirectory() as directory:
                    tool = Path(directory) / "apt-get"
                    tool.write_text("#!/bin/bash\n" + apt.replace("$$", "$PPID") + "\n")
                    tool.chmod(0o755)
                    result = bash(base + 'PATH="$PWD:$PATH"\nmain', directory)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertIn("were not changed", result.stderr)

    def test_apt_cannot_read_the_piped_script(self):
        with tempfile.TemporaryDirectory() as directory:
            tool = Path(directory) / "apt-get"
            tool.write_text("#!/bin/bash\ncat >> stolen\n")
            tool.chmod(0o755)
            script = FUNCTIONS + '\nPATH="$PWD:$PATH"\nmkdir() { :; }\napt_install_base\necho AFTER\n'
            result = subprocess.run(["bash"], input=script, cwd=directory, text=True, capture_output=True,
                                    timeout=10, env={**os.environ, "STACK_MODE": "dual"})
            self.assertIn("AFTER", result.stdout)
            self.assertEqual((Path(directory) / "stolen").read_text(), "")

    def test_failed_download_changes_no_configuration(self):
        steps = ['remove_previous_setup', 'install_warp_profile', 'configure_sysctl', 'write_smartdns_conf',
                 'write_wireguard_hooks', 'switch_system_dns', 'enable_services', 'restore_system_dns']
        code = '\n'.join(f'{name}() {{ echo "CHANGED {name}"; }}' for name in steps)
        code += '\n' + '\n'.join(f'{name}() {{ :; }}' for name in
                                 ['require_root', 'check_ipv6_support', 'select_services', 'select_smartdns_mode', 'detect_arch', 'apt_install_base', 'install_smartdns'])
        result = bash(code + '\ninstall_wgcf() { exit 1; }\nmain', "/")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("CHANGED", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
