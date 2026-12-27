"""Tests for the standalone tools. No network access, nothing is installed."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest


ROOT = Path(__file__).resolve().parents[1]


def load_register():
    # requests is only needed for the real API call.
    sys.modules.setdefault("requests", types.ModuleType("requests"))
    spec = importlib.util.spec_from_file_location("warp_register", ROOT / "registeer/warp-register.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RegisterTests(unittest.TestCase):
    def config(self, host):
        return {"client_id": "AQID", "interface": {"addresses": {"v4": "172.16.0.2", "v6": "2001:db8::2"}},
                "peers": [{"public_key": "pub", "endpoint": {"host": host}}]}

    def test_endpoint_port_is_not_duplicated(self):
        register = load_register()
        for host in ("engage.example:2408", "engage.example"):
            with self.subTest(host=host):
                output = register.generate_wg_config(self.config(host), "key")
                self.assertIn("Endpoint = engage.example:2408\n", output)

    def test_config_is_private_and_never_overwritten(self):
        register = load_register()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wgcf.conf"
            register.save_wg_config("one", path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                register.save_wg_config("two", path)
            self.assertEqual(path.read_text(), "one")


class SwitchTests(unittest.TestCase):
    def run_switch(self, code):
        return subprocess.run(["bash", "-c", f"source '{ROOT}/switch.sh'\n{code}"],
                              text=True, capture_output=True, timeout=10)

    def test_region(self):
        for url, region in (("", "us"), ("https://www.netflix.com/sg/title/1", "sg"),
                            ("https://www.netflix.com/hk-en/title/1", "hk")):
            with self.subTest(url=url):
                self.assertEqual(self.run_switch(f"region_from_redirect '{url}'").stdout.strip(), region)

    def test_backoff_and_recovery(self):
        result = self.run_switch('''
RETRY_MIN=10 RETRY_MAX=30 CHECK_INTERVAL=120 n=0
netflix_available() { n=$((n + 1)); [ "$n" = 5 ]; }
reconnect() { :; }
log() { :; }
notify() { echo "notify $1"; }
sleep() { echo "sleep $1"; [ "$1" != 120 ] || exit 0; }
main
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[:4], ["sleep 10", "sleep 20", "sleep 30", "sleep 30"])
        self.assertIn("after 4 reconnect(s)", lines[4])


class RoutingIdTests(unittest.TestCase):
    def test_validation_and_value(self):
        with tempfile.TemporaryDirectory() as directory:
            nft = Path(directory) / "nft"
            nft.write_text("#!/bin/sh\ncat\n")
            nft.chmod(0o755)

            def run(value):
                return subprocess.run(["bash", str(ROOT / "nft-routingid.sh"), value], text=True,
                                      capture_output=True, env={"PATH": f"{directory}:/usr/bin:/bin"})
            for value in ("", "1,2", "1,2,256", "1,2,3,4", "a,b,c"):
                with self.subTest(value=value):
                    self.assertNotEqual(run(value).returncode, 0)
            result = run("1, 2, 3")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("set 66051 counter", result.stdout)
            self.assertIn("162.159.192.0/24", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
