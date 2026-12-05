#!/usr/bin/env python3
"""Find and lock the fastest LTE band setup on a Huawei B535 router."""

from __future__ import annotations

import argparse
import getpass
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from huawei_lte_api.Client import Client
from huawei_lte_api.Connection import Connection

__version__ = "0.1.0"

DEFAULT_HOST = "http://192.168.8.1/"
DEFAULT_BANDS = [1, 3, 7, 8, 20, 28, 38, 40]
DEFAULT_DL_URL = "http://speedtest.tele2.net/100MB.zip"
DEFAULT_UL_URL = "http://speedtest.tele2.net/upload.php"
BACKUP_DIR = Path.home() / ".b535-tune"

MODE_4G_ONLY = "03"
STATUS_CONNECTED = "901"
NETTYPE_LTE_CA = "101"


# --- bands ---------------------------------------------------------------

def band_mask(bands):
    """LTE band list -> bitmask used by the router (band N is bit N-1)."""
    mask = 0
    for b in bands:
        mask |= 1 << (b - 1)
    return mask


def mask_bands(mask_hex):
    mask = int(mask_hex, 16)
    if mask >= 0x7FFFFFFFFFFFFFFF:
        return []  # "all bands"
    return [b for b in range(1, 65) if mask >> (b - 1) & 1]


def parse_bands(text):
    """'3+7', '3,7' or 'B3+B7' -> [3, 7]."""
    bands = [int(x) for x in re.findall(r"\d+", text)]
    if not bands or any(not 1 <= b <= 64 for b in bands):
        raise argparse.ArgumentTypeError(f"not a band list: {text!r}")
    return sorted(set(bands))


def label(bands):
    return "+".join(f"B{b}" for b in bands) if bands else "all"


# --- speed test ----------------------------------------------------------

def parse_ping(output):
    """Average RTT (ms) and loss (%) from macOS or Linux ping output."""
    loss = re.search(r"([\d.]+)% packet loss", output)
    rtt = re.search(r"= [\d.]+/([\d.]+)/", output)
    return (float(rtt.group(1)) if rtt else None,
            float(loss.group(1)) if loss else 100.0)


def _transfer(curl_args, size_var, deadline):
    """Run curl back to back until the deadline; return bytes moved."""
    total = 0.0
    while (left := deadline - time.monotonic()) > 1:
        r = subprocess.run(
            ["curl", "-s", "--fail", "-o", os.devnull, "--max-time", f"{left:.0f}",
             "-w", f"%{{{size_var}}}", *curl_args],
            capture_output=True, text=True)
        try:
            total += float(r.stdout or 0)
        except ValueError:
            break
        if r.returncode not in (0, 28):  # 28 = hit --max-time, which is expected
            break
    return total


def _parallel(curl_args, size_var, seconds, streams):
    start = time.monotonic()
    deadline = start + seconds
    with ThreadPoolExecutor(streams) as pool:
        moved = sum(pool.map(lambda _: _transfer(curl_args, size_var, deadline), range(streams)))
    return moved * 8 / (time.monotonic() - start) / 1e6


