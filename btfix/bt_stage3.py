#!/usr/bin/env python3
"""
Stage 3 (RedMagic 9 Pro / WCN7850): turn the chip into a kernel hci0.

No /dev/vhci on this kernel and plain N_HCI on ttyHS0 cannot speak the chip's
in-band sleep protocol (IBS: 0xFD wake-ind, 0xFC wake-ack, 0xFE sleep-ind).
So:  chip <-> ttyHS0 <-> this script (handles IBS) <-> pty master
     pty slave  --N_HCI + H4-->  kernel hci0

Keep bt_stage2.py in the same folder (its helpers are imported).
Run as root with the HAL stopped and Bluetooth off. It keeps running until
Ctrl+C (closing it removes hci0). --keep = don't power the chip off at exit,
--no-up = don't bring hci0 up automatically, --log = write every byte that
crosses the bridge to /sdcard/Download/bridge_log.txt (first ~400 KB).
"""
import os, sys, time, fcntl, termios, select, struct, threading, tty, socket, traceback, signal

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bt_stage2 as b

N_HCI = 15
HCIUARTSETPROTO = 0x400455C8     # _IOW('U', 200, int)
HCIUARTGETDEVICE = 0x800455CA    # _IOR('U', 202, int)
HCIDEVUP = 0x400448C9            # _IOW('H', 201, int)
HCI_UART_H4 = 0
PERSIST_BDADDR = "/mnt/vendor/persist/.bt_nv.bin"   # 01 00 06 + 6 bytes (as the HAL reads it)
BDADDR_OFF = 92                                    # offset inside hmtnv20.bin seen in the HAL log

# H4 packet type -> (header length, function(header) -> payload length)
H4 = {
    0x04: (2, lambda h: h[1]),                      # event
    0x02: (4, lambda h: h[2] | h[3] << 8),          # ACL
    0x03: (3, lambda h: h[2]),                      # SCO
    0x05: (4, lambda h: (h[2] | h[3] << 8) & 0x3FFF),  # ISO
}


def bring_up():
    """Same sequence as bt_stage2.py (verified), returns the open UART fd."""
    fw = open(b.IMG + "hmtbtfw20.tlv", "rb").read()
    nvpath = next((b.IMG + n for n in ("hmtnv20.b00", "hmtnv20.bin")
                   if os.path.exists(b.IMG + n)), None)
    nv = bytearray(open(nvpath, "rb").read())

    # The HAL patches the persisted BD address into the NVM image (offset 92,
    # 6 bytes, as stored) before downloading it. It never sends FC14.
    try:
        pb = open(PERSIST_BDADDR, "rb").read()
        if pb[:3] == b"\x01\x00\x06" and len(pb) >= 9 and len(nv) >= BDADDR_OFF + 6:
            was_zero = not any(nv[BDADDR_OFF:BDADDR_OFF + 6])
            nv[BDADDR_OFF:BDADDR_OFF + 6] = pb[3:9]
            print("BD address from persist patched into NVM"
                  + ("" if was_zero else " (the NVM bytes there were not zero)"))
        else:
            print("warn: unexpected persist file format, NVM left unpatched")
    except OSError as e:
        print("warn: cannot read persisted BD address:", e)
    nv = bytes(nv)

    print("power cycle (0 -> 1)...")
    b.btpower_ioctl(b.BT_CMD_PWR_CTRL, 0)
    b.btpower_ioctl(b.BT_CMD_PWR_CTRL, 1)

    fd = os.open(b.TTY, os.O_RDWR | os.O_NOCTTY)
    termios.tcflush(fd, termios.TCIOFLUSH)
    b.setspeed(fd, termios.B9600)
    termios.tcflush(fd, termios.TCIOFLUSH)
    b.setspeed(fd, termios.B115200)
    try:
        fcntl.ioctl(fd, 0x54ED, 0x40)
    except OSError as e:
        print("warn: ioctl 0x54ED failed:", e)
    r = fcntl.ioctl(fd, termios.TIOCMGET, struct.pack("I", 0))
    v = struct.unpack("I", r)[0] | termios.TIOCM_DTR | termios.TIOCM_RTS
    fcntl.ioctl(fd, termios.TIOCMSET, struct.pack("I", v))

    p = b.command(fd, bytes.fromhex("0100fc0119"))
    soc = struct.unpack("<I", p[-4:])[0]
    b.btpower_ioctl(b.BT_CMD_CHIPSET_VERS, soc)

    b.rts(fd, False)
    b.write_all(fd, bytes([0x01, 0x48, 0xFC, 0x01, b.QCA_BAUD_3200000]))
    termios.tcdrain(fd)
    b.set_custom_baud(fd, 3200000)
    b.rts(fd, True)
    b.wait_cc(fd, b"\x48\xfc")

    print("downloading firmware + NVM...")
    b.vendor_chunks(fd, fw, "fw", ack_each=False)
    b.command(fd, bytes.fromhex("0100fc0123"))
    b.vendor_chunks(fd, nv, "nvm", ack_each=True)
    p = b.command(fd, bytes.fromhex("0100fc0120"))
    print("firmware build:", p[6:6 + p[5]].decode(errors="replace"))
    for hx in ("011dfc00", "0109fc02000a", "0117fc021400"):
        b.command(fd, bytes.fromhex(hx))
    p = b.command(fd, bytes.fromhex("01030c00"))
    print("HCI Reset:", "OK" if p[3] == 0 else f"status {p[3]:02x}")
    try:
        b.btpower_ioctl(b.BT_CMD_PWR_CTRL, 2)
    except OSError as e:
        print("warn: btpower ioctl arg 2 failed:", e)
    return fd


DEBUG_ACL_HANDLE = 0x0EDC   # firmware log packets: ACL handle 0x2edc (flags stripped)


