#!/usr/bin/env bash
# Started by run.sh inside the private namespace, in the server folder.
# Usage: server.sh TRACE.gdb   (environment: OUT, LIVE, STOP)
set -euo pipefail
[[ $(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " ") == lo ]] || { echo "Network is not isolated" >&2; exit 1; }
# LAN mode listens on its ports, so loopback is up. Nothing else exists to reach.
ip link set lo up
: >"$LIVE"
(
    # Wait for the console to report the load. The lookups come after it, so wait SETTLE
    # seconds more, then until no spawn lookup came for 3 s.
    for _ in $(seq 300); do
        sleep 1
        grep -qsE "Load succeeds|ailed" Logs/Console*.txt && break
    done
    sleep "${SETTLE:-10}"
    while (( $(date +%s) - $(stat -c %Y "$LIVE") < 3 )); do sleep 1; done
    # trace.gdb accepts the trace only after this marker and a SIGINT stop.
    : >"$STOP"
    pkill -INT -x TrackmaniaServe
) &
gdb -nx -batch -x "$1" --args ./TrackmaniaServer /nodaemon /lan \
    /dedicated_cfg=dedicated_cfg.txt /game_settings=MatchSettings/waypoint_spawn.txt
