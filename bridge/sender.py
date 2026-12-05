"""ssh-audio-bridge: SENDER.

Reads an audio source and streams interleaved s16le PCM, paced to real time.
Sources:
    tone    a 440 Hz test tone (no device needed; for transport checks)
    device  an input device by name via sounddevice (e.g. "BlackHole 2ch")
    ffmpeg  raw s16le PCM from an ffmpeg command on its stdout

Transports:
    ssh     pipe the framed stream over an SSH connection to bridge/remote.sh on the
            receiving machine (reliable and in order, so it works on networks that
            filter UDP). Auto-reconnects on drops. Exits instead of retrying when
            ssh itself fails (exit status 255) with a host-key verification error
            (exit 3) or a login failure (exit 4): those need a person, not a retry.
            Errors from the remote command (e.g. a remote "Permission denied")
            are transient and retried.
    udp     legacy fixed-rate UDP datagrams (unauthenticated, unencrypted; LAN tests only)

Examples:
    python bridge/sender.py --source tone --duration 5 --transport ssh \\
        --ssh "ssh -o StrictHostKeyChecking=yes -o BatchMode=yes -- user@receiver.local" \\
        --remote "~/ssh-audio-bridge/bridge/remote.sh"

In normal use the macOS menu-bar app (mac/bridge_tray.py) builds this command from
its config file; see README.md.
"""
import argparse, os, socket, subprocess, threading, time, sys

EXIT_HOSTKEY = 3
EXIT_AUTH = 4


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bridge.wire import Config, pack
from bridge.config import classify_ssh_failure

STDERR_CAP = 64 * 1024      # keep only the tail of ssh's stderr per connection


def _read_stderr_tail(stream, buf):
    """Read a pipe to EOF, keeping at most STDERR_CAP bytes (the newest)."""
    tail = b""
    while True:
        chunk = stream.read(4096)
        if not chunk:
            break
        tail = (tail + chunk)[-STDERR_CAP:]
    buf.append(tail.decode(errors="replace"))

def src_tone(cfg):
    import numpy as np
    freq = 440.0
    base = 0
    while True:
        s = np.sin(2 * np.pi * (base + np.arange(cfg.frames)) * (freq / cfg.sr)) * 0.3
        inter = np.repeat(s.astype("float32"), cfg.ch)
        yield (np.clip(inter, -1, 1) * 32767).astype("<i2").tobytes()
        base += cfg.frames

DEVICE_STALL_S = float(os.environ.get("SAB_DEVICE_STALL_S", "1.0"))
DEVICE_QUEUE_CHUNKS = 40     # at most ~200 ms of 5 ms chunks waiting; oldest dropped
EXIT_DEVICE = 5              # device could not be released; the app restarts the sender


def _close_stream(st, timeout=3.0):
    """Abort and close a stream; True if it finished within `timeout`. A stream
    broken by a device reconfiguration can block in close, so do it off-thread."""
    done = threading.Event()

    def run():
        try:
            st.abort()
        except Exception:
            pass
        try:
            st.close()
        except Exception:
            pass
        done.set()
    threading.Thread(target=run, daemon=True).start()
    return done.wait(timeout)


