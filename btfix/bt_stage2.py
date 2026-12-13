#!/usr/bin/env python3
"""
Stage 2 (RedMagic 9 Pro / WCN7850): replay the HAL cold init, then talk to the chip.
  power cycle -> read ROM version -> ioctl 0xBFAE -> download hmtbtfw20.tlv
  -> board id -> download hmtnv20 NVM -> HCI Reset -> Read Local Version
Like the HAL it switches chip and host to 3.2 Mbaud (FC48) before the
download; --no-baud stays at 115200 (download then takes about 30 s). Like the HAL, the firmware chunks are
streamed with a single final ack; NVM chunks are acked one by one.
Run as root with the HAL stopped and Bluetooth off.  --keep = leave chip on.
"""
import os, sys, time, fcntl, termios, select, struct

BTPOWER = "/dev/btpower"
TTY = "/dev/ttyHS0"
IMG = "/vendor/bt_firmware/image/"
BT_CMD_PWR_CTRL = 0xBFAD
BT_CMD_CHIPSET_VERS = 0xBFAE
SEG = 243  # payload bytes per vendor chunk, same as the HAL


def holders(path):
    out = set()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        d = f"/proc/{pid}/fd"
        try:
            for fd in os.listdir(d):
                try:
                    if os.readlink(f"{d}/{fd}") == path:
                        out.add(pid)
                except OSError:
                    pass
        except OSError:
            pass
    return sorted(out)


def btpower_ioctl(req, val):
    fd = os.open(BTPOWER, os.O_RDWR | os.O_NONBLOCK)
    try:
        return fcntl.ioctl(fd, req, val)
    finally:
        os.close(fd)


def setspeed(fd, baud):
    a = termios.tcgetattr(fd)
    cc = a[6]
    cc[termios.VMIN] = 1
    cc[termios.VTIME] = 0
    cflag = (termios.CS8 | termios.CREAD | termios.HUPCL |
             termios.CLOCAL | termios.CRTSCTS | baud)
    termios.tcsetattr(fd, termios.TCSANOW, [0, 0, cflag, 0, baud, baud, cc])


TCGETS2, TCSETSW2 = 0x802C542A, 0x402C542C   # struct termios2 = 44 bytes
BOTHER, CBAUD = 0o010000, 0o010017
QCA_BAUD_3200000 = 0x11                     # code used by the HAL in FC48


def set_custom_baud(fd, baud):
    buf = bytearray(fcntl.ioctl(fd, TCGETS2, b"\0" * 44))
    i, o, c, l = struct.unpack_from("<4I", buf, 0)
    struct.pack_into("<4I", buf, 0, i, o, (c & ~CBAUD) | BOTHER, l)
    struct.pack_into("<2I", buf, 36, baud, baud)
    fcntl.ioctl(fd, TCSETSW2, bytes(buf))


def rts(fd, on):
    req = termios.TIOCMBIS if on else termios.TIOCMBIC
    fcntl.ioctl(fd, req, struct.pack("I", termios.TIOCM_RTS))


def rb(fd, n, deadline):
    out = b""
    while len(out) < n:
        left = deadline - time.time()
        if left <= 0:
            raise TimeoutError(f"timeout, got {out.hex()}")
        if select.select([fd], [], [], left)[0]:
            out += os.read(fd, n - len(out))
    return out


def read_event(fd, timeout=3.0):
    dl = time.time() + timeout
    while True:
        b = rb(fd, 1, dl)[0]
        if b == 0xFD:               # IBS wake indication from the chip
            os.write(fd, b"\xfc")
            continue
        if b in (0xFC, 0xFE):       # other IBS bytes
            continue
        if b == 0x02:               # ACL-framed firmware debug log (handle 0x2edc)
            hdr = rb(fd, 4, dl)
            rb(fd, hdr[2] | hdr[3] << 8, dl)
            continue
        if b != 0x04:
            raise RuntimeError(f"unexpected byte {b:02x}")
        evt, ln = rb(fd, 2, dl)
        return evt, rb(fd, ln, dl)


def write_all(fd, b):
    while b:
        b = b[os.write(fd, b):]


def wait_cc(fd, op, timeout=3.0):
    """Wait for the Command Complete event of opcode bytes `op`."""
    while True:
        evt, p = read_event(fd, timeout)
        if evt == 0x0E and p[1:3] == op:
            return p
        print(f"  (other event {evt:02x}: {p.hex()})")


def command(fd, pkt, timeout=3.0):
    """Send one HCI command packet (with 0x01 type byte), return the
    Command Complete parameters (ncmd, opcode, status, ...)."""
    write_all(fd, pkt)
    return wait_cc(fd, pkt[1:3], timeout)


def vendor_chunks(fd, data, label, ack_each):
    """HAL behaviour: firmware = stream every chunk, ONE final ack;
    NVM = one ack per chunk."""
    n = (len(data) + SEG - 1) // SEG
    for i in range(n):
        part = data[i * SEG:(i + 1) * SEG]
        pkt = bytes([0x01, 0x00, 0xFC, len(part) + 2, 0x1E, len(part)]) + part
        if ack_each:
            p = command(fd, pkt)
            if p[3] != 0:
                raise RuntimeError(f"{label} chunk {i + 1}/{n}: status {p[3]:02x}")
        else:
            write_all(fd, pkt)
        if (i + 1) % 100 == 0 or i + 1 == n:
            print(f"  {label}: {i + 1}/{n} sent")
    if not ack_each:
        p = wait_cc(fd, b"\x00\xfc", timeout=5.0)
        if p[3] != 0:
            raise RuntimeError(f"{label}: final status {p[3]:02x}")
        print(f"  {label}: final ack OK ({p.hex()})")


