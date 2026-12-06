#!/system/bin/sh
# Disabled-by-default, init-owned USB test watchdog. All state stays in /tmp.
# request contains NONCE TIMEOUT_SECONDS; disarm contains the same nonce.
BASE=/tmp/e3_usb_watchdog
[ -d "$BASE" ] || exit 1
read NONCE TIMEOUT_SECS < "$BASE/request" || exit 2
case "$NONCE" in ''|*[!a-zA-Z0-9_-]*) exit 3 ;; esac
case "$TIMEOUT_SECS" in ''|*[!0-9]*) exit 4 ;; esac
[ "$TIMEOUT_SECS" -ge 5 ] && [ "$TIMEOUT_SECS" -le 180 ] || exit 5
[ "$(getprop sys.usb.e3.lifecycle)" = 1 ] || exit 6
LOG=$BASE/$NONCE.log
exec >> "$LOG" 2>&1
now() { read UP REST < /proc/uptime; echo "${UP%%.*}"; }
START=$(now)
DEADLINE=$((START + TIMEOUT_SECS))
echo "armed nonce=$NONCE pid=$$ start=$START deadline=$DEADLINE"
snapshot() {
    echo "snapshot label=$1 monotonic=$(now)"
    for PROP in sys.usb.config sys.usb.state sys.usb.ffs.ready sys.usb.ffs.mtp.ready sys.usb.e3.teardown_gen sys.usb.e3.teardown_ack sys.usb.e3.teardown_req sys.usb.e3.mtp_start_status sys.usb.e3.rescue sys.usb.e3.transition init.svc.adbd; do
        echo "$PROP=$(getprop "$PROP")"
    done
    cat /config/usb_gadget/g1/UDC
    ls -l /config/usb_gadget/g1/configs/b.1
    ps -A
    cat /proc/mounts
}
while [ "$(now)" -lt "$DEADLINE" ]; do
    read CURRENT_NONCE CURRENT_TIMEOUT < "$BASE/request" || exit 7
    [ "$CURRENT_NONCE" = "$NONCE" ] || { echo "superseded nonce=$NONCE"; exit 0; }
    if [ -f "$BASE/disarm" ]; then
        read DISARM_NONCE < "$BASE/disarm"
        if [ "$DISARM_NONCE" = "$NONCE" ]; then
            echo "disarmed nonce=$NONCE monotonic=$(now)"
            exit 0
        fi
    fi
    sleep 1
done
read CURRENT_NONCE CURRENT_TIMEOUT < "$BASE/request" || exit 7
[ "$CURRENT_NONCE" = "$NONCE" ] || { echo "superseded nonce=$NONCE"; exit 0; }
if [ -f "$BASE/disarm" ]; then
    read DISARM_NONCE < "$BASE/disarm"
    [ "$DISARM_NONCE" = "$NONCE" ] && { echo "disarmed nonce=$NONCE monotonic=$(now)"; exit 0; }
fi
snapshot before_rescue
cp /tmp/recovery.log "$BASE/$NONCE.before_recovery.log"
dmesg > "$BASE/$NONCE.before_dmesg.log"
echo "take_rescue_ownership monotonic=$(now)"
# Stop future GUI transitions and let the current bounded transition unwind.
# Recovery owns its child PID; this service never kills recovery or MTP.
setprop sys.usb.e3.rescue 1 || exit 10
LIMIT=$(($(now) + 25))
while [ "$(getprop sys.usb.e3.transition)" = busy ] && [ "$(now)" -lt "$LIMIT" ]; do
    sleep 1
done
if [ "$(getprop sys.usb.e3.transition)" = busy ]; then
    snapshot failed_transition_still_busy
    exit 11
fi
# An old request owns its generation until init acknowledges and consumes it.
LIMIT=$(($(now) + 10))
while [ "$(getprop sys.usb.e3.teardown_req)" = 1 ] && [ "$(now)" -lt "$LIMIT" ]; do
    sleep 1
done
if [ "$(getprop sys.usb.e3.teardown_req)" = 1 ]; then
    snapshot failed_previous_request_pending
    exit 12
fi
GEN="watchdog-$NONCE-$$-$(now)"
setprop sys.usb.e3.teardown_gen "$GEN" || exit 13
setprop sys.usb.config none || exit 14
setprop sys.usb.e3.teardown_req 1 || exit 15
none_complete() {
    [ "$(getprop sys.usb.e3.teardown_ack)" = "$GEN" ] || return 1
    [ "$(getprop sys.usb.e3.teardown_req)" = 0 ] || return 1
    [ "$(getprop sys.usb.config)" = none ] || return 1
    [ "$(getprop sys.usb.state)" = none ] || return 1
    [ "$(getprop sys.usb.ffs.ready)" = 0 ] || return 1
    [ "$(getprop init.svc.adbd)" = stopped ] || return 1
    FASTBOOT_STATE=$(getprop init.svc.fastbootd)
    [ -z "$FASTBOOT_STATE" ] || [ "$FASTBOOT_STATE" = stopped ] || return 1
    read BOUND < /config/usb_gadget/g1/UDC
    [ -z "$BOUND" ] || [ "$BOUND" = none ] || return 1
    [ ! -e /config/usb_gadget/g1/configs/b.1/f1 ] && [ ! -L /config/usb_gadget/g1/configs/b.1/f1 ] || return 1
    [ ! -e /config/usb_gadget/g1/configs/b.1/f2 ] && [ ! -L /config/usb_gadget/g1/configs/b.1/f2 ] || return 1
    return 0
}
LIMIT=$(($(now) + 10))
while ! none_complete && [ "$(now)" -lt "$LIMIT" ]; do
    sleep 1
done
if ! none_complete; then
    snapshot failed_own_teardown_barrier
    exit 16
fi
# The init queue has consumed teardown; no old GUI transition can rebind it.
setprop sys.usb.ffs.mtp.ready 0 || exit 17
setprop sys.usb.config adb || exit 18
LIMIT=$(($(now) + 15))
while [ "$(now)" -lt "$LIMIT" ]; do
    read BOUND < /config/usb_gadget/g1/UDC
    if [ "$(getprop sys.usb.config)" = adb ] && [ "$(getprop sys.usb.state)" = adb ] && [ "$(getprop sys.usb.ffs.ready)" = 1 ] && [ "$BOUND" = "$(getprop sys.usb.controller)" ] && [ ! -L /config/usb_gadget/g1/configs/b.1/f2 ]; then
        snapshot recovered_adb_only
        echo "recovered_adb_only nonce=$NONCE monotonic=$(now)"
        # Keep ownership until the host takes evidence and explicitly releases.
        exit 0
    fi
    sleep 1
done
snapshot failed_adb_bind
exit 19
