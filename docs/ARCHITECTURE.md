# Architecture and design decisions

## Data path

```
player ─▶ BlackHole 2ch            CoreAudio virtual device, 48 kHz
       ─▶ sender.py --source device sounddevice reads 5 ms chunks (240 frames, s16le stereo)
          --transport ssh           each chunk framed: 13-byte header (magic "DJ", seq,
                                    wall_ms, sr, ch) + 960 B PCM = 973 B, written to the
                                    stdin of `ssh … env SAB_*=… <remote_dir>/bridge/remote.sh`;
                                    on a drop: wait 1 s, reconnect (seq continues).
                                    ssh's own host-key/login failures stop it (exit 3/4).
══ SSH/TCP (StrictHostKeyChecking=yes, BatchMode=yes) ══
       ─▶ remote.sh                 resolves SAB_* settings; if a flag file is set and not "1":
                                    discard sink (--pace clock); else
                                    --sink pipe --cmd "pw-cat … [--target node]" --pace sink
       ─▶ receiver.py               stdin split into 973 B frames → jitter buffer → sink
       ─▶ pw-cat                    PipeWire stream → the target node
```

The macOS menu-bar app (`mac/bridge_tray.py`) builds the ssh and remote commands from
the validated config (`bridge/config.py`). It starts and supervises one sender per
install (pidfile plus exact command-line check), and polls the optional switch's
`status`.

## Decisions (and why)

| Decision | Why | Alternative considered |
|---|---|---|
| **SSH/TCP transport** instead of UDP | Some LANs filter UDP; TCP works almost everywhere. SSH gives authentication, encryption, and a process to run on the far end. | The original UDP transport (still in the code as legacy; unauthenticated). |
| **Strict host keys, no retry on key/login failure** | A changed host key on a LAN is exactly the man-in-the-middle case. Retrying, or accepting new keys silently, would hide it. | `accept-new` / `StrictHostKeyChecking=no`: rejected. |
| **Settings via environment to `remote.sh`** | The receiver needs no config file of its own; the Mac config is the single source of truth. | A config file on the receiver: two files to keep in sync. |
| **Optional flag file, read at each connect** | A reconnecting sender can never take an exclusive device from another app; the Mac doesn't need to know the receiver's state. | Mac-side gating: racy across reconnects. |
| **Switch restarts the receiver instead of re-linking** | After another app releases the device, PipeWire's node can stay suspended until a stream reopens it; a fresh pw-cat does that reliably. | `pw-link`/profile toggling: more moving parts. |
| **Menu-bar app owns the sender** | One process to start at login and to restart on death; one sender per install (two would fight over the receiver). | A separate LaunchAgent for the sender. |

## Receiver timing (`--pace sink`)

There are three clocks: the Mac/BlackHole clock (the data rate), the receiver's system
clock, and the sound card's clock (the playback rate). On the development setup (a
Raspberry Pi with a USB audio interface), data arrived at about −32 ppm against the
receiver's clock, and the card ran at 48000–48003 Hz.

The original receiver (`--pace clock`) wrote on the receiver's system clock with **no prefill**. Any
network stall over 5 ms was an audible gap, and drift slowly emptied whatever buffer
had built up, so gaps came back every few minutes. That was the "hiccups".

`run_sink_paced()` now:
1. **The sink paces output.** pw-cat reads stdin only as fast as the card plays, so
   blocking writes put the loop on the DAC clock. The receiver's clock drops out of the picture.
2. **Prefill to target** (200 ms = 40 packets) before playing, and again after any
   underrun. Silence is written while filling, so the DAC never starves.
3. **Drift trim.** A smoothed depth (EMA, ~2.5 s). Outside target ± 25 %, it drops or
   repeats **one sample frame**, at most every 100 ms. That's at most 208 ppm of
   correction, which is inaudible and well above the real drift of tens of ppm.
4. **Connect-backlog trim.** Audio queued while SSH and the remote Python start
   arrives as a burst. Once the EMA is above 2× target, the buffer skips back to target
   in one jump, about 1.5 s after connecting. The EMA starts *at target*, so the pipe to
   pw-cat fills first. Starting it at the inflated depth caused an underrun during testing.
5. **Hard cap** at 6× target for a sudden huge burst.
6. Pipe to pw-cat shrunk to 16 KiB (`F_SETPIPE_SZ`) to keep latency down.

End-to-end latency is about 0.3 s. That's fine for music playback, but this path isn't
for anything that has to be beat-synced.

Verification: `tools/sim/run-sim.sh` (DAC ±100 ppm, 80 ms stalls every 2 s, with and
without a 0.7 s connect backlog) → 0 underruns. Run it on Linux (`--local`), in a
container (`--docker`), or on the receiver (`--remote`). macOS pipes wake a blocked
writer in large bursts and produce false underruns.

## Known limits / ideas

- Not lossless end to end: 16-bit 48 kHz. Players are resampled by CoreAudio into
  BlackHole at 48 kHz.
- `Jitter.jit` in `wire.py` is in *frames* but is compared to *packet* counts (a 24 s
  window). It's harmless with SSH (sink pacing does its own trimming) but wrong for the
  legacy UDP path. Recorded, not fixed in 0.1.
- `--pace sink` must not be used with a sink that never blocks (e.g. `cat >/dev/null`):
  the loop would spin. `remote.sh` uses `--pace clock` for the discard sink.
- The wire magic stays `DJ` for compatibility with existing receivers.
