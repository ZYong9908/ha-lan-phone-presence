#!/usr/bin/env bash
# Use two new network namespaces and a temporary HA config directory.
set -eu
cd "$(dirname "$0")/.."
python="$(realpath -s "$1")"
exec unshare --net -- bash -eu -s -- "$python" <<'ISOLATED'
python="$1"
config="$(mktemp -d -t lan-phone-presence.XXXXXXXX)"
peer=""
cleanup() {
    if [[ -n "$peer" ]]; then
        kill "$peer" 2>/dev/null || true
        wait "$peer" 2>/dev/null || true
    fi
    rm -rf -- "$config"
}
trap cleanup EXIT

unshare --net -- sleep 180 &
peer=$!
local_ns="$(readlink /proc/self/ns/net)"
for (( attempt=0; attempt<40; attempt++ )); do
    if [[ "$(readlink "/proc/$peer/ns/net")" != "$local_ns" ]]; then
        break
    fi
    sleep 0.1
done
[[ "$(readlink "/proc/$peer/ns/net")" != "$local_ns" ]]

ip link set lo up
ip link add ha-test0 address 02:00:00:00:00:02 type veth peer name phone-test0
ip link set phone-test0 netns "$peer"
ip -4 addr add 192.0.2.2/24 dev ha-test0
ip link set ha-test0 up
nsenter -t "$peer" -n ip link set phone-test0 address 02:00:00:00:00:10 up
nsenter -t "$peer" -n ip -4 addr add 192.0.2.10/24 dev phone-test0
nsenter -t "$peer" -n ip -4 addr add 192.0.2.20/24 dev phone-test0

mkdir "$config/custom_components"
ln -s "$PWD/custom_components/lan_phone_presence" "$config/custom_components/lan_phone_presence"
export PYTHONDONTWRITEBYTECODE=1
"$python" tests/smoke_linux.py "$config" setup "$peer"
nsenter -t "$peer" -n ip -4 addr del 192.0.2.20/24 dev phone-test0
"$python" tests/smoke_linux.py "$config" restore "$peer"
ISOLATED
