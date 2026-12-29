#!/usr/bin/env bash
# Stops LXD containers running known miners. Run on each LXD NODE from cron:
#   * * * * * root /usr/local/bin/antiminer.sh
export PATH=$PATH:/usr/sbin:/sbin:/snap/bin
WEBHOOK_URL=""   # optional Discord webhook for alerts
EXEMPT=""        # container names, example: "svm-v9-vps-123-1"
NAMES='^(xmrig|xmr-stak.*|minerd|cpuminer.*|ccminer|ethminer|t-rex|lolminer|nbminer|phoenixminer|gminer|nanominer|srbminer.*|kdevtmpfsi|kinsing)$'
PROC=${PROC:-/proc}
declare -A seen
while read -r pid comm args; do
  [[ ${comm,,} =~ $NAMES || $args =~ stratum\+(tcp|ssl|tls):// ]] || continue
  # anchored at the start, so a nested cgroup inside a container cannot name another container
  name=$(sed -nE 's#^[0-9]+:[^:]*:/lxc\.payload\.([^/]+).*#\1#p' "$PROC/$pid/cgroup" 2>/dev/null | head -n1)
  [[ -z $name || " $EXEMPT " == *" $name "* || -n ${seen[$name]:-} ]] && continue
  seen[$name]=1
  msg="Anti-mining: stopping container $name (process: ${comm//[^a-zA-Z0-9._-]/})"
  logger -t antiminer "$msg"
  lxc stop "$name" --force
  [[ -n $WEBHOOK_URL ]] && curl -s -m 10 -H 'Content-Type: application/json' -d "{\"content\":\"$msg\"}" "$WEBHOOK_URL" >/dev/null
done < <(ps -eo pid=,comm=,args=)
exit 0
