"""Type text on PyUI's on-screen keyboard by injecting keypad events on event3.
usage: kbdtype.py "retro"      (then START is pressed automatically)
"""
import struct, sys, time

KEYS = [
    ["`", "!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "_", "="],
    ["~", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-", "+"],
    ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "[", "]", "\\"],
    ["⇪", "a", "s", "d", "f", "g", "h", "j", "k", "l", ";", "'", "←"],
    ["↑", " ", "z", "x", "c", "v", "b", "n", "m", ",", ".", "/", "↵"],
]
POS = {}
for r, row in enumerate(KEYS):
    for c, k in enumerate(row):
        if k not in POS:
            POS[k] = (r, c)

UP, DOWN, LEFT, RIGHT, A, START = 103, 108, 105, 106, 57, 28
fd = open("/dev/input/event3", "wb", buffering=0)

def ev(t, c, v):
    fd.write(struct.pack("llHHi", 0, 0, t, c, v))

def press(code):
    ev(1, code, 1); ev(0, 0, 0); time.sleep(0.06)
    ev(1, code, 0); ev(0, 0, 0); time.sleep(0.10)

text = sys.argv[1].lower()
r, c = 0, 0
for ch in text:
    if ch not in POS:
        continue
    tr, tc = POS[ch]
    width = len(KEYS[r]) if (r < len(KEYS) - 1 or True) else 13
    while r != tr:
        press(DOWN if r < tr else UP)
        r = r + 1 if r < tr else r - 1
        if r > 4:
            r = 4
        if r < 0:
            r = 0
    # column movement, allowing wrap like the keyboard does
    guard = 0
    while c != tc and guard < 30:
        press(RIGHT if c < tc else LEFT)
        c = (c + 1) % 13 if c < tc else (c - 1) % 13
        guard += 1
    press(A)
print("typed", text)
press(START)
print("start sent")
