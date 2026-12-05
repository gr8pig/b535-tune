import argparse

import pytest

import b535tune as t


def test_band_mask_matches_router_format():
    assert f"{t.band_mask([3, 7]):X}" == "44"
    assert f"{t.band_mask([1, 3, 20]):X}" == "80005"


def test_mask_bands_round_trip():
    assert t.mask_bands("20880800C5") == [1, 3, 7, 8, 20, 28, 32, 38]
    assert t.mask_bands("7FFFFFFFFFFFFFFF") == []


@pytest.mark.parametrize("text", ["3+7", "3,7", "B3+B7", "7 3", "3+7+3"])
def test_parse_bands(text):
    assert t.parse_bands(text) == [3, 7]


@pytest.mark.parametrize("text", ["", "abc", "0", "65"])
def test_parse_bands_rejects_junk(text):
    with pytest.raises(argparse.ArgumentTypeError):
        t.parse_bands(text)


def test_parse_ping_macos():
    out = ("10 packets transmitted, 10 packets received, 0.0% packet loss\n"
           "round-trip min/avg/max/stddev = 30.493/53.982/98.756/22.212 ms\n")
    assert t.parse_ping(out) == (53.982, 0.0)


def test_parse_ping_linux():
    out = ("10 packets transmitted, 9 received, 10% packet loss, time 2712ms\n"
           "rtt min/avg/max/mdev = 21.1/24.5/30.2/2.9 ms\n")
    assert t.parse_ping(out) == (24.5, 10.0)


def test_parse_ping_no_reply():
    assert t.parse_ping("") == (None, 100.0)


def test_score_penalises_loss():
    good = {"speed": {"down": 40, "up": 20, "loss": 0}}
    lossy = {"speed": {"down": 40, "up": 20, "loss": 20}}
    assert t.score(good, 0.5) == 50
    assert t.score(lossy, 0.5) == 25
    assert t.score({"speed": None}, 0.5) == -1


def test_row_handles_missing_values():
    sig = {"band": "3", "ca": True, "rsrp": -93.0, "rsrq": None, "sinr": 7.0}
    line = t.row("B3+B7", sig, {"down": 39.4, "up": 32.5, "ping": 52.0, "loss": 0.0})
    assert "+CA" in line and "39.4" in line and "?" in line
    assert t.row("B1", None, None).endswith("no service")


def test_cli_parses():
    args = t.build_parser().parse_args(["scan", "--bands", "3,7,20", "--apply"])
    assert args.bands == [3, 7, 20] and args.apply
    args = t.build_parser().parse_args(["set", "3+7"])
    assert args.bands == [3, 7]
