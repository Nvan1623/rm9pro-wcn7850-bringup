# Ghi chú cho Project Aloha: chip Bluetooth WCN7850 trên RedMagic 9 Pro (NX769J)

Cập nhật: 2026-12-13. Mức chắc chắn được ghi rõ ở từng phần: **[đo]** là đã thấy trên máy,
**[ghi chú]** là lấy từ ghi chú của tác giả chưa kiểm lại, **[suy luận]** là suy luận chưa kiểm.

## 1. Phần cứng

- **[đo]** Chip: WCN7850 ("hamilton", HAMILTON_VER_2_0). Báo HCI 13.0 / LMP 13 (Bluetooth 5.4), manufacturer 29.
- **[đo]** HCI qua UART: `/dev/ttyHS0` (driver `msm_geni_serial`), điều khiển luồng phần cứng (RTS/CTS).
- **[đo]** Cấp nguồn qua `/dev/btpower` (driver `bt_power`).
- **[ghi chú]** Nguồn: 6 regulator RPMh; GPIO reset/enable/switch là 17/16/18.
- **[đo]** Wi-Fi dùng chung rail với chip BT; bật/tắt nguồn BT có thể làm Wi-Fi chớp.
- **[đo]** Kernel Android của máy: `CONFIG_BT_HCIUART_H4=y`, `CONFIG_BT_HCIVHCI` không bật (không có `/dev/vhci`).

## 2. Trình tự khởi tạo (từ `strace` của HAL, đã phát lại thành công)

| # | Việc | Chi tiết |
|---|------|----------|
| 1 | Cấp nguồn | `ioctl(/dev/btpower, 0xBFAD, 0)` rồi `(…, 1)`; lệnh arg 1 chạy khoảng 110 ms |
| 2 | Mở UART | `ttyHS0`, 115200 8N1, `CRTSCTS`; ioctl riêng của driver `0x54ED` arg `0x40` (chưa rõ nghĩa) |
| 3 | Đọc version ROM | `01 00 FC 01 19` → 18 byte; 4 byte cuối (little-endian) là chipset id `0x40170200`, đưa cho `btpower` qua ioctl `0xBFAE` |
| 4 | Đổi baud | hạ RTS, `01 48 FC 01 11`, chờ gửi xong, chuyển host sang 3,2 Mbaud (`BOTHER`), bật RTS; phản hồi đọc ở tốc độ mới |
| 5 | Nạp firmware | `hmtbtfw20.tlv` (274692 byte): 1131 gói `01 00 FC <len+2> 1E <len> <data>`, `len` = 243, gói cuối ngắn hơn; gửi liên tục, **một ack cuối** (khoảng 160 ms sau gói cuối) |
| 6 | Board ID | `01 00 FC 01 23` → `01 00 FC 00 23 02 00 00`; HAL thử `hmtnv20.b00` (không có) rồi dùng `hmtnv20.bin` |
| 7 | Nạp NVM | `hmtnv20.bin` (9352 byte): 39 gói cùng định dạng, **ack từng gói** |
| 8 | Chuỗi sau NVM | `01 00 FC 01 20` (đọc chuỗi build); `FC1D`; `FC09 02 00 0A`; `FC17 02 14 00`; `HCI Reset` |
| 9 | Kết thúc | `ioctl(/dev/btpower, 0xBFAD, 2)` (nghĩa chính xác chưa rõ) |

Chuỗi build firmware đọc được: `BTFW.HAMILTON.2.0.1-00257-PATCHZ-1.46586.4`.

## 3. Những điểm khác biệt đáng nhớ

- **Địa chỉ Bluetooth** không được gửi bằng lệnh `FC14`: HAL đọc `/mnt/vendor/persist/.bt_nv.bin`
  (`01 00 06` + 6 byte) và **vá vào ảnh NVM tại offset 92** (6 byte) trước khi nạp. Bản NVM gốc có giá trị
  khác 0 ở đó. **[đo]**
- **IBS** (ngủ nội bộ): `0xFD` wake-ind, `0xFC` wake-ack, `0xFE` sleep-ind. Phải trả lời `0xFC` khi chip
  gửi `0xFD`, và gửi `0xFD` rồi chờ `0xFC` trước khi truyền khi chip đã báo ngủ. **[đo]**
- Sau khi nạp xong, firmware phát các gói **ACL log debug** (handle `0x2edc`); nên bỏ trước khi đưa lên host. **[đo]**
- **BLE**: chip từ chối lệnh quét cũ (`0x200B`/`0x200C`, status `0x0C`); dùng lệnh mở rộng
  `0x2041`/`0x2042`, báo cáo ở `0x3E` subevent `0x0D`. **[đo]**
- `FC48` tham số `0x11` = 3,2 Mbaud theo bảng của driver `btqca` mainline; `strace` không in tốc độ,
  nhưng chạy thật ở 3,2 Mbaud được. **[đo]**

## 4. Gợi ý cho bản Linux (mainline)

- **[suy luận, theo hiểu biết của mình]** Driver `hci_qca`/`btqca` mainline đã hỗ trợ WCN7850 (từ khoảng
  Linux 6.7) và dùng đúng cặp file `qca/hmtbtfw20.tlv`, `qca/hmtnv20.bin` (hoặc hậu tố board id). Nên đối chiếu
  với source để chắc chắn.
- Khi đó phần cần làm ở device tree là: node UART (GENI) của chip, các regulator, và các GPIO điều khiển
  nguồn; kernel sẽ tự nạp firmware và xử lý IBS, thay vai trò của `btpower` và HAL.
- Địa chỉ BD vẫn cần được cấp từ ngoài (file `persist` ở Android; trên Linux phải đặt bằng cách khác).

## 5. Chưa rõ

- Ý nghĩa ioctl `0x54ED`, các lệnh `FC1D`, `FC09`, `FC17`, và ioctl `0xBFAD` với arg `2`.
- Danh sách chính xác regulator và GPIO (mục 1 là ghi chú, chưa đối chiếu với device tree gốc).
- Có cần bước nào khác để nối với các tính năng như LE Audio hay không.

## 6. Tái hiện

Xem [`../btfix/README.md`](../btfix/README.md). Cần máy đã root và Termux.
