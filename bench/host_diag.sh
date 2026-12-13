#!/usr/bin/env bash
# 真机卡顿取证：在“风扇狂转/整机卡”时运行，约 90 秒，输出 var/host-diag-<时间>.log
# 不需要 root，不安装任何东西。跑完把日志告诉我（我自己读）。
set -u
STAMP=$(date +%Y%m%d-%H%M%S)
OUT="var/host-diag-${STAMP}.log"
mkdir -p var
exec >"$OUT" 2>&1

echo "== 时间: $(date -Is)  主机: $(uname -sr) =="
echo
echo "== loadavg =="; cat /proc/loadavg
echo
echo "== CPU 型号/核数 =="; lscpu | grep -E "Model name|^CPU\(s\)|Thread|Core|MHz" | head -8
echo
echo "== 内存 =="; free -h
echo
echo "== 当前 CPU 占用 top 20（快照1） =="
ps -eo pid,ppid,pcpu,pmem,stat,etime,comm,args --sort=-pcpu | head -21 | cut -c1-200
echo
echo "== 疑似周期性重活 =="
pgrep -af "fossilize|ShaderCache|steam.*(update|precache)|baloo|updatedb|btrfs|snapper|kswapd|kcompactd|tracker" | head -20
echo "baloo: $(command -v balooctl >/dev/null && balooctl status 2>&1 | head -3 || echo 'balooctl 不存在')"
echo
echo "== 温度/功耗（有就记） =="
command -v sensors >/dev/null && sensors 2>/dev/null | grep -Ei "Core|Package|Tctl|edge|junction|fan|RPM" | head -20 || echo "没有 sensors"
for z in /sys/class/thermal/thermal_zone*/; do
  [ -r "$z/temp" ] || continue
  printf "%s %s %s°C\n" "$z" "$(cat "$z/type" 2>/dev/null)" "$(( $(cat "$z/temp") / 1000 ))"
done | head -12
command -v nvidia-smi >/dev/null && nvidia-smi --query-gpu=name,temperature.gpu,utilization.gpu,power.draw,clocks.sm --format=csv,noheader 2>/dev/null | head -3 || true
echo
echo "== IO / swap 活动（5 秒） =="
vmstat 1 5
echo
echo "== 内核近期告警（温度/降频/IO/OOM） =="
dmesg 2>/dev/null | grep -Ei "thermal|throttl|mce|oom|hung task|blocked for more|nvrm|Xid" | tail -20 || echo "dmesg 无权限，跳过"

echo
echo "== 60 秒后再采一次 top（对比如前 20 秒是否同一批进程） =="
sleep 60
date -Is
ps -eo pid,pcpu,pmem,stat,comm,args --sort=-pcpu | head -21 | cut -c1-200
echo
echo "== 完成，日志: $OUT =="
