# Installation

You need a Mac (the sender) and a Linux machine with PipeWire (the receiver) on the
same network, with SSH between them. Run every command from the repository root on
the Mac unless it says *receiver*.

## 1. Receiver

*Receiver:* install `python3` and PipeWire's command-line tools (`pw-cat`; on
Debian/Ubuntu/Raspberry Pi OS this is the `pipewire-bin` package). Then make sure
the SSH server is running.

Find the output to play to. This is optional; the default is PipeWire's default sink:

```sh
pw-cli ls Node | grep -E 'node.name.*alsa_output'      # receiver
```

Use that `node.name` as `sink_target`.

## 2. Mac: audio input and Python

```sh
brew install --cask blackhole-2ch     # or download BlackHole from its project page
python3 -m venv .venv
.venv/bin/pip install numpy sounddevice rumps
```

Set your player's (or the system's) output device to **BlackHole 2ch**.

## 3. SSH key and host key

Use a dedicated key (with a passphrase, kept in the agent or Keychain):

```sh
ssh-keygen -t ed25519 -f ~/.ssh/ssh_audio_bridge_ed25519
ssh-copy-id -i ~/.ssh/ssh_audio_bridge_ed25519.pub pi@receiver.local
```

**Enrol the receiver's host key only after checking its fingerprint out of band.**
On the receiver itself (its console, or an SSH session you already trust):

```sh
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub      # receiver
```

Then on the Mac:

```sh
tools/trust-host.sh receiver.local --fingerprint SHA256:<the value you just read>
```

It adds the key only if the scanned fingerprint matches, and it never overwrites an
existing, different key. Every connection the bridge makes uses
`StrictHostKeyChecking=yes` and `BatchMode=yes`. An unknown or changed host key stops
the sender with exit status 3 and a message; it doesn't retry. To pin the receiver in
a separate file, pass `--known-hosts FILE` here and set `known_hosts_file` in the
config.

## 4. Configuration

```sh
mkdir -p ~/.config/ssh-audio-bridge && chmod 700 ~/.config/ssh-audio-bridge
cp mac/config.example.json ~/.config/ssh-audio-bridge/config.json
chmod 600 ~/.config/ssh-audio-bridge/config.json
```

The app looks for the config in this order:
1. `--config PATH`;
2. `$SSH_AUDIO_BRIDGE_CONFIG`;
3. `~/.config/ssh-audio-bridge/config.json`;
4. `mac/config.json`.

A named file that doesn't exist is an error. Unknown keys and bad values are errors
too. Nothing falls back silently.

| Key | Default | Meaning |
|---|---|---|
| `remote_host` | *required* | receiver hostname or IP |
| `remote_user`, `ssh_port`, `ssh_key` | ssh's defaults, 22 | SSH login |
| `known_hosts_file` | `~/.ssh/known_hosts` | pin host keys in a dedicated file |
| `ssh_options` | `[]` | extra `Key=value` ssh options. Anything that weakens host checking is refused. |
| `remote_dir` | `~/ssh-audio-bridge` | where `bridge/` lives on the receiver |
| `sink_target` | default sink | PipeWire node name for `pw-cat --target` |
| `sink_command` | — | replaces `pw-cat` entirely (reads s16le on stdin) |
| `flag_file` | — | if set, play only while this file contains `1`. A relative path is under `$XDG_RUNTIME_DIR` (or `/run/user/<uid>`). |
| `stats_file` | `<runtime dir>/ssh-audio-bridge/receiver-stats.log` | receiver buffer statistics |
| `switch_command` | — | optional on/off switch (see below) |
| `source` | `device` | `tone` sends a 440 Hz test tone instead of the input device |
| `device`, `sr`, `ch`, `chunk_ms`, `target_ms` | BlackHole 2ch, 48000, 2, 5, 200 | audio format and buffer |
| `auto_start`, `check_interval`, `log_dir` | true, 5, `~/Library/Logs/ssh-audio-bridge` | app behaviour |
| `app_title`, `output_label`, `bridge_label`, `other_label` | SAB, Output, bridge, other app | menu text |

Check the config. This prints the exact ssh and remote commands, and connects to nothing:

```sh
.venv/bin/python mac/bridge_tray.py --check-config
```

## 5. Receiver files

```sh
tools/sync-remote.sh            # dry run: what would be copied
tools/sync-remote.sh --apply    # copy bridge/{__init__,wire,receiver}.py and remote.sh
```

Existing files are kept as `*.bak-<timestamp>`. To check what the receiver will do,
use `tools/status.sh`. It shows the resolved flag, sink and stats paths
(`SAB_PRINT_CONFIG`).

## 6. Menu-bar app (LaunchAgent)

```sh
mac/install.sh                      # label local.ssh-audio-bridge, name "SSH Audio Bridge"
mac/install.sh --config ~/.config/ssh-audio-bridge/config.json   # explicit config
mac/install.sh --remove
```

The installer:
- resolves **one** config file (`--config`, or the standard lookup *without*
  `$SSH_AUDIO_BRIDGE_CONFIG`, which launchd doesn't have);
- validates it;
- generates `~/.local/bin/<Name>.sh`, which passes `--config <that file> --instance <label>`;
- generates `~/Library/LaunchAgents/<label>.plist`.

Other options:
- `--label`, `--name` and `--log-dir` let several installs coexist. Each one only
  ever stops its own sender.
- `--no-load` writes the files without starting anything.

The menu-bar title is `app_title` with a state mark:

| Mark | Meaning |
|---|---|
| `●` | playing |
| `◐` | sender running |
| `○` | sender stopped |
| `⚠` | receiver unreachable, or an SSH host-key/login problem |
| `⇄` | switching |

## 7. Optional: an on/off switch

If another program on the receiver needs the same sound card exclusively, set
`flag_file` and a `switch_command`. The menu then offers *Switch …*. The contract:

```
<switch_command> on|off|status
status prints one JSON line containing {"enabled": bool, "playing": bool, "other_running": bool}
```

If a switch's status lacks those keys, the menu shows *state unknown*. See
[`examples/mixxx-exclusive-switch`](../examples/mixxx-exclusive-switch/) for a complete
example.

## Testing

`tests/run.sh` runs the automated suite. The Docker tests start a throwaway sshd
container. `tools/sim/run-sim.sh` runs the receiver drift and stall simulation:
locally on Linux, or with `--docker` on macOS.
