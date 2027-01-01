#!/usr/bin/env bash
set -euo pipefail
umask 077
state="$RUNNER_TEMP/cube-pair"
stamp() { echo "CHECK $(date -u +%FT%TZ) $ROLE $*"; }

host() {
    mkdir -m 700 "$state"
    echo "STATE=$state" >> "$GITHUB_ENV"
    stamp "cpu=$(awk -F ': ' '/^model name/{print $2;exit}' /proc/cpuinfo) cores=$(nproc) kernel=$(uname -r)"
    stamp "mem_MiB=$(awk '/^MemTotal/{print int($2/1024)}' /proc/meminfo) root_free_MiB=$(df -BM --output=avail "$state" | tail -1 | tr -cd '0-9')"
    for d in /dev/kvm /dev/net/tun; do
        if [[ -c $d ]]; then stamp "$d present"; else stamp "$d missing"; fi
    done
    sudo timeout 100 apt-get -o Acquire::Retries=2 update -qq
    sudo timeout 150 apt-get -yq --no-install-recommends install age wireguard-tools qemu-system-x86 busybox-static cpio xfsprogs
}

filesystem() {
    mkdir "$state/xfs"
    truncate -s 512M "$state/disk"
    mkfs.xfs -q -m reflink=1 "$state/disk"
    sudo mount -o loop,prjquota "$state/disk" "$state/xfs"
    sudo xfs_quota -x -c 'state -p' "$state/xfs" | grep -Eq 'Enforcement:[[:space:]]+ON'
    sudo umount "$state/xfs"
    stamp 'XFS reflink and project quotas OK'
}

boot() {
    [[ -c /dev/kvm ]] || { stamp 'KVM device absent'; return 1; }
    kernel="/boot/vmlinuz-$(uname -r)"
    if ! sudo test -f "$kernel"; then
        sudo timeout 160 apt-get -yq --no-install-recommends install linux-image-virtual
        kernel=$(find /boot -name 'vmlinuz-*-generic' -print | sort -V | tail -1)
    fi
    sudo test -f "$kernel"
    stamp "kernel_image=$(basename "$kernel")"
    mkdir -p "$state/initrd"/{bin,dev,proc,sys}
    cp -L /bin/busybox "$state/initrd/bin/busybox"
    echo "cube-pair-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-$ROLE-$(cat /proc/sys/kernel/random/uuid)" > "$state/initrd/marker"
    cat > "$state/initrd/init" <<'GUEST'
#!/bin/busybox sh
/bin/busybox mount -t devtmpfs devtmpfs /dev
/bin/busybox mount -t proc proc /proc
/bin/busybox cat /marker >/dev/ttyS0
exec /bin/busybox sleep 720
GUEST
    chmod 755 "$state/initrd/init"
    (cd "$state/initrd" && find . -print0 | cpio --null -o -H newc 2>/dev/null) > "$state/initrd.cpio"
    sudo qemu-system-x86_64 -accel kvm -cpu host -smp 1 -m 512 -nodefaults -no-reboot \
        -display none -nic none -monitor none -serial "file:$state/serial" -daemonize \
        -pidfile "$state/vm.pid" -kernel "$kernel" -initrd "$state/initrd.cpio" \
        -append 'console=ttyS0 rdinit=/init panic=-1 loglevel=3'
    for _ in {1..40}; do
        if sudo grep -Fqf "$state/initrd/marker" "$state/serial"; then
            stamp 'Linux initramfs returned unique serial marker'
            check
            return
        fi
        sleep 1
    done
    stamp 'guest serial marker missing'
    return 1
}

vm_pid() {
    local pid
    pid=$(sudo cat "$state/vm.pid")
    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    sudo grep -Fq "$state/initrd.cpio" "/proc/$pid/cmdline" || return 1
    echo "$pid"
}

check() {
    local pid fds
    pid=$(vm_pid)
    fds=$(sudo find "/proc/$pid/fd" -maxdepth 1 -type l -printf '%l\n')
    grep -Fq 'kvm-vm' <<<"$fds"
    grep -Fq 'kvm-vcpu' <<<"$fds"
    stamp "live QEMU pid=$pid KVM VM and vCPU descriptors verified"
}

identity() {
    age-keygen -o "$state/identity" 2>/dev/null
    age-keygen -y "$state/identity" > "$state/recipient"
    wg genkey > "$state/private"
    wg pubkey < "$state/private" > "$state/public"
    sudo ip link add cube2655 type wireguard
    stamp 'ephemeral WireGuard interface created'
}

cleanup() {
    if [[ -f "$state/vm.pid" ]] && pid=$(vm_pid); then
        sudo kill -TERM "$pid"
        for _ in {1..10}; do
            [[ -e /proc/$pid ]] || break
            sleep 1
        done
        [[ ! -e /proc/$pid ]] || { stamp 'VM teardown failed'; return 1; }
        stamp 'QEMU stopped'
    fi
    if ip link show cube2655 &>/dev/null; then sudo ip link delete cube2655; fi
    if mountpoint -q "$state/xfs"; then sudo umount "$state/xfs"; fi
    rm -f "$state"/{private,identity,endpoint.age,port}
    stamp 'test interface, private keys and XFS mount cleared'
}

case "$1" in
    init) host ;;
    storage) filesystem; [[ -c /dev/net/tun ]]; [[ $(df -B1 --output=avail "$state" | tail -1) -ge 50000000000 ]] ;;
    boot) boot ;;
    check) check ;;
    identity) identity ;;
    cleanup) cleanup ;;
    *) exit 2 ;;
esac
