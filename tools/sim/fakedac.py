import sys, time
# Real-DAC-like: consumes at a fixed rate; if starved it does NOT catch up.
ratio=float(sys.argv[1]); bps=48000*4*ratio; blk=4800; inp=sys.stdin.buffer
nxt=time.monotonic()
while True:
    d=inp.read(blk)
    if not d: break
    now=time.monotonic()
    if now>nxt+0.02: nxt=now          # was starved: restart the clock, no burst
    nxt+=len(d)/bps; s=nxt-time.monotonic()
    if s>0: time.sleep(s)
