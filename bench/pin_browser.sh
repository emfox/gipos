#!/usr/bin/env bash
# 把 Firefox（含所有 Web Content 子进程）钉到 0-5 核，并降一点优先级，给 KWin 留 6-7。
# 之前用 pgrep -x firefox 漏掉了 "Web Content"/"Isolated Web Co" 子进程；这里直接从 cgroup 取 PID。
# 可重复执行；Firefox 重启后需要再跑一次。
set -u
BASE=/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice
pinned=0
for dir in "$BASE"/app-firefox*.service; do
  [ -d "$dir" ] || continue
  while read -r pid; do
    [ -n "$pid" ] || continue
    taskset -apc 0-5 "$pid" >/dev/null 2>&1 && pinned=$((pinned+1))
    renice -n 10 -p "$pid" >/dev/null 2>&1 || true
  done < "$dir/cgroup.procs"
done
echo "pinned ${pinned} firefox processes (all threads) to CPUs 0-5, nice +10"
echo "验证：taskset -apc -p <pid>  |  ps -eo pid,ni,comm | grep -iE 'content|firefox' | head"
