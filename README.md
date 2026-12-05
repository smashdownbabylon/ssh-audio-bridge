# ssh-audio-bridge

Stream audio from a Mac to a Linux machine with PipeWire, over SSH.

```
 macOS                                                Linux receiver
 ─────                                                ──────────────
 any app ─▶ BlackHole 2ch ─▶ sender.py ══ SSH (TCP) ══▶ remote.sh ─▶ receiver.py ─▶ pw-cat ─▶ sound card
            (virtual input)  (menu-bar app owns it)      (settings via env)  (sink-paced)
```

- **SSH transport.** It works on networks that block UDP. Authentication and
  encryption come from SSH, and **host-key checking is always strict**.
- **Sink-paced receiver.** The sound card's clock paces playback. A 200 ms buffer
  and one-sample drift correction give no periodic hiccups. Latency is about 0.3 s,
  so it suits music, not beat-synced work.
- **A macOS menu-bar app** starts at login, supervises the sender and shows the
  receiver's state.
- **An optional on/off switch** lets the receiver share a sound card with another app.
  An example for [Mixxx](https://mixxx.org) is in
  [`examples/mixxx-exclusive-switch`](examples/mixxx-exclusive-switch/).

Status: 0.1.0. Used daily on one macOS → Raspberry Pi setup. See
[CHANGELOG.md](CHANGELOG.md).

## Quick start

1. **Mac:** install [BlackHole 2ch](https://github.com/ExistentialAudio/BlackHole)
   and set your player's output to it. Then create the venv:
   `python3 -m venv .venv && .venv/bin/pip install numpy sounddevice rumps`.
2. **Receiver:** you need `python3` and PipeWire's `pw-cat`, plus SSH key access from
   the Mac.
3. **Trust the receiver's host key**, checked against the fingerprint you read on
   the receiver itself:
   `tools/trust-host.sh receiver.local --fingerprint SHA256:…`
4. **Config:** copy `mac/config.example.json` to
   `~/.config/ssh-audio-bridge/config.json` and edit it. Check it with
   `.venv/bin/python mac/bridge_tray.py --check-config`.
5. **Receiver files:** `tools/sync-remote.sh` (dry run), then `tools/sync-remote.sh --apply`.
6. **Menu-bar app:** `mac/install.sh`.

The full steps are in **[docs/INSTALL.md](docs/INSTALL.md)**.

## Repository layout

```
bridge/        the stream
  config.py      config loading/validation, ssh and remote commands (stdlib only)
  sender.py      Mac: capture → framed s16le → ssh (reconnects; exits 3/4 on host-key/login failure)
  remote.sh      receiver entry point the sender runs over ssh (SAB_* environment)
  receiver.py    frames → jitter buffer → sink (--pace sink)
  wire.py        13-byte header + 5 ms PCM chunks, reorder buffer
mac/
  bridge_tray.py menu-bar app (rumps); --check-config, --status, --no-gui
  install.sh     generates and loads the LaunchAgent (--label, --name, --config, --remove)
  config.example.json
tools/
  trust-host.sh  enrol a host key only after a fingerprint match
  sync-remote.sh copy the receiver files (dry run unless --apply; backups)
  status.sh      end-to-end health check
  sim/           drift/stall simulation for the receiver
examples/        optional integrations (Mixxx exclusive switch)
tests/           automated tests (tests/run.sh)
docs/            INSTALL, ARCHITECTURE, TROUBLESHOOTING
```

## Notes

- **Screen Sharing:** when you view the Mac with Apple Screen Sharing, you may hear
  the audio through the share as well. That's macOS forwarding app audio to the
  viewer, separate from this tool. Mute the viewing Mac, or use Standard mode.
- **Security:** see [SECURITY.md](SECURITY.md). The bridge runs a command on the
  receiver as your SSH user, so use a dedicated key and user if you can.
- **Provenance:** much of this code was written with AI assistance (Claude), then
  reviewed, tested and run on real hardware by the maintainer.

## Licence

MIT. See [LICENSE](LICENSE).
