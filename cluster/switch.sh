#!/usr/bin/env bash
# Called on the disposable control host only.
set -euo pipefail
umask 077
cd "$RUNNER_TEMP/cube-pair"
root="$GITHUB_WORKSPACE/bin"
base=/usr/local/services/cubetoolbox/CubeMaster/conf.yaml
rev=$1
n=$2
case "$rev" in
    base|upstream) suffix="-$rev" ;;
    pr) suffix='' ;;
    stop) suffix='' ;;
    *) exit 2 ;;
esac
[[ $n == 1 || $n == 2 ]]
for unit in cube2655-api cube-sandbox-cubemaster c4api c4master1 c4master0; do
    if systemctl is-active -q "$unit"; then
        sudo systemctl stop "$unit"
    fi
done
if [[ $rev == stop ]]; then
    sudo systemctl start cube-sandbox-cubemaster
    exit 0
fi

check() {
    local unit="$1" exe="$2" port="$3" pid
    for j in {1..35}; do
        if curl -s --max-time 2 "http://127.0.0.1:$port/" -o /dev/null; then
            pid=$(systemctl show "$unit" -p MainPID --value)
            sudo cmp -s "/proc/$pid/exe" "$exe"
            echo "CHECK active=$unit version=$rev pid=$pid sha256=$(sha256sum "$exe" | cut -d' ' -f1)"
            return 0
        fi
        if ! systemctl is-active -q "$unit"; then
            echo "ERROR failed service $unit"
            sudo journalctl -u "$unit" --no-pager -n 60 > "$unit.failure"
            sudo python3 "$GITHUB_WORKSPACE/cluster/diagnose.py" "$unit.failure"
            return 1
        fi
        sleep 1
    done
    return 1
}
mkdir -p api
for ((i=0;i<1;i++));do
    port=$((8089+i*10000))
    mkdir -p "logs$i"
    sudo sed -E "s@^([[:space:]]*http_port:).*@\\1 $port@;s@/data/log/CubeMaster@$PWD/logs$i@g;s@^([[:space:]]+max_open_conns:).*@\\1 $((20/n))@;s@^([[:space:]]+max_idle_conns:).*@\\1 $((4/n))@" "$base" >"conf$i.yaml"
    grep -qE "^ +http_port: $port$" "conf$i.yaml"
    grep -qE "^ +max_open_conns: $((20/n))$" "conf$i.yaml"
    grep -qE "^ +max_idle_conns: $((4/n))$" "conf$i.yaml"
    sudo systemd-run --quiet --collect --unit="c4master$i" --working-directory="$PWD" \
        --setenv=GOMAXPROCS=2 --setenv=CUBE_MASTER_CONFIG_PATH="$PWD/conf$i.yaml" \
        --setenv=CUBEMASTER_ROOTFS_ARTIFACT_STORE_DIR=/data/CubeMaster/storage \
        --setenv=CUBE_TEMPLATE_CENTER_ADDR=http://127.0.0.1:8090 "$root/cubemaster$suffix"
    check "c4master$i" "$root/cubemaster$suffix" "$port"
done
sudo systemd-run --quiet --collect --unit=c4api --working-directory="$PWD" \
    "$root/cube-api$suffix" --cubemaster-url http://127.0.0.1:18088 --bind 127.0.0.1:3100 \
    --log-dir "$PWD/api" --worker-threads 2 --rate-limit-per-sec 10000 --log-level error
check c4api "$root/cube-api$suffix" 3100
sleep 2
