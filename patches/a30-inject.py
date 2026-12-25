import struct, sys, time, os
dev = os.environ.get("INJ_DEV", "/dev/input/event3")
fd = open(dev, 'wb', buffering=0)
def ev(t, c, v):
    fd.write(struct.pack('llHHi', 0, 0, t, c, v))
for code in [int(a) for a in sys.argv[1:]]:
    ev(1, code, 1)
    ev(0, 0, 0)
    time.sleep(0.08)
    ev(1, code, 0)
    ev(0, 0, 0)
    time.sleep(0.12)
    print("injected", dev, code)