def wake(fd):
    os.write(fd, b"\xfd")
    dl = time.time() + 0.3
    try:
        while True:
            if rb(fd, 1, dl)[0] == 0xFC:
                return True
    except TimeoutError:
        return False


def main():
    keep = "--keep" in sys.argv
    if os.geteuid() != 0:
        sys.exit("Run as root (su).")
    h = holders(TTY)
    if h:
        sys.exit(f"{TTY} is still held by PID {h}. Stop the HAL first.")

    fw = open(IMG + "hmtbtfw20.tlv", "rb").read()
    nvpath = next((IMG + n for n in ("hmtnv20.b00", "hmtnv20.bin")
                   if os.path.exists(IMG + n)), None)
    nv = open(nvpath, "rb").read()
    print(f"fw {len(fw)} bytes (HAL log: 274692), "
          f"nvm {os.path.basename(nvpath)} {len(nv)} bytes (HAL log: 9352)")

    print("power cycle (0 -> 1)...")
    btpower_ioctl(BT_CMD_PWR_CTRL, 0)
    btpower_ioctl(BT_CMD_PWR_CTRL, 1)

    fd = os.open(TTY, os.O_RDWR | os.O_NOCTTY)
    try:
        termios.tcflush(fd, termios.TCIOFLUSH)
        setspeed(fd, termios.B9600)
        termios.tcflush(fd, termios.TCIOFLUSH)
        setspeed(fd, termios.B115200)
        try:
            fcntl.ioctl(fd, 0x54ED, 0x40)
        except OSError as e:
            print("warn: ioctl 0x54ED failed:", e)
        r = fcntl.ioctl(fd, termios.TIOCMGET, struct.pack("I", 0))
        v = struct.unpack("I", r)[0] | termios.TIOCM_DTR | termios.TIOCM_RTS
        fcntl.ioctl(fd, termios.TIOCMSET, struct.pack("I", v))

        p = command(fd, bytes.fromhex("0100fc0119"))
        print("ROM version reply:", p.hex())
        soc = struct.unpack("<I", p[-4:])[0]
        btpower_ioctl(BT_CMD_CHIPSET_VERS, soc)
        print(f"chipset version 0x{soc:08x} handed to btpower")

        if "--no-baud" not in sys.argv:
            # same as the HAL: RTS low, FC48, drain, switch host to 3.2 Mbaud,
            # RTS high, then read the reply at the new speed
            rts(fd, False)
            write_all(fd, bytes([0x01, 0x48, 0xFC, 0x01, QCA_BAUD_3200000]))
            termios.tcdrain(fd)
            set_custom_baud(fd, 3200000)
            rts(fd, True)
            p = wait_cc(fd, b"\x48\xfc")
            print("baud change reply at 3.2 Mbaud:", p.hex())

        print("downloading firmware...")
        t0 = time.time()
        vendor_chunks(fd, fw, "fw", ack_each=False)
        print(f"  done in {time.time() - t0:.1f} s")

        p = command(fd, bytes.fromhex("0100fc0123"))
        print("board id reply:", p.hex())

        print("downloading NVM...")
        vendor_chunks(fd, nv, "nvm", ack_each=True)

        p = command(fd, bytes.fromhex("0100fc0120"))
        print("firmware build:", p[6:6 + p[5]].decode(errors="replace"))

        # the HAL sends these four vendor commands before HCI Reset
        for name, hx in (("FC1D", "011dfc00"), ("FC09", "0109fc02000a"),
                         ("FC17", "0117fc021400")):
            p = command(fd, bytes.fromhex(hx))
            print(f"{name}: status {p[3]:02x}, {len(p)} bytes: {p[:16].hex()}")

        try:
            p = command(fd, bytes.fromhex("01030c00"))
        except TimeoutError:
            print("no reply to HCI Reset; trying IBS wake and retrying once")
            print("wake ack:", wake(fd))
            p = command(fd, bytes.fromhex("01030c00"))
        print("HCI Reset:", "OK" if p[3] == 0 else f"status {p[3]:02x}")
        try:  # the HAL calls PWR_CTRL with arg 2 right after HCI Reset
            btpower_ioctl(BT_CMD_PWR_CTRL, 2)
        except OSError as e:
            print("warn: btpower ioctl arg 2 failed:", e)

        wake(fd)
        p = command(fd, bytes.fromhex("01011000"))
        st, hv, hr, lv, mf, ls = struct.unpack("<BBHBHH", p[3:12])
        print(f"Local version: status {st}, HCI {hv}.{hr}, LMP {lv}, "
              f"manufacturer {mf} (29 = Qualcomm), LMP subver 0x{ls:04x}")
    finally:
        os.close(fd)
        if not keep:
            btpower_ioctl(BT_CMD_PWR_CTRL, 0)
            print("chip powered off.")
    print("Now restore the HAL:  start vendor.bluetooth-1-1-qti  (or reboot)")


if __name__ == "__main__":
    main()
