#!/bin/bash
# Hold one control for N pulses, then release, and print the measured change.
# usage: probe.sh <group> <kind> <axis> <step> [state-key] [speed-mm/s] [pulses]
#   probe.sh head joint 0 1 head 6 20
#   probe.sh leg  joint 3 1 leg  6 20
#   probe.sh base base  0 1 odom 10 20
#   probe.sh left_arm tool 3 1 left_arm 6 20
set -u
BASE=http://192.168.1.88:8088
H=(-H 'Host: 192.168.1.88:8088')
post(){ curl -s -m 4 "${H[@]}" -H 'Origin: http://192.168.1.88:8088' -H 'Content-Type: application/json' -d "$1" "$BASE/action"; }
state(){ curl -s -m 4 "${H[@]}" "$BASE/state"; }
jq_py(){ python3 -c "import json,sys;d=json.load(sys.stdin);print($1)"; }

group=$1 kind=$2 axis=$3 step=$4 key=${5:-} speed=${6:-6} n=${7:-20}

B=$(post "{\"op\":\"begin\",\"token\":\"local\",\"group\":\"$group\",\"kind\":\"$kind\",\"axis\":$axis,\"step\":$step,\"speed\":$speed,\"stamp\":0}")
ID=$(echo "$B" | jq_py 'd.get("id","")' 2>/dev/null)
ST=$(echo "$B" | jq_py 'd.get("stamp","")' 2>/dev/null)
if [ -z "${ID:-}" ]; then echo "begin failed: $B"; exit 1; fi

show(){ [ -z "$key" ] && return; state | python3 -c "
import json,sys
d=json.load(sys.stdin);k='$key'
v=d.get('odom',{}).get('position',[]) if k=='odom' else d['q'].get(k,[])
print(k,[round(x,3) for x in v])"; }
show | sed 's/^/before /'

for i in $(seq 1 "$n"); do
  S=$(post "{\"op\":\"pulse\",\"token\":\"local\",\"id\":\"$ID\",\"seq\":$i,\"stamp\":$ST}")
  ST=$(echo "$S" | jq_py 'd.get("stamp","")' 2>/dev/null)
  [ -z "${ST:-}" ] && { echo "pulse $i failed: $S"; break; }
  sleep 0.05
done
echo "hold: $S"
post "{\"op\":\"release\",\"token\":\"local\",\"id\":\"$ID\"}" >/dev/null
sleep 0.4
show | sed 's/^/after  /'
