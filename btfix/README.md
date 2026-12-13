# BTFix — điều khiển trực tiếp chip Bluetooth WCN7850 (RedMagic 9 Pro / NX769J)

Cập nhật: 2026-12-13

Bộ công cụ này bỏ qua HAL Bluetooth của Qualcomm và đưa chip **WCN7850** lên thành thiết bị `hci0` thật của kernel, để dùng được bằng socket HCI (hoặc BlueZ sau này).

## 1. Cách dùng nhanh

Trong Termux (không cần gõ `su` trước):

```
btfix
```

Menu hiện ra, gõ số rồi Enter:

| Số | Lệnh | Việc làm |
|----|------|----------|
| 1 | start | Tắt Bluetooth hệ thống, dừng HAL, nạp firmware, tạo `hci0` |
| 2 | scan | Quét Bluetooth Classic + BLE qua `hci0` |
| 3 | stop | Tắt `hci0`, tắt nguồn chip, bật lại HAL và các cài đặt cũ |
| 4 | status | Xem trạng thái chi tiết |
| 5 | log | Xem 40 dòng log cuối |
| 6 | start --log | Như start, kèm ghi log từng byte của cầu nối |
| 0 | thoát | Thoát menu (nếu `hci0` còn chạy, script nhắc bạn chọn stop) |

Dùng thẳng lệnh cũng được: `btfix start`, `btfix scan`, `btfix stop`, `btfix status`, `btfix log`.

**Lưu ý:** khi `hci0` đang chạy, Bluetooth hệ thống (tai nghe, chuột, bàn phím...) **không dùng được**. Xong việc nhớ chọn `stop`.

### Tạo lệnh `btfix` (làm một lần)

```
echo 'btfix() { sh /storage/emulated/0/RM9/BTFix/btfix.sh "$@"; }' >> ~/.bashrc
source ~/.bashrc
echo '[ -f ~/.bashrc ] && . ~/.bashrc' >> ~/.bash_profile
```

Không dùng hàm thì chạy trực tiếp: `sh /storage/emulated/0/RM9/BTFix/btfix.sh`.

## 2. Yêu cầu

- Máy đã root (KernelSU Next), Termux đã được cấp quyền root.
- `python3` trong Termux (`pkg install python`).
- Firmware của máy ở `/vendor/bt_firmware/image/`: `hmtbtfw20.tlv`, `hmtnv20.bin`.
- Địa chỉ Bluetooth lưu ở `/mnt/vendor/persist/.bt_nv.bin` (script đọc để vá vào NVM giống HAL).
- Kernel có `hci_uart` với H4 (`CONFIG_BT_HCIUART_H4=y`). Máy này **không** có `/dev/vhci`.

## 3. Các file trong thư mục

| File | Vai trò |
|------|---------|
| `btfix.sh` | Trình khởi chạy: menu, dừng/bật HAL, chạy cầu nối ở nền, khôi phục |
| `bt_stage3.py` | Khởi tạo chip rồi chạy **cầu nối** `ttyHS0 ↔ pty ↔ kernel` để tạo `hci0` |
| `bt_stage2.py` | Hàm dùng chung (cấp nguồn, đổi baud, nạp firmware). **Phải nằm cùng thư mục** với `bt_stage3.py`. Chạy riêng cũng được để thử chip mà không tạo `hci0` |
| `hci_scan.py` | Công cụ thử: đọc địa chỉ và version, quét Classic + BLE, in số liệu của kernel |
| `btfix.log` | Log của cầu nối (sinh ra khi chạy) |
| `README.md` | File này |

Các file khác tự sinh khi chạy:

- `/data/local/tmp/btfix/` — lưu PID và cài đặt cũ để `stop` khôi phục.
- `/sdcard/Download/bridge_log.txt` — chỉ có khi `start --log`, ghi khoảng 400 KB byte đầu.

## 4. Cách hoạt động

```
chip WCN7850 ⇄ /dev/ttyHS0 ⇄ [bt_stage3.py: xử lý IBS, lọc gói] ⇄ pty ⇄ kernel (N_HCI, H4) → hci0
```

Vì sao cần cầu nối: chip dùng giao thức ngủ nội bộ IBS (`0xFD` đánh thức, `0xFC` xác nhận, `0xFE` báo ngủ). Kernel H4 thuần không biết giao thức này, nên script giữ UART, tự trả lời IBS, rồi chuyển các gói HCI sạch qua một pty để kernel gắn thành `hci0`.

Trình tự khởi tạo (lấy từ `strace` HAL `vendor.bluetooth-1-1-qti`, khớp với kết quả chạy thật):

1. `ioctl` trên `/dev/btpower`, mã `0xBFAD`: arg `0` rồi `1` (tắt rồi bật nguồn chip).
2. Mở `/dev/ttyHS0`: 115200 8N1, `CRTSCTS`, thêm ioctl riêng `0x54ED` arg `0x40`.
3. Gửi `01 00 FC 01 19` (đọc version ROM, trả 18 byte); đưa chipset id cho `btpower` qua ioctl `0xBFAE`.
4. Hạ RTS, gửi `FC48` tham số `0x11`, chuyển cổng sang **3,2 Mbaud**, bật lại RTS.
5. Nạp `hmtbtfw20.tlv` (274692 byte): 1131 gói, mỗi gói `01 00 FC F5 1E F3` + 243 byte. Gửi liên tục, **chỉ có một ack cuối**.
6. Gửi `01 00 FC 01 23` (hỏi board ID). HAL thử `hmtnv20.b00` (không có) rồi dùng `hmtnv20.bin`.
7. Nạp NVM (9352 byte, 39 gói), **ack từng gói**. Địa chỉ Bluetooth từ `persist` được vá vào offset 92 của ảnh NVM (HAL làm vậy, không gửi lệnh `FC14`).
8. Gửi `01 00 FC 01 20` (lệnh vendor `FC00` với tham số `0x20`) để **đọc** chuỗi build firmware, rồi `FC1D`, `FC09 02 00 0A`, `FC17 02 14 00` và cuối cùng `HCI Reset`.
9. Gọi ioctl `0xBFAD` với arg `2` (HAL làm ở bước này; ý nghĩa chính xác chưa rõ).
10. Gắn pty vào kernel (`N_HCI`, giao thức H4) để có `hci0`, rồi `HCIDEVUP`.

