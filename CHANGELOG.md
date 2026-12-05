# Changelog

## 0.1.0 (2026-12-05)

First public version, generalized from a private macOS → Raspberry Pi setup.

- Validated JSON config (`~/.config/ssh-audio-bridge/config.json`, or `--config`); no
  hard-coded hosts or paths; clear errors instead of silent defaults.
- Strict SSH host-key checking everywhere; `tools/trust-host.sh` enrols a key only after
  a fingerprint match. The sender stops on host-key (exit 3) or login (exit 4)
  failures instead of retrying; remote command errors are retried.
- Generic receiver entry point (`remote.sh`, `SAB_*` environment, `SAB_PRINT_CONFIG`).
- macOS menu-bar app with configurable labels, an optional switch (`on|off|status`
  contract), and per-install sender tracking. The installer generates the LaunchAgent
  and bakes in the validated config path.
- Tools: `status.sh`, `sync-remote.sh`, and a drift simulation that runs locally, in
  Docker or remotely.
- Example: exclusive Mixxx/bridge switch.
- Sender: the device source does not hang when another app changes the input
  device's sample rate mid-capture (PaMacCore `err=-10863`). Capture runs in callback
  mode; after 1 s without audio (`SAB_DEVICE_STALL_S`) the device is reopened and
  silence is sent meanwhile, so the SSH stream stays up and audio resumes on its own.
  If the device will not release, the sender exits with status 5 and the app
  restarts it. The device is always captured at `--sr`, so the player's sample rate
  does not matter; the log shows the device's rate on each open.
- Automated tests, including end-to-end SSH tests in Docker.

### Known limitations in 0.1.0
- If the config becomes invalid **after** installation, the app exits with status 78
  and launchd restarts it every 10 s (`KeepAlive`), logging `config error` each time
  in `launchd.log`. Fix the config, or unload the agent
  (`launchctl bootout gui/$(id -u)/<label>`). `mac/install.sh` refuses to install an
  invalid config.
- `Jitter.jit` in `wire.py` mixes frames and packets. It's harmless for the SSH
  transport and affects only the legacy UDP path.
- `tools/sim/run-sim.sh --remote` needs bash on the receiver.
