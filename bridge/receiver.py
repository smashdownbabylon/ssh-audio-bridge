"""ssh-audio-bridge: RECEIVER (the Linux/PipeWire side, or a local test sink).

Reconstructs the stream via the jitter/reorder buffer and writes it to a sink:
    wav      capture interleaved s16le to a .wav (verify the link on one host)
    device   play to an output device by name (sounddevice)
    pipe     stream s16le to a subprocess, e.g. pw-cat or aplay
    stdout   dump raw s16le to stdout

Transports:
    udp     the original UDP datagram socket
    stdin   read the framed stream from stdin (the SSH pipe). The frame size is
            the fixed datagram size (HDR + frames*2*ch), so the byte stream is
            split back into datagrams deterministically. The jitter buffer IS the
            receiver buffer: over a reliable in-order stream it just paces timing,
            which is all that's needed. When stdin hits EOF (the SSH pipe closed)
            the receiver exits so the sender can reconnect and restart it.

Pacing (pipe sink):
    --pace clock  legacy: write on the local wall clock (no prefill; drifts)
    --pace sink   (normal mode) the sink's blocking reads = the DAC clock
                  pace output; 200 ms prefill, 1-frame drift trim, connect-backlog
                  trim. See docs/ARCHITECTURE.md and run_sink_paced() below.

Normally started by bridge/remote.sh, which the sender runs over SSH.
"""
import argparse, os, socket, subprocess, sys, threading, time, wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bridge.wire import Config, unpack, Jitter, HDR