def src_device(cfg, name):
    """Capture `name` at the wire rate (cfg.sr), whatever rate the device is set to.

    The stream is opened at cfg.sr; CoreAudio converts from the device's own
    nominal rate, so a player feeding BlackHole at 44.1 kHz still arrives as
    48 kHz. When another app changes the device's rate while we are capturing,
    CoreAudio stops delivering (PaMacCore err -10863) and a blocking read would
    wait forever. So capture runs in callback mode into a queue: if no audio
    arrives for DEVICE_STALL_S, the stream is reopened (picking up the new
    rate), and silence is sent meanwhile so the SSH stream and the receiver stay
    up and audio resumes on its own when the device delivers again."""
    import queue
    import sounddevice as sd
    chunk_bytes = cfg.frames * cfg.ch * 2
    silence = bytes(chunk_bytes)
    q = queue.Queue(maxsize=DEVICE_QUEUE_CHUNKS)

    def callback(indata, frames, _time, _status):
        b = bytes(indata)                     # int16 little-endian, interleaved
        try:
            q.put_nowait(b)
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass
            try:
                q.put_nowait(b)
            except queue.Full:
                pass

    def open_stream():
        st = sd.InputStream(samplerate=cfg.sr, channels=cfg.ch, dtype="int16",
                            device=name, blocksize=cfg.frames, callback=callback)
        st.start()
        try:
            dev_sr = sd.query_devices(name, "input")["default_samplerate"]
            print("sender: capturing %r (device at %g Hz, sending %d Hz)"
                  % (name, dev_sr, cfg.sr), flush=True)
        except Exception:
            pass
        return st

    st = None
    pending = b""
    while True:
        if st is None:
            try:
                sd._terminate()               # refresh PortAudio's device list
                sd._initialize()
                st = open_stream()
            except Exception as e:
                print("sender: cannot open %r: %s (retrying)" % (name, e), flush=True)
                st = None
                for _ in range(int(1.0 / (cfg.chunk_ms / 1000.0))):
                    yield silence             # keep the stream paced while waiting
                continue
        try:
            b = q.get(timeout=DEVICE_STALL_S)
        except queue.Empty:
            print("sender: no audio from %r for %.1fs (sample-rate or device change?);"
                  " reopening" % (name, DEVICE_STALL_S), flush=True)
            if not _close_stream(st):
                print("sender: audio device did not release; exiting so the app restarts"
                      " the sender", flush=True)
                sys.stdout.flush()
                os._exit(EXIT_DEVICE)
            st = None
            while not q.empty():
                q.get_nowait()
            pending = b""
            yield silence
            continue
        pending += b
        while len(pending) >= chunk_bytes:
            out, pending = pending[:chunk_bytes], pending[chunk_bytes:]
            yield out

def src_ffmpeg(cfg, cmd):
    import shlex
    p = subprocess.Popen(shlex.split(cmd), stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, bufsize=0)
    try:
        while True:
            chunk = p.stdout.read(cfg.frames * 2 * cfg.ch)
            if not chunk:
                raise EOFError("ffmpeg closed stdout")
            yield chunk
    finally:
        p.terminate()


def _run_udp(cfg, host, port, src, stop, t0):
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sent = 0
    while not stop.is_set():
        try:
            pcm = next(src)
        except StopIteration:
            break
        tx.sendto(pack(sent, int(time.time() * 1000), pcm, cfg.sr, cfg.ch), (host, port))
        sent += 1
        target = t0 + sent * cfg.frames / cfg.sr
        dt = target - time.perf_counter()
        if dt > 0:
            time.sleep(dt)
    print("sender[udp]: sent %d packets in %.1fs" % (sent, time.perf_counter() - t0))


def _run_ssh(ssh_cmd, remote_cmd, cfg, src, stop, t0):
    """Pipe the framed stream over an SSH connection, auto-reconnecting.

    Each connection runs `remote_cmd` on the Pi (a receiver reading stdin); on
    any drop we wait briefly and reopen. The source generator keeps running so
    the stream is continuous; the receiver re-syncs on its first packet."""
    import shlex
    sent = 0
    attempt = 0
    fatal = None
    while not stop.is_set():
        attempt += 1
        try:
            proc = subprocess.Popen(
                shlex.split(ssh_cmd) + [remote_cmd],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, bufsize=0)
        except Exception as e:
            print("sender[ssh]: spawn failed: %r (retry in 2s)" % e, flush=True)
            if _sleep(2, stop):
                break
            continue
        errbuf = []
        reader = threading.Thread(target=_read_stderr_tail, args=(proc.stderr, errbuf),
                                  daemon=True)
        reader.start()
        print("sender[ssh]: connection #%d started" % attempt, flush=True)
        local_t0 = time.perf_counter()
        local = 0
        try:
            while not stop.is_set():
                pcm = next(src)
                proc.stdin.write(pack(sent, int(time.time() * 1000), pcm, cfg.sr, cfg.ch))
                proc.stdin.flush()
                sent += 1
                local += 1
                target = local_t0 + local * cfg.frames / cfg.sr
                dt = target - time.perf_counter()
                if dt > 0:
                    time.sleep(dt)
        except (BrokenPipeError, OSError, ValueError):
            pass  # connection dropped
        except StopIteration:
            break
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
                proc.wait()
        reader.join(timeout=2)                # let the stderr reader finish
        err = "".join(errbuf).strip()
        print("sender[ssh]: connection #%d closed after %d pkts (rc=%s)%s" % (
            attempt, local, proc.returncode, (": " + err.splitlines()[-1]) if err else ""),
            flush=True)
        kind = classify_ssh_failure(proc.returncode, err)
        if kind:
            fatal = kind
            print("sender[ssh]: %s; not retrying. %s" % (
                "HOST KEY VERIFICATION FAILED" if kind == "hostkey" else "AUTHENTICATION FAILED",
                "Verify the receiver's host key out of band (tools/trust-host.sh)."
                if kind == "hostkey" else "Check the SSH key and the remote authorized_keys."),
                flush=True)
            break
        if stop.is_set():
            break
        time.sleep(1)  # backoff before reconnect
    print("sender[ssh]: total %d packets in %.1fs" % (sent, time.perf_counter() - t0))
    return fatal


