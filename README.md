# rm9pro-wcn7850-bringup

Userspace bring-up of the **Qualcomm WCN7850** Bluetooth chip on the **RedMagic 9 Pro (NX769J)**,
without the vendor Bluetooth HAL, ending with a normal kernel `hci0`.
Reference material for a from-scratch Linux port (Project Aloha).

*For research and education on your own device. Use at your own risk. No firmware or
vendor binaries are included: the scripts read them from the phone at run time.*

## What is here

| Path | Content |
|------|---------|
| [`btfix/`](btfix/) | Termux + root toolkit: launcher with menu, firmware loader, IBS bridge, HCI test scanner. Full usage in [`btfix/README.md`](btfix/README.md) (Vietnamese). |
| [`docs/aloha-notes.md`](docs/aloha-notes.md) | What a Linux port needs from this chip: init sequence, file names, hardware facts, open questions (Vietnamese). |

## Summary (English)

The vendor HAL runs HCI in userspace over `/dev/ttyHS0`, so the kernel never creates `hci0`.
`btfix` stops the HAL, powers the chip through `/dev/btpower`, switches the UART to 3.2 Mbaud,
downloads the TLV firmware and NVM (copying the HAL's own sequence, captured with `strace`),
then bridges the UART to a pty attached to the kernel's `N_HCI` line discipline. The bridge
answers the chip's in-band sleep protocol (IBS: `0xFD`/`0xFC`/`0xFE`), which plain kernel H4
cannot. Result: a working `hci0` (classic inquiry, LE scan using the *extended* commands; the
chip rejects legacy LE scan with status `0x0C`).

## Not included on purpose

Firmware (`hmtbtfw20.tlv`, `hmtnv20.bin`), `strace`/HAL logs and your device's Bluetooth address.
The `.gitignore` blocks them. Never commit them.
