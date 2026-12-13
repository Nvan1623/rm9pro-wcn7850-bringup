#!/system/bin/sh
# btfix.sh - RedMagic 9 Pro: bring the WCN7850 up as hci0 without the Qualcomm HAL.
#
#   btfix.sh start [--log]   stop the HAL, power the chip, load firmware, create hci0
#   btfix.sh stop            remove hci0, power the chip off, restore the HAL and settings
#   btfix.sh status          what is running right now
#   btfix.sh scan            run hci_scan.py (classic + LE scan through hci0)
#   btfix.sh log             last lines of the bridge log
#   btfix.sh                 (no argument) interactive menu
#
# Keep bt_stage2.py, bt_stage3.py and hci_scan.py in the same folder as this script.
# While hci0 is up the system Bluetooth (headphones, etc.) is NOT available.

HAL=vendor.bluetooth-1-1-qti
PY=/data/data/com.termux/files/usr/bin/python3
ST=/data/local/tmp/btfix

SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
DIR="$(dirname "$SELF")"
LOG="$DIR/btfix.log"

if [ "$(id -u)" != "0" ]; then
    exec su -c "sh '$SELF' $*"
fi

hal_state() { getprop init.svc.$HAL; }

alive() {
    [ -f "$ST/pid" ] && kill -0 "$(cat "$ST/pid")" 2>/dev/null
}

restore_settings() {
    if [ -f "$ST/ble_scan" ]; then
        v="$(cat "$ST/ble_scan")"
        case "$v" in
            0|1) settings put global ble_scan_always_enabled "$v" ;;
            *)   settings delete global ble_scan_always_enabled >/dev/null 2>&1 ;;
        esac
    fi
    if [ -f "$ST/bt_on" ] && [ "$(cat "$ST/bt_on")" = "1" ]; then
        svc bluetooth enable
    fi
    rm -f "$ST/ble_scan" "$ST/bt_on"
}

restore_hal() {
    start $HAL
    i=0
    while [ $i -lt 10 ]; do
        [ "$(hal_state)" = "running" ] && break
        sleep 1
        i=$((i + 1))
    done
    echo "HAL: $(hal_state)"
}

do_status() {
    echo "HAL service : $(hal_state)"
    if alive; then
        echo "bridge      : running (PID $(cat "$ST/pid"))"
    else
        echo "bridge      : not running"
    fi
    echo "hci devices : $(ls /sys/class/bluetooth 2>/dev/null | tr '\n' ' ')"
    [ -f "$LOG" ] && { echo "--- last log lines ---"; tail -n 5 "$LOG"; }
}

do_start() {
    if alive; then
        echo "Already running."
        do_status
        return 0
    fi
    for f in bt_stage2.py bt_stage3.py; do
        [ -f "$DIR/$f" ] || { echo "Missing $DIR/$f"; return 1; }
    done
    [ -x "$PY" ] || { echo "Python not found at $PY (pkg install python)"; return 1; }

    mkdir -p "$ST"
    settings get global bluetooth_on > "$ST/bt_on"
    settings get global ble_scan_always_enabled > "$ST/ble_scan"

    echo "Turning system Bluetooth off..."
    svc bluetooth disable
    settings put global ble_scan_always_enabled 0
    sleep 2

    echo "Stopping $HAL..."
    stop $HAL
    i=0
    while [ $i -lt 10 ]; do
        [ "$(hal_state)" = "stopped" ] && break
        sleep 1
        i=$((i + 1))
    done
    if [ "$(hal_state)" != "stopped" ]; then
        echo "HAL did not stop ($(hal_state)). Restoring."
        restore_hal
        restore_settings
        return 1
    fi

    : > "$LOG"
    echo "Starting the bridge (firmware download, about 10 s)..."
    nohup "$PY" -u "$DIR/bt_stage3.py" "$@" > "$LOG" 2>&1 &
    echo $! > "$ST/pid"

    i=0
    while [ $i -lt 120 ]; do
        if grep -q "^Running\." "$LOG" 2>/dev/null; then
            echo "OK."
            grep -E "hci[0-9]+ (registered|is UP)|firmware build|HCI Reset" "$LOG"
            echo "hci devices: $(ls /sys/class/bluetooth 2>/dev/null | tr '\n' ' ')"
            echo "Use:  btfix.sh scan   |   btfix.sh stop   (system Bluetooth is off until then)"
            return 0
        fi
        if ! alive; then
            break
        fi
        sleep 1
        i=$((i + 1))
    done

    echo "Bridge failed to come up. Last log lines:"
    tail -n 15 "$LOG"
    do_stop
    return 1
}

do_stop() {
    if alive; then
        pid="$(cat "$ST/pid")"
        echo "Stopping the bridge (PID $pid)..."
        kill -TERM "$pid"
        i=0
        while [ $i -lt 15 ] && kill -0 "$pid" 2>/dev/null; do
            sleep 1
            i=$((i + 1))
        done
        if kill -0 "$pid" 2>/dev/null; then
            echo "Still alive, killing."
            kill -9 "$pid"
            sleep 1
        fi
    else
        echo "Bridge was not running."
    fi
    rm -f "$ST/pid"
    echo "Restoring the HAL..."
    restore_hal
    restore_settings
    echo "Done."
}

menu() {
    while true; do
        if alive; then
            echo ""
            echo "Trạng thái: hci0 ĐANG CHẠY (Bluetooth hệ thống đang tắt)"
        else
            echo ""
            echo "Trạng thái: hci0 chưa chạy (HAL: $(hal_state))"
        fi
        echo "=== BTFix: WCN7850 -> hci0 ==="
        echo " 1) start   - bật hci0 (tắt Bluetooth hệ thống + HAL)"
        echo " 2) scan    - quét Bluetooth Classic + BLE"
        echo " 3) stop    - tắt hci0, khôi phục HAL"
        echo " 4) status  - xem chi tiết"
        echo " 5) log     - xem log"
        echo " 6) start --log  - bật hci0 và ghi log byte của cầu nối"
        echo " 0) thoát"
        printf "Chọn: "
        read c || break
        case "$c" in
            1|start)  do_start ;;
            2|scan)
                if alive; then "$PY" "$DIR/hci_scan.py"; else echo "Chưa start."; fi ;;
            3|stop)   do_stop ;;
            4|status) do_status ;;
            5|log)    tail -n 40 "$LOG" ;;
            6)        do_start --log ;;
            0|q|quit|exit) break ;;
            "")       ;;
            *)        echo "Lựa chọn không hợp lệ." ;;
        esac
    done
    if alive; then
        echo "Lưu ý: hci0 vẫn đang chạy. Chọn 'stop' khi xong để trả Bluetooth hệ thống."
    fi
}

case "$1" in
    "")     menu ;;
    start)  shift; do_start "$@" ;;
    stop)   do_stop ;;
    status) do_status ;;
    scan)
        alive || { echo "Bridge is not running. Run: btfix.sh start"; exit 1; }
        "$PY" "$DIR/hci_scan.py" ;;
    log)    tail -n 40 "$LOG" ;;
    *)
        echo "Usage: btfix.sh {start [--log]|stop|status|scan|log}"
        exit 1 ;;
esac
