#!/usr/bin/env bash
set -euo pipefail
test "$ROLE" = replica
cd "$RUNNER_TEMP/cube-pair"
if systemctl is-active -q bench-replica; then sudo systemctl stop bench-replica; fi
case "$1" in
  stop) exit 0 ;;
  base) suffix=-base ;;
  pr) suffix='' ;;
  *) exit 2 ;;
esac
leader=$(python3 -c 'import json; print(json.load(open("peers"))["control"])')
exe="$GITHUB_WORKSPACE/bin/cubemaster$suffix"
grep -qE "^ +max_open_conns: 10$" replica.yaml
sudo mkdir -p /data/CubeMaster/storage /data/log/CubeMaster
sudo systemd-run --quiet --collect --unit=bench-replica --working-directory="$PWD" \
  --setenv=GOMAXPROCS=2 --setenv=CUBE_MASTER_CONFIG_PATH="$PWD/replica.yaml" \
  --setenv=CUBEMASTER_ROOTFS_ARTIFACT_STORE_DIR=/data/CubeMaster/storage \
  --setenv=CUBE_TEMPLATE_CENTER_ADDR="http://$leader:8090" "$exe"
for ((i=0;i<75;i++)); do
    if curl -s --max-time 1 http://127.0.0.1:8089/ -o /dev/null; then
        pid=$(systemctl show bench-replica -p MainPID --value)
        sudo cmp -s "/proc/$pid/exe" "$exe"
        echo "CHECK replica active revision=$1 pid=$pid sha256=$(sha256sum "$exe"|cut -d' ' -f1)"
        exit 0
    fi
    if ! systemctl is-active -q bench-replica; then
        sudo journalctl -u bench-replica -n 80 > replica.failure
        python3 "$GITHUB_WORKSPACE/cluster/diagnose.py" replica.failure
        exit 1
    fi
    sleep 1
done
exit 1
