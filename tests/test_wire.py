"""§5.1.1 stream format and jitter buffer."""
import unittest

import helpers  # noqa: F401  (sets sys.path)
from bridge.wire import HDR, MAGIC, Config, Jitter, pack, unpack


class WireTest(unittest.TestCase):
    def test_round_trip(self):
        pcm = bytes(range(256)) * 3
        seq, wall, sr, ch, payload = unpack(pack(7, 123456, pcm, 48000, 2))
        self.assertEqual((seq, wall, sr, ch, payload), (7, 123456, 48000, 2, pcm))

    def test_header_size_and_datagram(self):
        self.assertEqual(HDR.size, 13)
        self.assertEqual(Config().datagram_size, 973)   # 5 ms, 48 kHz, stereo

    def test_bad_magic(self):
        d = bytearray(pack(1, 0, b"\0" * 8, 48000, 2))
        d[0:2] = b"XX"
        with self.assertRaises(ValueError):
            unpack(bytes(d))
        self.assertEqual(MAGIC, b"DJ")                  # kept for compatibility

    def test_sequence_wraparound(self):
        seq, *_ = unpack(pack(2 ** 32 + 5, 2 ** 32 + 9, b"", 48000, 2))
        self.assertEqual(seq, 5)


class JitterTest(unittest.TestCase):
    def j(self):
        return Jitter(48000, 2, 100)

    def test_in_order(self):
        j = self.j()
        for s in (10, 11, 12):
            j.push(s, b"%d" % s)
        self.assertEqual([j.pop(), j.pop(), j.pop(), j.pop()], [b"10", b"11", b"12", None])

    def test_reorder(self):
        j = self.j()
        j.push(0, b"a")
        j.push(2, b"c")
        j.push(1, b"b")
        self.assertEqual([j.pop(), j.pop(), j.pop()], [b"a", b"b", b"c"])

    def test_duplicates_counted(self):
        j = self.j()
        j.push(0, b"a")
        j.push(1, b"b")
        j.push(1, b"b")
        self.assertEqual(j.dups, 1)

    def test_late_packets_dropped(self):
        j = self.j()
        j.push(5, b"x")
        j.pop()
        j.push(3, b"late")
        self.assertEqual(j.depth(), 0)

    def test_gap_skip(self):
        j = Jitter(1000, 1, 5)            # jit = 5 frames
        j.push(0, b"0")
        self.assertEqual(j.pop(), b"0")
        for s in range(10, 20):           # sequence 1..9 never arrives
            j.push(s, b"%d" % s)
        self.assertIsNone(j.pop())        # skips the gap, then...
        out = [j.pop() for _ in range(10)]
        self.assertIn(b"19", out)
        self.assertGreater(j.dropped, 0)

    def test_trim_to(self):
        j = self.j()
        for s in range(20):
            j.push(s, b"%d" % s)
        self.assertEqual(j.trim_to(5), 15)
        self.assertEqual(j.depth(), 5)
        self.assertEqual(j.pop(), b"15")
        self.assertEqual(j.trim_to(10), 0)


if __name__ == "__main__":
    unittest.main()
