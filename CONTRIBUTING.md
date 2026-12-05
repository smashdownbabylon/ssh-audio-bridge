# Contributing

Issues and pull requests are welcome.

- Run `tests/run.sh` before sending a change. The Docker tests need a running Docker.
  macOS-only tests (the installer) skip themselves elsewhere.
- Receiver timing changes (`bridge/receiver.py`, `bridge/wire.py`): also run
  `tools/sim/run-sim.sh` (Linux, or `--docker`). Every line must say `underruns=0`.
- Don't weaken SSH host-key checking, and don't add hard-coded hosts, users or paths.
  Machine-specific values belong in the config.
- Keep the core free of hardware- or app-specific code. Integrations go in `examples/`.
- Python: stdlib only in `bridge/` and `tools/`. `numpy`, `sounddevice` and `rumps`
  are needed only on the Mac for capture and the menu bar.
