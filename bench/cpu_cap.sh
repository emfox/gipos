#!/usr/bin/env bash
# 给 CPU 设一个"上限频率"，避免冲上 100°C 后被 intel_pstate 压到 8% 那种断崖式降频。
# 用法（需要 sudo）：
#   sudo bash bench/cpu_cap.sh 3200000     # 上限 3.2 GHz，通常能把温度压在 90°C 以下
#   sudo bash bench/cpu_cap.sh 2600000     # 更凉，适合轻薄本长跑
#   sudo bash bench/cpu_cap.sh --restore   # 恢复硬件上限
set -u
if [ "$(id -u)" -ne 0 ]; then echo "需要 sudo"; exit 1; fi
if [ "${1:-}" = "--restore" ]; then
  for c in /sys/devices/system/cpu/cpu[0-9]*/cpufreq; do
    [ -r "$c/cpuinfo_max_freq" ] && echo "$(cat "$c/cpuinfo_max_freq")" > "$c/scaling_max_freq" 2>/dev/null || true
  done
  echo "已恢复硬件上限：$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq) kHz"
  exit 0
fi
LIMIT="${1:-3200000}"
case "$LIMIT" in (*[!0-9]*|'') echo "参数必须是 kHz 数字，例如 3200000"; exit 2;; esac
n=0
for c in /sys/devices/system/cpu/cpu[0-9]*/cpufreq; do
  min=$(cat "$c/scaling_min_freq" 2>/dev/null || echo 0)
  if [ "$LIMIT" -lt "$min" ]; then echo "上限 $LIMIT 低于 min $min，跳过 $c"; continue; fi
  echo "$LIMIT" > "$c/scaling_max_freq" 2>/dev/null && n=$((n+1))
done
echo "已限制 ${n} 个 CPU 的上限频率为 ${LIMIT} kHz（$(( LIMIT/1000 )) MHz）"
echo "查看：grep . /sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq"
echo "恢复：sudo bash bench/cpu_cap.sh --restore"