def _sleep(seconds, stop):
    end = time.time() + seconds
    while time.time() < end and not stop.is_set():
        time.sleep(min(0.1, end - time.time()))
    return stop.is_set()


def main():
    ap = argparse.ArgumentParser(description="ssh-audio-bridge sender")
    ap.add_argument("--source", choices=["tone", "device", "ffmpeg"], default="tone")
    ap.add_argument("--device", default=None, help="input device name (sounddevice)")
    ap.add_argument("--cmd", default=None, help="ffmpeg command emitting raw s16le on stdout")
    ap.add_argument("--transport", choices=["udp", "ssh"], default="udp")
    ap.add_argument("--host", default="127.0.0.1",
                    help="receiver address for udp transport")
    ap.add_argument("--port", type=int, default=55055, help="udp port")
    ap.add_argument("--ssh", default=None,
                    help="ssh invocation for ssh transport, e.g. 'ssh -i KEY user@host'")
    ap.add_argument("--remote", default=None,
                    help="remote command for ssh transport (the receiver invocation)")
    ap.add_argument("--sr", type=int, default=48000)
    ap.add_argument("--ch", type=int, default=2)
    ap.add_argument("--chunk-ms", type=int, default=5)
    ap.add_argument("--duration", type=float, default=None, help="seconds; default = run forever")
    ap.add_argument("--instance", default=None,
                    help="identifies the app install that started this sender (process "
                         "identification only; no effect on streaming)")
    a = ap.parse_args()

    if a.source == "device" and not a.device:
        ap.error("--device required for --source device")
    if a.source == "ffmpeg" and not a.cmd:
        ap.error("--cmd required for --source ffmpeg")
    if a.transport == "ssh" and not (a.ssh and a.remote):
        ap.error("--ssh and --remote required for --transport ssh")

    cfg = Config(sr=a.sr, ch=a.ch, chunk_ms=a.chunk_ms, host=a.host, port=a.port)

    src = {"tone": lambda: src_tone(cfg), "device": lambda: src_device(cfg, a.device),
           "ffmpeg": lambda: src_ffmpeg(cfg, a.cmd)}[a.source]()

    stop = threading.Event()
    if a.duration:
        threading.Thread(target=lambda: (time.sleep(a.duration), stop.set()), daemon=True).start()

    t0 = time.perf_counter()
    if a.transport == "ssh":
        print("sender[ssh]: source=%s -> ssh remote  chunk=%dB (%.1fms)"
              % (a.source, cfg.datagram_size, cfg.chunk_ms), flush=True)
        fatal = _run_ssh(a.ssh, a.remote, cfg, src, stop, t0)
        if fatal:
            sys.exit(EXIT_HOSTKEY if fatal == "hostkey" else EXIT_AUTH)
    else:
        print("sender[udp]: source=%s -> %s:%d  datagram=%dB (%.1fms/chunk)"
              % (a.source, a.host, a.port, cfg.datagram_size, cfg.chunk_ms), flush=True)
        _run_udp(cfg, a.host, a.port, src, stop, t0)

if __name__ == "__main__":
    main()