class Rx:
    """Chip -> host stream: strip IBS bytes sitting between H4 packets, deliver
    whole packets only, and drop the firmware's ACL debug-log packets."""

    def __init__(self):
        self.state, self.kind, self.hdr, self.left = "type", None, bytearray(), 0
        self.pkt = bytearray()
        self.dropped = 0

    def _done(self, out):
        p = self.pkt
        if p[0] == 0x02 and (p[1] | p[2] << 8) & 0x0FFF == DEBUG_ACL_HANDLE:
            self.dropped += 1
        else:
            out += p
        self.pkt = bytearray()
        self.state = "type"

    def feed(self, data, on_ibs):
        out = bytearray()
        for x in data:
            if self.state == "type":
                if x in (0xFC, 0xFD, 0xFE):
                    on_ibs(x)
                elif x in H4:
                    self.kind, self.hdr, self.state = x, bytearray(), "hdr"
                    self.pkt = bytearray([x])
                continue                       # unknown byte: dropped
            self.pkt.append(x)
            if self.state == "hdr":
                self.hdr.append(x)
                hl, fn = H4[self.kind]
                if len(self.hdr) == hl:
                    self.left = fn(self.hdr)
                    if self.left:
                        self.state = "body"
                    else:
                        self._done(out)
            else:
                self.left -= 1
                if self.left == 0:
                    self._done(out)
        return bytes(out)


LOGFILE = "/sdcard/Download/bridge_log.txt"


def bridge(uart, master, stop, stats, log=None):
    asleep, waking, wake_t, tries = True, False, 0.0, 0
    pending = bytearray()
    rx = Rx()
    t_start = time.time()

    def note(tag, data=b""):
        if log is not None and log.tell() < 400_000:
            log.write(f"{time.time() - t_start:9.3f} {tag} {bytes(data)[:48].hex()}"
                      f"{'...' if len(data) > 48 else ''} ({len(data)})\n")
            log.flush()

    def ibs(x):
        nonlocal asleep, waking, tries
        stats["ibs_%02x" % x] = stats.get("ibs_%02x" % x, 0) + 1
        note("IBS<", bytes([x]))
        if x == 0xFD:                  # chip wants to talk: ack, chip is awake
            os.write(uart, b"\xfc")
            asleep = False
        elif x == 0xFC:                # chip acked our wake-up
            asleep, waking, tries = False, False, 0
        elif x == 0xFE:                # chip going to sleep
            asleep = True

    try:
        while not stop.is_set():
            r, _, _ = select.select([uart, master], [], [], 0.05)
            if uart in r:
                raw = os.read(uart, 4096)
                note("UART<", raw)
                out = rx.feed(raw, ibs)
                stats["dbg_acl_dropped"] = rx.dropped
                if out:
                    note("->kernel", out)
                    os.write(master, out)
                    stats["rx"] = stats.get("rx", 0) + len(out)
            if master in r:
                got = os.read(master, 4096)
                note("kernel->", got)
                pending += got
            if pending:
                if asleep:
                    now = time.time()
                    if tries >= 4:         # chip never acked: just send
                        asleep = False
                    elif not waking or now - wake_t > 0.2:
                        os.write(uart, b"\xfd")
                        note("IBS> wake", b"\xfd")
                        waking, wake_t, tries = True, now, tries + 1
                if not asleep:
                    note("UART>", pending)
                    b.write_all(uart, bytes(pending))
                    stats["tx"] = stats.get("tx", 0) + len(pending)
                    pending.clear()
    except Exception:
        traceback.print_exc()
        stop.set()


def main():
    keep = "--keep" in sys.argv
    if os.geteuid() != 0:
        sys.exit("Run as root (su).")
    # make `kill` (SIGTERM) and Ctrl+C both end in the clean shutdown path,
    # even when started in the background (where SIGINT is ignored by default)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    h = b.holders(b.TTY)
    if h:
        sys.exit(f"{b.TTY} is still held by PID {h}. Stop the HAL first.")

    uart = bring_up()
    stop, stats = threading.Event(), {}
    master, slave = os.openpty()
    tty.setraw(slave)
    log = open(LOGFILE, "w") if "--log" in sys.argv else None
    t = threading.Thread(target=bridge, args=(uart, master, stop, stats, log), daemon=True)
    t.start()
    try:
        fcntl.ioctl(slave, termios.TIOCSETD, struct.pack("i", N_HCI))
        fcntl.ioctl(slave, HCIUARTSETPROTO, HCI_UART_H4)
        idx = struct.unpack("i", fcntl.ioctl(slave, HCIUARTGETDEVICE, struct.pack("i", 0)))[0]
        print(f"hci{idx} registered in the kernel")
        if "--no-up" not in sys.argv:
            s = socket.socket(31, socket.SOCK_RAW, 1)   # AF_BLUETOOTH, BTPROTO_HCI
            try:
                fcntl.ioctl(s.fileno(), HCIDEVUP, idx)
                print(f"hci{idx} is UP")
            except OSError as e:
                print(f"HCIDEVUP: {e} (errno {e.errno}; 114 = already up)")
            s.close()
        print("Running. Use hci%d from another root shell. Ctrl+C to stop." % idx)
        while t.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    except OSError as e:
        print("attach failed:", e)
    finally:
        print("stats:", stats)
        stop.set()
        t.join(1)
        for fd in (slave, master, uart):
            try:
                os.close(fd)
            except OSError:
                pass
        if not keep:
            b.btpower_ioctl(b.BT_CMD_PWR_CTRL, 0)
            print("chip powered off.")
        print("Now restore the HAL:  start vendor.bluetooth-1-1-qti  (or reboot)")


if __name__ == "__main__":
    main()
