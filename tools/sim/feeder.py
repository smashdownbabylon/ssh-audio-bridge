import sys, time, math
sys.path.insert(0, sys.argv[1])
from bridge.wire import pack
fr=240; out=sys.stdout.buffer; t0=time.monotonic(); seq=0
while time.monotonic()-t0 < float(sys.argv[2]):
    due = t0 + seq*fr/48000
    # network stall: every 2 s, hold 80 ms then burst
    if (seq % 400) == 0 and seq: time.sleep(0.08)
    now=time.monotonic()
    if due>now: time.sleep(due-now)
    pcm=b"".join(int(8000*math.sin(2*math.pi*440*(seq*fr+i)/48000)).to_bytes(2,'little',signed=True)*2 for i in range(fr))
    out.write(pack(seq, 0, pcm, 48000, 2)); out.flush(); seq+=1
