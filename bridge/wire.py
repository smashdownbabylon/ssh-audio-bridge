"""ssh-audio-bridge: shared wire protocol + jitter/reorder buffer.

Datagram layout (big-endian), fits within one IP MTU:
    2  bytes  magic  b"DJ" (kept from the original design for compatibility)
    4  bytes  seq    monotonically increasing packet sequence
    4  bytes  wall_ms  epoch milliseconds at send time (latency estimate)
    2  bytes  sr_hz   sample rate
    1  byte   channels
    ----
    N      interleaved s16le PCM, N = frames * 2 * channels

One packet carries a short chunk (default 5 ms = 240 frames @48k/stereo,
973 bytes) so it also fits one UDP datagram without IP fragmentation (legacy transport).
"""
import struct
import threading

MAGIC = b"DJ"
HDR = struct.Struct(">2sIIHB")   # magic, seq, wall_ms, sr, ch  -> 13 bytes

class Config:
    def __init__(self, sr=48000, ch=2, chunk_ms=5, jitter_ms=100,
                 host="127.0.0.1", port=55055):
        self.sr = sr
        self.ch = ch
        self.chunk_ms = chunk_ms
        self.jitter_ms = jitter_ms
        self.host = host
        self.port = port
        self.frames = sr * chunk_ms // 1000           # frames per datagram

    @property
    def datagram_size(self):
        return HDR.size + self.frames * 2 * self.ch

def pack(seq, wall_ms, pcm_s16le, sr, ch):
    return HDR.pack(MAGIC, seq & 0xFFFFFFFF, wall_ms & 0xFFFFFFFF, sr, ch) + pcm_s16le

def unpack(data):
    magic, seq, wall_ms, sr, ch = HDR.unpack_from(data, 0)
    if magic != MAGIC:
        raise ValueError("bad magic %r" % (magic,))
    return seq, wall_ms, sr, ch, data[HDR.size:]

class Jitter:
    """Bounded reorder buffer: keeps a short window, emits in sequence, and
    skips gaps if the stream falls far behind (never blocks forever)."""
    def __init__(self, sr, ch, jitter_ms):
        self.sr = sr
        self.ch = ch
        self.jit = max(1, int(sr * jitter_ms / 1000))   # frames of headroom
        self.buf = {}
        self.next = 0
        self.head = -1
        self.dropped = 0
        self.dups = 0
        self.lock = threading.Lock()
        self.started = False      # locked onto the live stream's sequence?
    def push(self, seq, payload):
        with self.lock:
            if not self.started:
                # Sync to the live stream on the first packet. This fixes the
                # "receiver started before the sender" case: without it the
                # real-time writer's sequence runs ahead and every packet the
                # sender later sends looks "late" (seq < next) and is dropped.
                self.started = True
                self.next = seq
                self.head = seq
            lo, hi = self.next, self.next + self.jit * 4
            if seq < lo or seq > hi:
                return
            if seq in self.buf:
                self.dups += 1
                return
            self.buf[seq] = payload
            if seq > self.head:
                self.head = seq
    def depth(self):
        """Packets buffered and ready to play (contiguous or not)."""
        with self.lock:
            return len(self.buf)
    def trim_to(self, keep):
        """Drop the oldest packets so at most `keep` remain (latency cap)."""
        with self.lock:
            if len(self.buf) <= keep:
                return 0
            keys = sorted(self.buf)
            cut = keys[:len(keys) - keep]
            for k in cut:
                del self.buf[k]
            self.next = keys[len(keys) - keep]
            self.dropped += len(cut)
            return len(cut)
    def pop(self):
        """Return the next in-order payload, or None if not yet available."""
        with self.lock:
            if self.next in self.buf:
                out = self.buf.pop(self.next)
                self.next += 1
                return out
            if self.head - self.next > self.jit:        # fell far behind: skip the gap
                gap = self.head - self.next
                self.next = self.head - self.jit + 1
                self.dropped += gap
        return None