def speed_test(dl_url, ul_url, seconds=12, streams=4):
    out = subprocess.run(["ping", "-c", "10", "-i", "0.3", "1.1.1.1"],
                         capture_output=True, text=True).stdout
    ping_ms, loss = parse_ping(out)
    down = _parallel([dl_url], "size_download", seconds, streams)

    fd, payload = tempfile.mkstemp()
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(os.urandom(50_000_000))
        up = _parallel(["-X", "POST", "--data-binary", f"@{payload}", ul_url],
                       "size_upload", max(6, seconds * 2 // 3), 2)
    finally:
        os.unlink(payload)
    return {"down": round(down, 1), "up": round(up, 1), "ping": ping_ms, "loss": loss}


def score(result, upload_weight):
    s = result.get("speed")
    if not s:
        return -1.0
    value = s["down"] + upload_weight * s["up"]
    return value / 2 if s["loss"] > 10 else value


# --- router --------------------------------------------------------------

def _num(value):
    m = re.search(r"-?\d+(\.\d+)?", str(value or ""))
    return float(m.group()) if m else None


class Router:
    def __init__(self, host, user, password):
        self.host = host
        self.conn = Connection(host, username=user, password=password, timeout=30)
        self.client = Client(self.conn)

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass  # logout often times out right after a band change

    def net_mode(self):
        return dict(self.client.net.net_mode())

    def signal(self):
        s = self.client.device.signal()
        st = self.client.monitoring.status()
        return {
            "band": s.get("band"),
            "cell_id": s.get("cell_id"),
            "dl_bw": s.get("dlbandwidth"),
            "rsrp": _num(s.get("rsrp")),
            "rsrq": _num(s.get("rsrq")),
            "sinr": _num(s.get("sinr")),
            "ca": st.get("CurrentNetworkTypeEx") == NETTYPE_LTE_CA,
            "connected": st.get("ConnectionStatus") == STATUS_CONNECTED,
        }

    def lock_bands(self, bands):
        current = self.net_mode()
        self.client.net.set_net_mode(f"{band_mask(bands):X}", current["NetworkBand"], MODE_4G_ONLY)

    def apply_mode(self, mode):
        self.client.net.set_net_mode(mode["LTEBand"], mode["NetworkBand"], mode["NetworkMode"])

    def wait_for_lte(self, timeout=60):
        """Wait until the modem has attached and has data; None if it never does."""
        start = time.monotonic()
        time.sleep(6)
        while time.monotonic() - start < timeout:
            try:
                sig = self.signal()
                if sig["connected"] and sig["band"] and sig["rsrp"] is not None:
                    time.sleep(4)  # give carrier aggregation a moment to come up
                    return self.signal()
            except Exception:
                pass
            time.sleep(3)
        return None


def backup_path(host):
    return BACKUP_DIR / f"{urlparse(host).hostname}.json"


def save_backup(router):
    """Keep the router's own settings from before the first change we make."""
    path = backup_path(router.host)
    if path.exists():
        return json.loads(path.read_text())
    mode = router.net_mode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mode, indent=2))
    print(f"saved current settings to {path}")
    return mode


# --- output --------------------------------------------------------------

def row(name, sig, speed):
    if not sig:
        return f"{name:<14} no service"
    def v(key):
        return "?" if sig[key] is None else f"{sig[key]:g}"
    line = (f"{name:<14} on B{sig['band']:<3}{'+CA' if sig['ca'] else '   '} "
            f"RSRP {v('rsrp'):>4}  RSRQ {v('rsrq'):>3}  SINR {v('sinr'):>3}")
    if speed:
        line += (f"   down {speed['down']:>6.1f}  up {speed['up']:>5.1f} Mbit/s"
                 f"  ping {speed['ping'] or 0:>4.0f} ms")
        if speed["loss"]:
            line += f"  loss {speed['loss']:.0f}%"
    return line


# --- commands ------------------------------------------------------------

def cmd_status(router, args):
    mode = router.net_mode()
    enabled = mask_bands(mode["LTEBand"])
    print(f"network mode   {'4G only' if mode['NetworkMode'] == MODE_4G_ONLY else mode['NetworkMode']}")
    print(f"LTE bands      {label(enabled)}")
    print(row("current", router.signal(), None))


def cmd_set(router, args):
    save_backup(router)
    router.lock_bands(args.bands)
    print(f"locked to {label(args.bands)}, waiting for the modem to reattach...")
    sig = router.wait_for_lte(timeout=90)
    if not sig:
        print("no LTE service on that setup. Run `b535-tune restore` or pick other bands.")
        return 1
    speed = None if args.no_test else speed_test(args.dl_url, args.ul_url, args.seconds)
    print(row(label(args.bands), sig, speed))
    return 0


def cmd_restore(router, args):
    path = backup_path(router.host)
    if not path.exists():
        print(f"no backup at {path}, nothing to restore")
        return 1
    router.apply_mode(json.loads(path.read_text()))
    print("restored original band settings, waiting for the modem...")
    print(row("restored", router.wait_for_lte(timeout=120), None))
    return 0


def run_setup(router, bands, args):
    try:
        router.lock_bands(bands)
    except Exception as e:  # the router answers 112003 for bands it can't do
        print(f"{label(bands):<14} rejected by router ({e})")
        return None
    sig = router.wait_for_lte()
    result = {"bands": bands, "signal": sig,
              "speed": speed_test(args.dl_url, args.ul_url, args.seconds) if sig else None}
    print(row(label(bands), sig, result["speed"]))
    return result


