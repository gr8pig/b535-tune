# b535-tune

Small command line tool for the Huawei B535-333 4G router. It speed tests
each LTE band, and pairs of bands, then locks the router to whichever setup
is actually fastest.

The router picks its band by signal strength, not by speed. In a lot of
places that means it sits on a narrow, crowded low band (B8 or B20) even
when B3 or B7 nearby would be several times faster. The web UI lets you
choose bands, but it can't tell you which ones are worth choosing.

On my router it went from about 10 Mbit/s down to 54 Mbit/s by moving off
B8 and onto B3+B7.

## Install

Needs Python 3.9+, plus `curl` and `ping` (already there on macOS and Linux).

```
pip install git+https://github.com/gr8pig/b535-tune
```

or clone the repo and run `pip install .`

Your computer has to be on the router's network (Wi-Fi or cable).

## Usage

```
b535-tune status          # current mode, enabled bands, signal
b535-tune scan            # test everything, then put the old settings back
b535-tune scan --apply    # test everything and keep the winner
b535-tune set 3+7         # lock to B3 + B7
b535-tune restore         # back to how the router was before
```

It asks for the router's admin password. You can also set `B535_PASSWORD`
in the environment. `--host` (or `B535_HOST`) changes the address if yours
isn't 192.168.8.1.

A scan looks like this:

```
single bands
B1             no service
B3             on B3      RSRP  -93  RSRQ  -9  SINR   7   down   26.1  up  25.7 Mbit/s  ping   59 ms
B7             on B7      RSRP -100  RSRQ -12  SINR  10   down   42.6  up  16.6 Mbit/s  ping   57 ms
B8             on B8      RSRP  -85  RSRQ -14  SINR  13   down   13.9  up  10.4 Mbit/s  ping   40 ms
...
band pairs (carrier aggregation)
B3+B7          on B3  +CA RSRP  -93  RSRQ  -9  SINR   7   down   39.4  up  32.5 Mbit/s  ping   52 ms
```

## How the scan works

1. Saves the router's current band settings to `~/.b535-tune/<host>.json`.
   This only happens once, so `restore` always goes back to the original.
2. Measures the current setup as a baseline.
3. Locks the router to each band in turn (4G only), waits for it to
   reattach, then reads signal and runs a speed test.
4. Tries pairs of the bands that had service. The B535 is Cat 7, so it can
   aggregate two downlink carriers. A pair only helps if your operator runs
   that combination on the cell you're using.
5. Runs the top two again and averages them, since a single run on LTE is
   noisy.
6. Ranks by download + 0.5 × upload (`--upload-weight` changes that), and
   halves the score for anything with more than 10% packet loss.

The whole scan takes 10 to 15 minutes. Your connection drops for a few
seconds each time the band changes.

The speed test downloads from and uploads to Tele2's public test server
(`speedtest.tele2.net`) over 4 parallel streams. Use `--dl-url` and
`--ul-url` to point it somewhere closer to you. I moved off Cloudflare's
speed test endpoints because they start returning 429 after a few dozen
requests, and a scan makes a lot of requests.

## If something goes wrong

A red signal light means the router has no LTE service on the bands it's
locked to. Its Wi-Fi and admin page still work, so connect to it and run:

```
b535-tune restore
```

Band settings survive a reboot, so power cycling won't fix it on its own.
You shouldn't need a factory reset.

If a scan is interrupted (Ctrl-C, crash, timeout) it tries to put the
previous settings back by itself.

## Notes

- `set` and `scan` put the router in 4G only mode. If you live somewhere
  LTE comes and goes, run `restore` to go back to automatic.
- Cells get reconfigured and get busier at different times of day, so the
  best setup can change. Re-scan now and then.
- Only tested on the B535-333. Other Huawei HiLink routers that use the same
  API (B525, B528, B618, ...) will probably work, but I haven't tried them.
- Built on [huawei-lte-api](https://github.com/Salamek/huawei-lte-api).

## License

MIT
