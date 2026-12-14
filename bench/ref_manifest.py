"""参考瓦片包清单：生成/校验 MANIFEST.json + checksums.sha256。

用途：
- 入库（只提交清单，不提交瓦片本体）
- 重建参考包后比对：文件数、总字节、逐文件 sha256、整体 digest

用法：
  python3 bench/ref_manifest.py --pack var/tiles-ref/81b7bf99
  python3 bench/ref_manifest.py --pack var/tiles-ref/81b7bf99 --verify
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def scan(pack: Path) -> list[tuple[str, int, str]]:
    out = []
    for path in sorted(pack.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(pack).as_posix()
        if rel.startswith(".") or rel in ("MANIFEST.json", "checksums.sha256"):
            continue
        out.append((rel, path.stat().st_size, sha256_file(path)))
    return out


def digest(entries: list[tuple[str, int, str]]) -> str:
    h = hashlib.sha256()
    for rel, size, sha in entries:
        h.update(f"{rel}\0{size}\0{sha}\n".encode())
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", required=True)
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    pack = Path(args.pack)
    if not pack.is_dir():
        raise SystemExit(f"not a directory: {pack}")
    manifest_path = pack / "MANIFEST.json"
    entries = scan(pack)
    new_digest = digest(entries)
    if args.verify:
        if not manifest_path.exists():
            raise SystemExit("MANIFEST.json missing — run without --verify first")
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        old_map = {e["path"]: (e["size"], e["sha256"]) for e in old["files"]}
        new_map = {rel: (size, sha) for rel, size, sha in entries}
        missing = sorted(set(old_map) - set(new_map))
        extra = sorted(set(new_map) - set(old_map))
        changed = sorted(k for k in set(old_map) & set(new_map) if old_map[k] != new_map[k])
        print(f"清单 {old['files']} 个文件、整体 digest {old['digest']}")
        print(f"当前 {len(entries)} 个文件、整体 digest {new_digest}")
        print(f"缺失 {len(missing)} 新增 {len(extra)} 变化 {len(changed)}")
        for k in (missing + extra + changed)[:20]:
            print(f"  {k}")
        ok = not (missing or extra or changed) and old["digest"] == new_digest
        print("校验通过" if ok else "校验不通过")
        raise SystemExit(0 if ok else 1)
    total_bytes = sum(size for _, size, _ in entries)
    manifest = {
        "pack": pack.name,
        "files": len(entries),
        "total_bytes": total_bytes,
        "digest": new_digest,
        "digest_rule": "sha256 over lines 'rel\\0size\\0sha256\\n' in sorted order",
        "entries": entries,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    (pack / "checksums.sha256").write_text(
        "".join(f"{sha}  {rel}\n" for rel, _size, sha in entries), encoding="utf-8"
    )
    print(f"写入 {manifest_path}：{len(entries)} 个文件、{total_bytes/1e6:.1f} MB、digest {new_digest}")
    print(f"写入 {pack/'checksums.sha256'}（可直接 `sha256sum -c`）")


if __name__ == "__main__":
    main()
