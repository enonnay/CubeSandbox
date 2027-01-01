#!/usr/bin/env bash
# Run exclusively on fresh Actions hosts. No existing installation may be present.
set -euo pipefail
umask 077
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_REPOSITORY" = enonnay/CubeSandbox
test "$GITHUB_REF" = refs/heads/validation/cube2655-guest-pair
test "$GITHUB_ACTOR" = enonnay
[[ $ROLE =~ ^(control|b|c|d|replica)$ ]]
state="$RUNNER_TEMP/cube-pair"
prefix=/usr/local/services/cubetoolbox
tools="$GITHUB_WORKSPACE/cluster"
release=v0.9.1
log() { echo "CHECK $(date -u +%FT%TZ) $ROLE $*"; }

prepare() {
    test ! -e "$prefix"
    if [[ $ROLE == replica ]]; then
        cd "$GITHUB_WORKSPACE/bin"
        sha256sum -c "$tools/pr.sha256"
        sha256sum -c "$tools/controls.sha256"
        chmod 755 cubemaster cubemaster-base
        exit 0
    fi
    test ! -e /data/cubelet
    test -c /dev/kvm && test -c /dev/net/tun
    test "$(awk '/MemAvailable:/{print $2}' /proc/meminfo)" -gt 8000000
    test "$(df -BM --output=avail "$state" | tail -1 | tr -cd '0-9')" -ge 52000
    sudo timeout 90 apt-get -yq --no-install-recommends install btrfs-progs qemu-utils iproute2 iptables libvirt-clients mkcert jq dnsutils
    sudo mkdir -p /data/cubelet
    truncate -s 64G "$state/vol"
    mkfs.xfs -q -m reflink=1 "$state/vol"
    sudo mount -o loop,prjquota "$state/vol" /data/cubelet
    mountpoint -q /sys/fs/bpf || sudo mount -t bpf bpf /sys/fs/bpf
    cd "$state"
    curl --retry 2 --max-time 120 -fsSL -o kit.tgz "https://github.com/TencentCloud/CubeSandbox/releases/download/$release/cube-sandbox-one-click-$release-amd64.tar.gz"
    echo '930c24977cd4e14b18a194b81386dc4b8cb606c3546bad41132201d77733a05a  kit.tgz' | sha256sum -c -
    mkdir kit
    tar -xzf kit.tgz --strip-components=1 -C kit
    log "release=$release verified"
    if [[ $ROLE == control ]]; then
        cd "$GITHUB_WORKSPACE/bin"
        sha256sum -c master.sha256 api.sha256
        sha256sum -c "$tools/pr.sha256"
        sha256sum -c "$tools/controls.sha256"
        chmod 755 cube-envd cube-bench cubemaster cube-api cube-api-* cubemaster-*
        go build -trimpath -o route "$tools/route.go"
        for reg in ghcr.io/tencentcloud cube-sandbox-int.tencentcloudcr.com/cube-sandbox; do
            if timeout 75 docker pull -q "$reg/cube-proxy:$release" > /dev/null 2>&1; then
                echo "$reg/cube-proxy:$release" > "$state/proxy"
                break
            fi
        done
        test -s "$state/proxy"
    fi
}

