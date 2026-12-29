#!/usr/bin/env bash
# RAM guard: run on an LXD node from cron. Stops the heaviest container when host RAM is high.
export PATH=$PATH:/usr/sbin:/sbin:/snap/bin
LIMIT=75         # host RAM percent
EXEMPT=""        # containers that must never be stopped
WEBHOOK_URL=""   # optional Discord webhook
PROC=${PROC:-/proc}
CG=${CG:-/sys/fs/cgroup}

used=$(awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} END{printf "%d",(t-a)*100/t}' "$PROC/meminfo")
(( used >= LIMIT )) || exit 0

top="" best=0
for d in "$CG"/lxc.payload.*; do
  [[ -r $d/memory.current ]] || continue
  id=${d##*/lxc.payload.}
  [[ " $EXEMPT " == *" $id "* ]] && continue
  cache=$(awk '/^inactive_file /{print $2}' "$d/memory.stat" 2>/dev/null)
  mem=$(( $(<"$d/memory.current") - ${cache:-0} ))
  (( mem > best )) && { best=$mem; top=$id; }
done

if [[ -z $top ]]; then msg="RAM guard: host RAM ${used}%, no container to stop"
else msg="RAM guard: host RAM ${used}%, stopping container $top ($((best / 1048576)) MB)"; fi
logger -t ramguard "$msg"
[[ -n $top ]] && lxc stop "$top" --force
[[ -n $WEBHOOK_URL ]] && curl -s -m 10 -H 'Content-Type: application/json' -d "{\"content\":\"$msg\"}" "$WEBHOOK_URL" >/dev/null
exit 0