def cmd_scan(router, args):
    original = save_backup(router)
    before = router.net_mode()
    results = []
    try:
        print("baseline (current settings)")
        base = {"bands": None, "signal": router.signal(),
                "speed": speed_test(args.dl_url, args.ul_url, args.seconds)}
        print(row("baseline", base["signal"], base["speed"]))

        print("\nsingle bands")
        for b in args.bands:
            r = run_setup(router, [b], args)
            if r:
                results.append(r)

        live = [r["bands"][0] for r in sorted(results, key=lambda r: score(r, args.upload_weight), reverse=True)
                if r["speed"]]
        # best bands first, so --max-pairs drops the least promising pairs
        pairs = [sorted(p) for p in itertools.combinations(live, 2)][:args.max_pairs]
        if pairs:
            print("\nband pairs (carrier aggregation)")
            for pair in pairs:
                r = run_setup(router, pair, args)
                if r:
                    results.append(r)

        ranked = sorted(results, key=lambda r: score(r, args.upload_weight), reverse=True)
        if args.rounds > 1 and ranked:
            print("\nre-testing the top two")
            for r in ranked[:2]:
                for _ in range(args.rounds - 1):
                    again = run_setup(router, r["bands"], args)
                    if again and again["speed"] and r["speed"]:
                        for k in ("down", "up"):
                            r["speed"][k] = round((r["speed"][k] + again["speed"][k]) / 2, 1)
            ranked = sorted(results, key=lambda r: score(r, args.upload_weight), reverse=True)
    except BaseException:
        print("\nscan stopped, putting the previous settings back")
        try:
            router.apply_mode(before)
        except Exception:
            print("could not reach the router. Run `b535-tune restore` once it answers again.")
        raise

    print("\nranking")
    print(row("baseline", base["signal"], base["speed"]))
    for r in ranked:
        print(row(label(r["bands"]), r["signal"], r["speed"]))

    if args.save:
        Path(args.save).write_text(json.dumps({"baseline": base, "results": results}, indent=2))

    best = ranked[0] if ranked else None
    if not best or score(best, args.upload_weight) <= score(base, args.upload_weight):
        print("\nnothing beat the baseline, keeping the previous settings")
        router.apply_mode(before)
        return 0
    if not args.apply:
        print(f"\nbest: {label(best['bands'])}. Putting the previous settings back.")
        print(f"apply it with:  b535-tune set {'+'.join(map(str, best['bands']))}")
        router.apply_mode(before)
        return 0

    print(f"\napplying {label(best['bands'])}")
    router.lock_bands(best["bands"])
    if not router.wait_for_lte(timeout=90):
        print("it did not reattach, restoring the original settings")
        router.apply_mode(original)
        return 1
    print("done")
    return 0


# --- cli -----------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(
        prog="b535-tune",
        description="Find and lock the fastest LTE band setup on a Huawei B535 router.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--host", default=os.environ.get("B535_HOST", DEFAULT_HOST),
                   help="router address (default: %(default)s)")
    p.add_argument("--user", default=os.environ.get("B535_USER", "admin"))
    p.add_argument("--dl-url", default=DEFAULT_DL_URL, help="file to download for the speed test")
    p.add_argument("--ul-url", default=DEFAULT_UL_URL, help="endpoint that accepts POST uploads")
    p.add_argument("--seconds", type=int, default=12, help="length of each download test")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="show network mode, enabled bands and signal")

    s = sub.add_parser("set", help="lock LTE to the given bands, e.g. 3+7")
    s.add_argument("bands", type=parse_bands)
    s.add_argument("--no-test", action="store_true", help="skip the speed test afterwards")

    sub.add_parser("restore", help="put back the settings saved before the first change")

    sc = sub.add_parser("scan", help="speed test single bands and band pairs")
    sc.add_argument("--bands", type=parse_bands, default=DEFAULT_BANDS,
                    help="bands to try (default: %s)" % ",".join(map(str, DEFAULT_BANDS)))
    sc.add_argument("--max-pairs", type=int, default=10)
    sc.add_argument("--rounds", type=int, default=2, help="test runs for the top two setups")
    sc.add_argument("--upload-weight", type=float, default=0.5,
                    help="how much upload counts against download when ranking")
    sc.add_argument("--apply", action="store_true", help="keep the winner instead of reverting")
    sc.add_argument("--save", metavar="FILE", help="write raw results as JSON")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    password = os.environ.get("B535_PASSWORD") or getpass.getpass("router password: ")
    router = Router(args.host, args.user, password)
    try:
        return {"status": cmd_status, "set": cmd_set, "restore": cmd_restore,
                "scan": cmd_scan}[args.command](router, args) or 0
    except KeyboardInterrupt:
        return 130
    finally:
        router.close()


if __name__ == "__main__":
    sys.exit(main())
