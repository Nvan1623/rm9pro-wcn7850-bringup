#!/usr/bin/env python3
"""
Talk to the kernel's hci0 (created by bt_stage3.py) over a raw HCI socket.
  python3 hci_scan.py [dev_index]      (run as root, in a second Termux session)
Reads BD address and local version, then does a classic inquiry and an LE scan.
"""
import ctypes, fcntl, select, socket, struct, sys, time

DEV = int(sys.argv[1]) if len(sys.argv) > 1 else 0
SCAN_SECONDS = 6

libc = ctypes.CDLL(None, use_errno=True)
s = socket.socket(31, socket.SOCK_RAW, 1)          # AF_BLUETOOTH, BTPROTO_HCI


class SockaddrHci(ctypes.Structure):
    _fields_ = [("family", ctypes.c_ushort), ("dev", ctypes.c_ushort),
                ("channel", ctypes.c_ushort)]


addr = SockaddrHci(31, DEV, 0)                      # HCI_CHANNEL_RAW
if libc.bind(s.fileno(), ctypes.byref(addr), ctypes.sizeof(addr)) != 0:
    e = ctypes.get_errno()
    sys.exit(f"bind to hci{DEV} failed: errno {e} (19 = no such device)")
# receive every HCI event
s.setsockopt(0, 2, struct.pack("<IIIH2x", 1 << 4, 0xFFFFFFFF, 0xFFFFFFFF, 0))


HCIGETDEVINFO = 0x800448D3          # _IOR('H', 211, int), struct hci_dev_info = 92 bytes
FLAGS = ["UP", "INIT", "RUNNING", "PSCAN", "ISCAN", "AUTH", "ENCRYPT", "INQUIRY", "RAW"]


def devinfo(tag):
    """Kernel's own view of hci0: flags and counters (commands sent, events seen)."""
    buf = bytearray(struct.pack("<H", DEV) + b"\0" * 90)
    try:
        fcntl.ioctl(s.fileno(), HCIGETDEVINFO, buf, True)
    except OSError as e:
        print(f"[{tag}] HCIGETDEVINFO failed: {e}")
        return
    flags = struct.unpack_from("<I", buf, 16)[0]
    err_rx, err_tx, cmd_tx, evt_rx, acl_tx, acl_rx = struct.unpack_from("<6I", buf, 52)
    names = [n for i, n in enumerate(FLAGS) if flags >> i & 1] or ["DOWN"]
    print(f"[{tag}] flags {' '.join(names)} | cmd_tx {cmd_tx} evt_rx {evt_rx} "
          f"err_rx {err_rx} err_tx {err_tx} acl_rx {acl_rx}")


def fmt(b6):
    return ":".join("%02X" % x for x in reversed(b6))


def send(op, params=b""):
    s.send(struct.pack("<BHB", 1, op, len(params)) + params)


def events(timeout):
    end = time.time() + timeout
    while True:
        left = end - time.time()
        if left <= 0:
            return
        if select.select([s], [], [], left)[0]:
            p = s.recv(1024)
            if len(p) >= 3 and p[0] == 4:
                yield p[1], p[3:3 + p[2]]


def command(op, params=b"", timeout=3.0):
    send(op, params)
    for evt, d in events(timeout):
        if evt == 0x0E and len(d) >= 3 and struct.unpack("<H", d[1:3])[0] == op:
            return d[3:]
        if evt == 0x0F and len(d) >= 4 and struct.unpack("<H", d[2:4])[0] == op:
            return d[:1]
    raise TimeoutError(f"no reply to opcode {op:04x}")


devinfo("start")
try:
    r = command(0x1009)
    print("status", r[0], "BD address", fmt(r[1:7]) if r[0] == 0 else "(none)")
except TimeoutError:
    print("Read BD Addr timeout")
    devinfo("after timeout")

try:
    r = command(0x1001)
except TimeoutError:
    devinfo("after timeout")
    sys.exit("Read Local Version timed out: the controller did not answer through hci0")
st, hv, hr, lv, mf, ls = struct.unpack("<BBHBHH", r[:9])
print(f"local version: status {st}, HCI {hv}.{hr}, LMP {lv}, manufacturer {mf}, subver 0x{ls:04x}")

# ---- classic inquiry (with RSSI) ----
print("classic inquiry...")
command(0x0C45, b"\x02")                                  # inquiry mode = RSSI/EIR
st = command(0x0401, bytes([0x33, 0x8B, 0x9E, 5, 0]))     # GIAC, 5*1.28 s
print("inquiry start status:", st[0])
seen = {}
for evt, d in events(SCAN_SECONDS + 3):
    if evt in (0x22, 0x2F) and len(d) >= 15:
        n = 1 if evt == 0x2F else d[0]
        for i in range(n):
            o = 1 + i * (255 if evt == 0x2F else 14)
            seen[fmt(d[o:o + 6])] = struct.unpack("b", d[o + 13:o + 14])[0]
    elif evt == 0x02 and len(d) >= 15:
        for i in range(d[0]):
            seen.setdefault(fmt(d[1 + i * 14:7 + i * 14]), None)
    elif evt == 0x01:
        break
print(f"classic devices: {len(seen)}")
for a, rssi in seen.items():
    print("  ", a, "rssi", rssi)

# ---- LE scan (legacy commands first, extended ones if the controller refuses) ----
print("LE scan...")


def quiet(op, params):
    try:
        return command(op, params)[0]
    except TimeoutError:
        return None


# clear any scan state first (status is not important here)
quiet(0x200C, b"\x00\x00")                       # legacy scan disable
quiet(0x2042, b"\x00\x00\x00\x00\x00\x00")       # extended scan disable

mode = "legacy"
st1 = command(0x200B, struct.pack("<BHHBB", 1, 0x10, 0x10, 0, 0))[0]
st2 = command(0x200C, b"\x01\x00")[0] if st1 == 0 else None
print(f"legacy scan: set params status {st1}, enable status {st2}")
if st1 != 0 or st2 != 0:
    mode = "extended"
    st1 = command(0x2041, struct.pack("<BBB", 0, 0, 1) + struct.pack("<BHH", 1, 0x10, 0x10))[0]
    st2 = command(0x2042, struct.pack("<BBHH", 1, 0, 0, 0))[0] if st1 == 0 else None
    print(f"extended scan: set params status {st1}, enable status {st2}")

le = {}
for evt, d in events(SCAN_SECONDS):
    if evt != 0x3E or not d:
        continue
    if d[0] == 0x02:                                  # legacy advertising report
        o = 2
        for _ in range(d[1]):
            if o + 9 > len(d):
                break
            ln = d[o + 8]
            rssi = struct.unpack("b", d[o + 9 + ln:o + 10 + ln])[0] if o + 9 + ln < len(d) else None
            le[fmt(d[o + 2:o + 8])] = rssi
            o += 10 + ln
    elif d[0] == 0x0D:                                # extended advertising report
        o = 2
        for _ in range(d[1]):
            if o + 24 > len(d):
                break
            ln = d[o + 23]
            le[fmt(d[o + 3:o + 9])] = struct.unpack("b", d[o + 13:o + 14])[0]
            o += 24 + ln

if mode == "legacy":
    quiet(0x200C, b"\x00\x00")
else:
    quiet(0x2042, b"\x00\x00\x00\x00\x00\x00")
print(f"LE devices ({mode}): {len(le)}")
for a, rssi in le.items():
    print("  ", a, "rssi", rssi)
devinfo("end")