Firmware hiện tại: `BTFW.HAMILTON.2.0.1-00257-PATCHZ-1.46586.4`. Chip báo HCI 13.0 / LMP 13 (Bluetooth 5.4), manufacturer 29 (Qualcomm).

## 5. Những điều đã xác nhận trên máy

- Chạy đủ chuỗi trên, `hci0` ở trạng thái `UP RUNNING`, không lỗi nhận hay gửi.
- Quét Classic thấy thiết bị xung quanh.
- **BLE: lệnh quét cũ (`0x200B`/`0x200C`) bị chip từ chối với status 12 (0x0C)**. Phải dùng lệnh quét **mở rộng** (`0x2041`/`0x2042`) và đọc báo cáo `0x3E` subevent `0x0D`. `hci_scan.py` tự chuyển sang kiểu này.
- Chip gửi các gói ACL log debug (handle `0x2edc`); cầu nối bỏ chúng trước khi đưa lên kernel.
- Cần quyền root thật để mở socket HCI. `proot-distro` không mở được (`Permission denied`). Gói `bluez` không có trong repo Termux.

## 6. Chưa rõ

- Ý nghĩa ioctl `0x54ED`, các lệnh `FC1D`, `FC09`, `FC17` và ioctl `0xBFAD` arg `2` (đều phát lại giống HAL nên chạy tốt).
- Mã `0x11` trong `FC48` là 3,2 Mbaud theo bảng của driver `btqca` mainline; `strace` không in tốc độ thật, nhưng thực tế chạy được ở 3,2 Mbaud.
- Nguyên nhân chính xác của vài lần timeout trước khi sửa cầu nối (nghi do gói log debug và cách gửi gói chưa trọn vẹn).

## 7. Xử lý sự cố

| Triệu chứng | Cách xử lý |
|-------------|------------|
| `start` báo HAL không dừng | Tắt Bluetooth và Quét Bluetooth trong cài đặt, thử lại |
| `ttyHS0 is still held by PID ...` | HAL chưa dừng hẳn; chạy `stop` rồi `start` lại, hoặc khởi động lại máy |
| `Permission denied` | Cấp lại quyền root cho Termux trong KernelSU; nếu vẫn lỗi thì có thể do SELinux, gửi nguyên dòng lỗi |
| `start` chờ quá lâu rồi báo lỗi | Xem `btfix.log`; script tự khôi phục HAL |
| `hci_scan.py` timeout | Xem dòng `[after timeout]` (cờ và bộ đếm của kernel); chạy `start --log` rồi xem `bridge_log.txt` |
| `HCIDEVUP` lỗi errno 99 | Địa chỉ BD rỗng: kiểm tra file `persist` và dòng "BD address ... patched" trong log |
| Wi-Fi chớp hoặc rớt lúc cấp nguồn | Có thể xảy ra vì Wi-Fi dùng chung rail với chip BT; thường tự nối lại |
| Sau `stop`, Bluetooth hệ thống vẫn lỗi | Khởi động lại máy |
| `setsockopt` (HCI_FILTER) báo `Errno 22` | Chưa gặp với bản hiện tại. `hci_scan.py` dùng 16 byte (`<IIIH2x`); bản 14 byte cũng đã chạy qua dòng này. Nếu gặp, gửi nguyên dòng lỗi và phiên bản file đang dùng |

**Khôi phục khẩn cấp:** nếu mọi thứ rối, khởi động lại máy là về mặc định. Hoặc trong Termux:

```
su -c "start vendor.bluetooth-1-1-qti"
```

## 8. An toàn

- Firmware nạp vào **RAM** mỗi lần cấp nguồn, nên không có gì được ghi lâu dài vào chip qua các lệnh ở đây. Mỗi lần `start` đều bắt đầu bằng chu kỳ tắt/bật nguồn.
- File log và `strace` có thể chứa **địa chỉ Bluetooth của máy**. Che đi trước khi chia sẻ.
- `stop` khôi phục HAL và các cài đặt (Bluetooth, Quét Bluetooth) về trạng thái trước `start`.

## 9. Nhật ký

- 2026-12-13: Hoàn thành cầu nối và `hci0` chạy ổn định; thêm `hci_scan.py`; thêm `btfix.sh` có menu.
- 2026-12-13: Chạy tay từng bước (`bt_stage3.py` + `hci_scan.py`): `hci0` ở trạng thái `UP RUNNING`, đọc được địa chỉ và version, quét Classic thấy 3 đến 6 thiết bị, quét BLE mở rộng thấy khoảng 100 thiết bị, `err_rx 0`, `err_tx 0`.
- Lần chạy đầu của `btfix.sh`: *(ghi kết quả vào đây)*