def main():
    ap = argparse.ArgumentParser(description="ssh-audio-bridge receiver")
    ap.add_argument("--sink", choices=["wav", "device", "pipe", "stdout"], default="wav")
    ap.add_argument("--out", default="recv.wav")
    ap.add_argument("--device", default=None, help="output device name (sounddevice)")
    ap.add_argument("--cmd", default=None,
                    help="pipe sink: reads s16le on stdin, e.g. 'aplay -f S16_LE -r 48000 -c 2 -D <card>'")
    ap.add_argument("--transport", choices=["udp", "stdin"], default="udp")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=55055)
    ap.add_argument("--sr", type=int, default=48000)
    ap.add_argument("--ch", type=int, default=2)
    ap.add_argument("--chunk-ms", type=int, default=5)
    ap.add_argument("--jitter", type=int, default=100)
    ap.add_argument("--duration", type=float, default=None, help="seconds; default = run forever")
    ap.add_argument("--pace", choices=["clock", "sink"], default="clock",
                    help="pipe sink only. clock: write on the local wall clock (legacy). "
                         "sink: let the sink's blocking reads (the DAC clock) pace output, "
                         "prefill a buffer and trim/stretch 1 frame at a time to absorb "
                         "sender-vs-DAC clock drift (no periodic hiccups)")
    ap.add_argument("--target-ms", type=int, default=200,
                    help="--pace sink: buffered audio to hold before/while playing")
    ap.add_argument("--stats", default=None,
                    help="--pace sink: append a stats line to this file periodically")
    ap.add_argument("--stats-every", type=float, default=60.0)
    a = ap.parse_args()

    if a.sink == "device" and not a.device:
        ap.error("--device required for --sink device")
    if a.sink == "pipe" and not a.cmd:
        ap.error("--cmd required for --sink pipe")

    cfg = Config(sr=a.sr, ch=a.ch, chunk_ms=a.chunk_ms, jitter_ms=a.jitter, host=a.host, port=a.port)
    jitter = Jitter(cfg.sr, cfg.ch, cfg.jitter_ms)
    stop = threading.Event()

    if a.transport == "udp":
        rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        rx.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2 * 1024 * 1024)
        rx.bind((a.host, a.port))
        rx.setblocking(False)

        def recv():
            while not stop.is_set():
                try:
                    data = rx.recv(65536)
                except BlockingIOError:
                    time.sleep(0.0005)
                    continue
                try:
                    seq, wall, sr, ch, payload = unpack(data)
                except ValueError:
                    continue
                jitter.push(seq, payload)
        threading.Thread(target=recv, daemon=True).start()
    else:
        # stdin transport: split the byte stream into fixed-size datagrams and
        # feed the jitter buffer. On EOF (SSH pipe closed) set stop so the main
        # loop exits and the sender can reconnect + restart this receiver.
        n = cfg.datagram_size

        def recv_stdin():
            buf = b""
            while not stop.is_set():
                try:
                    chunk = os.read(0, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= n:
                    data = buf[:n]
                    buf = buf[n:]
                    try:
                        seq, wall, sr, ch, payload = unpack(data)
                    except ValueError:
                        continue
                    jitter.push(seq, payload)
            stop.set()  # stdin closed: signal the main loop to wind down
        threading.Thread(target=recv_stdin, daemon=True).start()

    # ---- open the sink ----
    wav = None
    proc = None
    outdev = None
    if a.sink == "wav":
        wav = wave.open(a.out, "wb"); wav.setnchannels(cfg.ch); wav.setsampwidth(2); wav.setframerate(cfg.sr)
    elif a.sink == "pipe":
        import shlex
        proc = subprocess.Popen(shlex.split(a.cmd), stdin=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, bufsize=0)
    elif a.sink == "device":
        import numpy as np, sounddevice as sd
        outdev = sd.OutputStream(samplerate=cfg.sr, channels=cfg.ch, dtype="int16", device=a.device)

    total = int(cfg.sr * a.duration) if a.duration else None
    if a.duration and a.transport == "udp":
        threading.Thread(target=lambda: (time.sleep(a.duration), stop.set()), daemon=True).start()

    print("receiver: transport=%s sink=%s <- %s:%d  jitter=%dms chunk=%dB"
          % (a.transport, a.sink, a.host, a.port, cfg.jitter_ms, cfg.datagram_size),
          flush=True)
    t0 = time.perf_counter()
    frames_out = 0
    silence = b"\x00" * (cfg.frames * 2 * cfg.ch)
    synced = False

    if a.sink == "pipe" and a.pace == "sink":
        try:
            run_sink_paced(a, cfg, jitter, proc, stop, silence)
        except BrokenPipeError:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            proc.terminate()
        return

    # For stdin transport the loop ends when stdin closes (stop is set by the
    # recv thread). For udp it runs until --duration or Ctrl-C.
    while not stop.is_set() or (total and frames_out < total):
        if not synced and jitter.started:
            t0 = time.perf_counter()   # start the real-time clock at the first
            synced = True              # packet (no catch-up burst of silence)
        want = int((time.perf_counter() - t0) * cfg.sr)
        if total:
            want = min(want, total)
        while frames_out < want:
            o = jitter.pop()
            if o is None:
                o = silence
            if a.sink == "wav":
                wav.writeframes(o)
            elif a.sink == "pipe":
                proc.stdin.write(o)
            elif a.sink == "device":
                import numpy as np
                outdev.write(np.frombuffer(o, dtype="<i2"))
            elif a.sink == "stdout":
                sys.stdout.buffer.write(o)
            frames_out += cfg.frames
        time.sleep(0.001)

    print("receiver: out=%d frames  drops=%d dupes=%d" %
          (frames_out, jitter.dropped, jitter.dups), flush=True)
    if wav:
        wav.close()
    if proc:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.terminate()
    if outdev:
        outdev.stop(); outdev.close()

def run_sink_paced(a, cfg, jitter, proc, stop, silence):
    """Sink-paced output for a pipe sink (pw-cat / aplay).

    The sink reads stdin only as fast as the DAC plays, so blocking writes run
    this loop on the DAC's clock. The jitter buffer then only has to absorb
    network jitter plus the sender-vs-DAC clock drift (tens of ppm). We:
      * prefill `target` packets before playing (and after any underrun),
      * keep a smoothed depth and drop/repeat ONE sample frame at most every
        100 ms when it leaves target +/- band (<=0.02 % speed change, inaudible),
      * trim back to target if the buffer ever grows to 4x target (latency cap).
    """
    fb = cfg.ch * 2                                   # bytes per sample frame
    target = max(4, a.target_ms // cfg.chunk_ms)      # packets
    band = max(2, target // 4)
    adjust_every = max(1, 100 // cfg.chunk_ms)        # packets between 1-frame tweaks
    priming, ema, since_adj = True, None, 0
    st = dict(underruns=0, trims=0, drops=0, repeats=0, primes=0)
    last_stat = time.monotonic()
    out = proc.stdin
    try:                                              # Linux: shrink the 64 KiB pipe
        import fcntl                                  # (~340 ms) to ~85 ms of audio
        fcntl.fcntl(out.fileno(), 1031, 16384)        # F_SETPIPE_SZ
    except Exception:
        pass

    def stat_line():
        return ("%s depth=%d ema=%.1f target=%d underruns=%d primes=%d "
                "frame_drops=%d frame_repeats=%d trimmed=%d"
                % (time.strftime("%Y-%m-%d %H:%M:%S"), jitter.depth(),
                   ema or 0.0, target, st["underruns"], st["primes"],
                   st["drops"], st["repeats"], st["trims"]))

    while not stop.is_set():
        d = jitter.depth()
        if priming:
            if d >= target:
                # Start the smoothed depth at target, not at d: with a connect
                # backlog, d is inflated and the sink pipe is still empty; let
                # ~2 s of playback fill the pipe before the latency cap judges.
                priming, ema = False, float(target)
                st["primes"] += 1
            else:
                out.write(silence)                    # keep the DAC fed while filling
                continue
        o = jitter.pop()
        if o is None:
            st["underruns"] += 1
            priming = True
            out.write(silence)
            continue
        ema += (d - ema) * 0.002                      # ~2.5 s smoothing at 5 ms packets
        since_adj += 1
        if since_adj >= adjust_every:
            if ema > target + band and len(o) > fb:
                o = o[:-fb]; st["drops"] += 1; since_adj = 0
            elif ema < target - band:
                o = o + o[-fb:]; st["repeats"] += 1; since_adj = 0
        # Latency cap. A (re)connect delivers a backlog (audio queued while SSH
        # and the remote python started) that 1-frame trims would take tens of
        # minutes to absorb: once the *smoothed* depth sits above 2x target,
        # skip straight back to target (one small jump, right after connect).
        # Hard cap for a sudden huge burst too.
        if ema > target * 2 or d > target * 6:
            st["trims"] += jitter.trim_to(target)
            ema = float(target)
        out.write(o)
        if a.stats and time.monotonic() - last_stat >= a.stats_every:
            last_stat = time.monotonic()
            try:
                with open(a.stats, "a") as f:
                    f.write(stat_line() + "\n")
            except OSError:
                pass
    if a.stats:
        try:
            with open(a.stats, "a") as f:
                f.write(stat_line() + " (exit)\n")
        except OSError:
            pass


if __name__ == "__main__":
    main()