install_node() {
    local local_addr remote_addr script
    read -r local_addr remote_addr < "$state/addresses"
    cd "$state/kit"
    cat > .env <<ENV
CUBE_SANDBOX_NODE_IP=$local_addr
ONE_CLICK_ASSUME_YES=1
ONE_CLICK_ENABLE_OBSERVABILITY=0
ONE_CLICK_ENABLE_CUBESTOR=0
ONE_CLICK_ENABLE_JFS=0
WEB_UI_ENABLE=0
CUBE_PVM_ENABLE=0
CUBE_SANDBOX_MINIO_ENABLED=0
CUBE_ARTIFACT_STORE_BACKEND=fs
CUBE_OPS_STORE_BACKEND=fs
CUBE_MASTER_ARTIFACT_DIRECT_DOWNLOAD_DISABLED=true
ENV
    if [[ $ROLE != control ]]; then
        script=install-compute.sh
        printf 'ONE_CLICK_DEPLOY_ROLE=compute\nONE_CLICK_CONTROL_PLANE_IP=%s\n' "$remote_addr" >>.env
    else
        script=install.sh
        cat >>.env <<ENV
CUBE_SANDBOX_MYSQL_PASSWORD=$(openssl rand -hex 20)
CUBE_SANDBOX_REDIS_PASSWORD=$(openssl rand -hex 20)
CUBE_SANDBOX_MYSQL_IMAGE=mysql:8.0
CUBE_SANDBOX_REDIS_IMAGE=redis:7-alpine
CUBE_SANDBOX_CUBE_PROXY_IMAGE=$(cat "$state/proxy")
CUBE_PROXY_COREDNS_IMAGE=coredns/coredns:1.14.2
CUBE_PROXY_HTTPS_PORT=18443
ENV
        sudo python3 - <<'PY'
import pathlib, os, secrets
os.umask(0o077)
p = pathlib.Path('/etc/cubesandbox/lifecycle')
p.mkdir(parents=True, exist_ok=True)
line = 'CUBE_PROXY_ADMIN_TOKEN=' + secrets.token_hex(32) + '\n'
(p/'cubemaster.env').write_text(line)
(p/'cube-proxy.env').write_text(line+'CUBE_IDLE_MASTER_ADDR=127.0.0.1:8089\n')
PY
    fi
    log "installing isolated node"
    if ! sudo timeout 305 bash "$script" >"$state/install.log" 2>&1; then
        sudo python3 "$tools/diagnose.py" "$state/install.log"
        return 1
    fi
    systemctl is-active --quiet cube-sandbox-cubelet
    if [[ $ROLE == control ]]; then
        cd "$GITHUB_WORKSPACE/bin"
        sudo systemctl stop cube-sandbox-cube-api cube-sandbox-cubemaster
        sudo install -m755 cubemaster "$prefix/CubeMaster/bin/cubemaster"
        sudo systemctl start cube-sandbox-cubemaster
        sudo systemd-run --quiet --unit=cube2655-api --working-directory="$state" "$PWD/cube-api" \
            --cubemaster-url http://127.0.0.1:8089 --bind 127.0.0.1:3100 --log-dir "$state/api" --worker-threads 2 --log-level error
        curl -fs --retry 12 --retry-connrefused --retry-delay 1 http://127.0.0.1:3100/health >/dev/null
        for item in cube2655-api:cube-api cube-sandbox-cubemaster:cubemaster; do
            pid=$(systemctl show "${item%:*}" -p MainPID --value)
            sudo cmp -s "/proc/$pid/exe" "${item#*:}"
            log "PR ${item#*:} active sha256=$(sha256sum "${item#*:}" | cut -d' ' -f1)"
        done
    fi
    log 'installation and service checks passed'
    sudo systemd-run --quiet --unit=cube2655-witness --working-directory="$state" /usr/bin/python3 "$tools/witness.py"
}

cleanup() {
    if [[ $ROLE == replica ]]; then
        sudo systemctl stop bench-replica >/dev/null 2>&1 || true
        log 'replica stopped'
        return
    fi
    if systemctl is-active --quiet cube2655-witness; then
        sudo systemctl stop cube2655-witness
    fi
    if [[ -s $state/evidence.json ]]; then
        mkdir -p "$state/public"
        sudo cat "$state/evidence.json" > "$state/public/witness-$ROLE.json"
        echo "CHECK $ROLE $(jq -c '{max_live_kvm,min_free_mib,final_live_kvm,final_cubelet_rows,vmm_count:(.vmm|length),boot_count:(.boot|length)}' "$state/public/witness-$ROLE.json")"
    fi
    if [[ -e $prefix/.one-click.env ]]; then
        sudo systemctl stop c4api c4master0 c4master1 >/dev/null 2>&1 || true
        sudo timeout 55 systemctl stop cube2655-api.service cube-sandbox-control.target cube-sandbox-compute.target >/dev/null 2>&1 || true
    fi
    if mountpoint -q /data/cubelet; then
        sudo umount /data/cubelet || log 'XFS still busy; pending hosted runner disposal'
    fi
    log 'disposable host cleanup finished'
}

case "$1" in
  prepare) prepare ;;
  install) install_node ;;
  cleanup) cleanup ;;
  *) exit 2 ;;
esac
