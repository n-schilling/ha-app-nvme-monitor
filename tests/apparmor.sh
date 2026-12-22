#!/bin/bash
# Runs the image under the app's AppArmor profile, started through its real
# init (s6-overlay), and checks what the profile has to allow:
# - the monitor and the web page run under the profile in enforce mode, the
#   page as user nvmeweb without capabilities, the monitor as root
# - the monitor reads a drive and sends the Drive problem sensor to a real
#   MQTT broker; the page answers Home Assistant's ingress proxy
# - the first start with an empty /data creates the page's folder and saves
#   the history
# - a regular stop says offline
# - at the next start with the same /data the page's user sets a damaged
#   history aside and saves a new one, also over files that belong to root
# - the kernel logs no denial for the profile
# Then two copies of the profile, each without one rule the app needs, are
# loaded under their own names: reading /usr/local/lib (the page and the
# shared MQTT library), and writing to /data (the first start). Started with
# an empty /data, the page must not answer under either, and the kernel must
# log the denial, so the checks above would catch a missing rule.
#
# Stand-ins: the Supervisor's API (tests/fake_supervisor.py: the MQTT service
# and the options), the drive (tests/stubs/nvme with the fixtures, an empty
# file as /dev/nvme0, a made-up sysfs), all at paths the profile allows
# anyway. Not checked: the real SMART log through the NVMe admin interface
# with SYS_ADMIN, which needs a real drive (the runner's drives are not
# touched).
#
# Needs a kernel with AppArmor and sudo for apparmor_parser and dmesg. With
# --no-apparmor (Docker Desktop has no AppArmor) everything but the profile
# is checked.
# Usage: tests/apparmor.sh <image> <broker image> [--no-apparmor]
set -euo pipefail
image=$1
broker_image=$2
apparmor=true
[[ "${3:-}" == --no-apparmor ]] && apparmor=false
here=$(cd "$(dirname "$0")" && pwd)
profile_file="${here}/../nvme_monitor/apparmor.txt"
work=$(mktemp -d)
net=nvme-aa-$$
readonly APP_IP=172.30.32.10 APP2_IP=172.30.32.11 INGRESS_IP=172.30.32.2 SHARE=/usr/local/share/nvme-test
containers=()
failed=0

cleanup() {
    for c in ${containers[@]+"${containers[@]}"}; do
        docker rm -f "${c}" > /dev/null 2>&1 || true
        docker volume rm "${c}" > /dev/null 2>&1 || true
    done
    docker network rm "${net}" > /dev/null 2>&1 || true
    if ${apparmor}; then
        for f in "${work}"/negative_*.txt; do
            sudo apparmor_parser -R "${f}" > /dev/null 2>&1 || true
        done
    fi
    rm -rf "${work}"
}
trap cleanup EXIT

ok() { echo "ok    $*"; }
fail() { echo "FAIL  $*"; failed=1; }
kernel_lines() { sudo dmesg | wc -l; }
# Denials of profile $1 in the kernel log after line $2
denials() { sudo dmesg | tail -n "+$(($2 + 1))" | grep 'apparmor="DENIED"' | grep -F "profile=\"$1\"" || true; }

# The drive: the stub nvme answers from the fixtures; sysfs names the drive
mkdir -p "${work}/sysfs/nvme0"
printf 'Patriot M.2 P300 256GB\n' > "${work}/sysfs/nvme0/model"
printf 'H240220a\n' > "${work}/sysfs/nvme0/firmware_rev"
: > "${work}/nvme0"
echo '{"interval": 30, "discovery_prefix": "homeassistant", "log_level": "info"}' > "${work}/options.json"

# The Supervisor's ingress proxy has a fixed address: a network around it
# Fixed addresses in 172.30.32.0/24, the others from the upper half. Another
# app's test on the same Docker may hold the subnet for a while: wait for it
for _ in $(seq 1 60); do
    docker network create --subnet 172.30.32.0/23 --ip-range 172.30.33.0/24 "${net}" > /dev/null 2>&1 && break
    sleep 2
done
docker network inspect "${net}" > /dev/null 2>&1 || { echo 'FAIL  the network for the ingress address'; exit 1; }
containers+=("${net}-broker" "${net}-supervisor")
docker run -d --name "${net}-broker" --network "${net}" --network-alias broker \
    -v "${here}/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro" "${broker_image}" > /dev/null
docker run -d --name "${net}-supervisor" --network "${net}" --network-alias supervisor \
    -v "${work}/options.json:/options.json:ro" -v "${here}/fake_supervisor.py:/fake_supervisor.py:ro" \
    --entrypoint python3 "${image}" /fake_supervisor.py /options.json broker > /dev/null

