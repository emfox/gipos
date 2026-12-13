#!/usr/bin/env bash
# 面向"整机冻住几十秒"的常驻取证：每 3 秒记一次负载/内存/头号进程，
# 每 12 秒记 GPU 温度/占用/降频原因，每分钟记内核告警。
# 轻量、只读、不要 root。开始后你正常玩，冻住也不用管它。
#   nohup bash bench/freeze_probe.sh >/dev/null 2>&1 &
# 日志：var/freeze.log（我读）
set -u
cd "$(dirname "$0")/.." || exit 1
OUT="var/freeze.log"
: >"$OUT"
END=$(( $(date +%s) + 7200 ))
i=0
echo "# freeze probe start $(date -Is)  (每 3s 采样，最长 2h)" >>"$OUT"
while [ "$(date +%s)" -lt "$END" ]; do
  TS=$(date +%H:%M:%S)
  read -r L1 L2 L3 _ < /proc/loadavg
  MEM=$(free -m | awk '/^Mem:/{print $3"/"$2"MB"}')
  SWP=$(free -m | awk '/^Swap:/{print $3"/"$2"MB"}')
  {
    echo "== $TS load=$L1,$L2,$L3 mem=$MEM swap=$SWP"
    ps -eo pcpu,pmem,stat,comm --sort=-pcpu 2>/dev/null | sed -n '2,7p'
  } >>"$OUT"
  if [ $((i % 4)) -eq 0 ]; then
    {
      echo "--- $TS vmstat: $(vmstat 1 2 2>/dev/null | tail -1)"
      command -v sensors >/dev/null && sensors 2>/dev/null | grep -Ei 'Package|Tctl|Composite|fan' | head -4
      command -v nvidia-smi >/dev/null && nvidia-smi --query-gpu=temperature.gpu,utilization.gpu,power.draw,clocks_throttle_reasons.active --format=csv,noheader 2>/dev/null | head -2
    } >>"$OUT"
  fi
  if [ $((i % 20)) -eq 0 ]; then
    {
      echo "--- $TS dmesg"
      dmesg 2>/dev/null | grep -Ei 'xid|nvrm|thermal|throttl|oom|hung task|blocked for more' | tail -6
      echo "--- $TS steam/proton 进程"
      pgrep -af "fossilize|ShaderCache|steamwebhelper|wine|proton|dxvk" 2>/dev/null | head -6
    } >>"$OUT"
  fi
  i=$((i + 1))
  sleep 3
done
echo "# freeze probe stop $(date -Is)" >>"$OUT"
