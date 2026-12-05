# Example: share one sound card between Mixxx and the bridge

Optional. ssh-audio-bridge works without it. Use it when [Mixxx](https://mixxx.org)
on the receiving machine opens the sound card directly through ALSA. That access is
exclusive, so the card plays either Mixxx **or** the bridge, never both. This switch
flips between them, and the macOS menu-bar app can drive it.

## How it works

- `on` writes `1` to the flag file, stops Mixxx and waits for the card to be released.
  Then it restarts the bridge receiver: the sender reconnects within about 1–2 s, and
  `remote.sh` now starts `pw-cat` into the card.
- `off` writes `0`, stops the receiver and `pw-cat`, waits for the card, then starts
  Mixxx.
- While the flag isn't `1`, `remote.sh` discards the stream, so a reconnecting sender
  can never take the card from Mixxx.
- The flag lives in the runtime directory. After a reboot it's gone, so the machine
  starts with Mixxx.

## Install (receiving machine)

```sh
install -m 755 mixxx-exclusive-switch ~/.local/bin/
cat /proc/asound/cards        # find the card id, e.g. "MyCard"
pw-cli ls Node | grep -i alsa_output   # find the PipeWire node for sink_target
```

## Mac config (`~/.config/ssh-audio-bridge/config.json`)

The flag path must be the same on both sides:

```json
{
  "remote_host": "receiver.local",
  "remote_user": "pi",
  "sink_target": "alsa_output.usb-Example_Card-00.pro-output-0",
  "flag_file": "ssh-audio-bridge/enabled",
  "switch_command": "SAB_SWITCH_ALSA_CARD=MyCard SAB_SWITCH_MIXXX_CMD=$HOME/.local/bin/start-mixxx ~/.local/bin/mixxx-exclusive-switch",
  "output_label": "Card",
  "bridge_label": "bridge",
  "other_label": "Mixxx"
}
```

`SAB_SWITCH_MIXXX_CMD` should point to a small script that starts Mixxx with your
display settings (for example `WAYLAND_DISPLAY`/`DISPLAY`) and its usual options. The
switch runs over a non-interactive SSH session, which has no display environment.

## Settings

See the docstring at the top of `mixxx-exclusive-switch` for all environment
variables: flag file, ALSA card, how to recognise Mixxx, start command, sink match,
log file.

## Status contract

`mixxx-exclusive-switch status` prints one JSON line:

```json
{"enabled": true, "playing": true, "other_running": false, "bridge": [1234, 1240], "mixxx": []}
```

The menu-bar app reads `enabled`, `playing` and `other_running`. Any switch you write
yourself only needs to print those three keys.