# start_app <name> <address> [<profile>]: the image with its own init, as the
# Supervisor starts it: a new container each time, /data stays (volume <name>)
start_app() {
    local -a security=()
    [[ -n "${3:-}" ]] && security=(--security-opt "apparmor=$3")
    containers+=("$1")
    docker run -d --name "$1" --network "${net}" --ip "$2" --hostname a0d7b954-nvme-monitor \
        --cap-add SYS_ADMIN ${security[@]+"${security[@]}"} -v "$1:/data" \
        -e SUPERVISOR_TOKEN=test -e NVME_SYSFS="${SHARE}/sysfs" -e FIXTURES="${SHARE}/fixtures" \
        -e SMART_LOG="${SHARE}/fixtures/smart-log.json" \
        -v "${here}/stubs/nvme:/usr/local/bin/nvme:ro" -v "${here}/fixtures:${SHARE}/fixtures:ro" \
        -v "${work}/sysfs:${SHARE}/sysfs:ro" -v "${work}/nvme0:/dev/nvme0" "${image}" > /dev/null
}
# A file of the app's /data, read from outside, so not under the profile
data_file() { docker cp "${net}-app:/data/$1" - 2> /dev/null | tar -xO 2> /dev/null || true; }
# As Home Assistant's ingress proxy and an MQTT client next to the app
client() { docker run --rm --network "${net}" --ip "${INGRESS_IP}" --entrypoint bash "${image}" -c "$1"; }
# The page's status code at address $2, waiting up to $1 seconds for an answer
page_status() {
    client "for _ in \$(seq 1 $1); do
        python3 -c 'import urllib.request; print(urllib.request.urlopen(\"http://$2:8099/\", timeout=2).status)' \
            2> /dev/null && exit 0
        sleep 1
    done; echo none"
}
# The page reads the status files every 15 seconds
page_shows_reading() {
    local page
    page=$(client "for _ in \$(seq 1 45); do
        python3 -c 'import urllib.request; print(urllib.request.urlopen(\"http://${APP_IP}:8099/\", timeout=2).read().decode())' \
            2> /dev/null | grep -o 'The drive is healthy' && exit 0
        sleep 1
    done")
    [[ "${page}" == 'The drive is healthy' ]] && ok 'the page shows the reading' || fail 'the page shows no reading'
}
history_saved() {
    local saved
    saved=$(data_file web/history.json | jq -c '.drives | keys' 2> /dev/null || true)
    [[ "${saved}" == '["nvme0"]' ]] && ok "$1" || fail "$1: '${saved}'"
}
# Host process of the app whose command line contains $2: "pid user"
process() { docker top "$1" -eo pid,user,args | awk -v want="$2" 'NR > 1 && index($0, want) { print $1, $2; exit }'; }

profile=''
${apparmor} && start=$(kernel_lines)
if ${apparmor}; then
    sudo apparmor_parser -r -W "${profile_file}"
    profile=nvme_monitor
fi
start_app "${net}-app" "${APP_IP}" "${profile}"

echo '# The first start, with an empty /data'
state=$(client 'for _ in $(seq 1 60); do
    s=$(mosquitto_sub -h broker -t nvme_monitor/health_problem --retained-only -W 1 -C 1 2> /dev/null) && [ "$s" = OFF ] && break
    sleep 1
done; echo "${s:-}"')
[[ "${state}" == OFF ]] && ok 'Drive problem sent to the broker' || fail "Drive problem: '${state}'"
device=$(client 'mosquitto_sub -h broker -t homeassistant/device/nvme_monitor/config --retained-only -W 2 -C 1 2> /dev/null' \
    | jq -c '.components | keys' 2> /dev/null || true)
[[ "${device}" == '["health_problem"]' ]] && ok 'device discovery sent' || fail "device discovery: '${device}'"
code=$(page_status 30 "${APP_IP}")
[[ "${code}" == 200 ]] && ok 'the page answers the ingress proxy' || fail "page: ${code}"
page_shows_reading

# s6 starts each service as ./run in its folder; the page's run hands over
# to python, so the monitor is the one still running ./run
read -r monitor monitor_user <<< "$(process "${net}-app" 'bashio ./run')"
read -r web web_user <<< "$(process "${net}-app" nvme_web.py)"
# The host shows the user's ID only
nvmeweb=$(docker run --rm --entrypoint id "${image}" -u nvmeweb)
[[ "${monitor_user:-}" == root ]] && ok 'the monitor runs as root' || fail "monitor user: '${monitor_user:-none}'"
[[ "${web_user:-}" == "${nvmeweb}" ]] && ok 'the page runs as nvmeweb' || fail "page user: '${web_user:-none}'"
if ${apparmor}; then
    for name_pid in "monitor ${monitor:-}" "page ${web:-}"; do
        read -r name pid <<< "${name_pid}"
        label=$(sudo cat "/proc/${pid}/attr/current" 2> /dev/null | tr -d '\0' || true)
        [[ "${label}" == 'nvme_monitor (enforce)' ]] && ok "the ${name} is confined: ${label}" || fail "the ${name} runs as '${label}'"
    done
    caps=$(sudo awk '/^CapEff/ { print $2 }' "/proc/${web}/status")
    [[ "${caps}" == 0000000000000000 ]] && ok 'the page has no capabilities' || fail "page capabilities: ${caps}"
fi

echo '# A regular stop'
docker stop -t 20 "${net}-app" > /dev/null
avail=$(client 'mosquitto_sub -h broker -t nvme_monitor/availability --retained-only -W 2 -C 1 2> /dev/null' || true)
[[ "${avail}" == offline ]] && ok 'offline after the stop' || fail "availability: '${avail}'"
history_saved 'the history is saved in the folder made at the start'
[[ -z "$(data_file web/history.json.broken)" ]] && ok 'nothing set aside' || fail 'a history was set aside at the first start'

echo '# The next start, with a damaged history'
docker rm -f "${net}-app" > /dev/null
# The history cut short, next to one set aside before; both belong to root
docker run --rm --network none -v "${net}-app:/data" --entrypoint bash "${image}" -c '
    rm /data/web/history.json
    printf "{\"drives\": {\"nvme0\": {\"hou" > /data/web/history.json
    echo older > /data/web/history.json.broken'
start_app "${net}-app" "${APP_IP}" "${profile}"
page_shows_reading
docker stop -t 20 "${net}-app" > /dev/null
[[ "$(data_file web/history.json.broken)" == '{"drives": {"nvme0": {"hou' ]] \
    && ok 'the damaged history is set aside' || fail 'the damaged history is not set aside'
history_saved 'a new history is saved'

if ${apparmor}; then
    found=$(denials nvme_monitor "${start}")
    if [[ -z "${found}" ]]; then
        ok 'no denial for the profile'
    else
        fail 'denials for the profile:'
        echo "${found}"
    fi

    echo '# The check catches a missing rule'
    # negative <name> <rule>: loads the profile without the rule as nvme_monitor_<name>
    negative() {
        local copy="${work}/negative_$1.txt"
        grep -vxF "  $2" "${profile_file}" | sed "s/^profile nvme_monitor /profile nvme_monitor_$1 /" > "${copy}"
        if (( $(wc -l < "${profile_file}") - $(wc -l < "${copy}") != 1 )) || ! grep -q "^profile nvme_monitor_$1 " "${copy}"; then
            fail "the copy of the profile without '$2' is not as expected"
        fi
        sudo apparmor_parser -r -W "${copy}"
    }
    # denied <name> <path>: the kernel logged a denial below the path
    denied() {
        local found
        found=$(denials "nvme_monitor_$1" "${start}" | grep -F "name=\"$2" || true)
        [[ -n "${found}" ]] && ok "without $1: the kernel logs the denial: $(head -1 <<< "${found}" | grep -o 'name="[^"]*"')" \
            || fail "without $1: no denial logged for $2"
    }
    start=$(kernel_lines)
    negative lib '/usr/local/lib/** rm,'
    negative data '/data/** rwk,'
    docker rm -f "${net}-app" > /dev/null
    # Both at once, so the wait for a page that must not come is spent once
    start_app "${net}-lib" "${APP_IP}" nvme_monitor_lib
    start_app "${net}-data" "${APP2_IP}" nvme_monitor_data
    code=$(page_status 20 "${APP_IP}")
    [[ "${code}" != 200 ]] && ok "without lib: the page fails (${code})" || fail 'without lib: the page works'
    code=$(page_status 2 "${APP2_IP}")
    [[ "${code}" != 200 ]] && ok "without data: the page fails at the first start (${code})" || fail 'without data: the page works'
    denied lib /usr/local/lib/
    denied data /data/web
else
    echo 'skipped: the profile itself (no AppArmor here)'
fi

if (( failed )); then
    echo '--- processes'
    docker top "${net}-app" -eo pid,user,args 2> /dev/null || true
    echo '--- app log'
    docker logs "${net}-app" 2>&1 | tail -n 40 || true
    exit 1
fi
echo 'All tests passed'
