# Troubleshooting

Start with `tools/status.sh`. It checks every stage. Add `--label`/`--config` if you
installed with non-default values, and `--alsa-card CARD` to see a card's playback
state.

## The menu shows ⚠ or the sender stops

| Message | Cause | Fix |
|---|---|---|
| *host key verification failed* (sender exit 3) | The receiver's host key is unknown or has **changed**. The sender stops and doesn't retry. | Find out why it changed (reinstall? different machine at that address?). Read the fingerprint on the receiver, remove the old entry (`ssh-keygen -R host`), enrol with `tools/trust-host.sh`, then *Start sender*. |
| *SSH login failed* (sender exit 4) | The key isn't accepted. | Check `ssh_key`, the agent, and the receiver's `~/.ssh/authorized_keys`. Test with `ssh -i KEY user@host true`. |
| *receiver … unreachable* | TCP port `ssh_port` not reachable | Is the receiver on, and is the address right? Is a firewall blocking it? |
| app doesn't start, `config error` in `launchd.log` | invalid config | `.venv/bin/python mac/bridge_tray.py --config <file> --check-config` |

Other errors (connection refused, timeouts, a failing remote command) are temporary.
The sender reconnects about every second, and `sender.log` shows each attempt with
its exit status.

## No sound

Walk the chain. The first stage that fails is the problem.

1. **Input.** `tools/status.sh` shows the input level. If it's silent, set the
   player's output to BlackHole 2ch and check something is playing.
2. **Sender.** One sender PID, and `sender.log` shows `connection #N started` with no
   `closed` after it.
3. **Receiver settings.** `tools/status.sh` prints `flag=`, `play=`, `sink=` and
   `stats=` as `remote.sh` resolves them.
   - `play=0` means the flag file isn't `1`, so the stream is discarded on purpose.
   - `pw_cat=missing` means you need to install PipeWire tools or set `sink_command`.
4. **Output node.** *Receiver:* `pw-link -l | grep -A1 pw-cat` should show links to your
   sink. If `sink_target` is wrong, `pw-cat` plays nowhere.
5. **Signal inside pw-cat.** *Receiver:* run `timeout 3 pw-record --target pw-cat /tmp/t.wav`
   and check that the file isn't silent. If it has audio but you hear nothing, the
   problem is after the computer: mixer channel, input selector, volume.

## Dropouts or clicks

*Receiver:* `tail <stats file>` (one line a minute).

| Stats | Meaning | Action |
|---|---|---|
| `underruns` increasing | the buffer ran dry: network stalls longer than `target_ms`, or reconnects | check `sender.log` for reconnects; raise `target_ms` (e.g. 300) |
| `frame_drops`/`frame_repeats` rising slowly | normal clock-drift correction (inaudible) | none |
| `trimmed` rising on each reconnect | connect backlog skipped (one small jump) | none |
| all zero, yet clicks | not the bridge | check power (on a Raspberry Pi: `vcgencmd get_throttled` must be `0x0`), USB cabling, CPU load |

## Several installs

Each install tracks its sender in `<log_dir>/sender-<instance>-<hash>.pid`, and it
only stops a process whose command line is its own `sender.py` with its own
`--instance`. Two installs that send to the **same** receiver still compete there,
because each connection starts its own receiver.

## Screen Sharing

You hear the audio through Apple Screen Sharing because macOS forwards app audio to
the viewer. That's unrelated to the bridge. Mute the viewing Mac, or use Standard mode.
