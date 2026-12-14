"""Prepare versioned assets, upload without replacement, and verify a release.

Usage: py -3 scripts/release.py prepare|upload|verify
Requires existing build outputs; never starts the application or opens its DB.
"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from fiber_tensile.config import APP_NAME, APP_VERSION

REPO = "JinzZC/multifunctional-materials-calculation-platform"
PREFIX = f"multifunctional-materials-calculation-platform-v{APP_VERSION}-windows-x64"
NAMES = (f"{PREFIX}.zip", f"{PREFIX}-portable.exe", "SHA256SUMS.txt")


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified_build(dist, commit):
    """Require a fresh packaged self-test bound to both EXEs and this commit."""
    dist = Path(dist)
    checks = dist / "package-checks.json"
    if not checks.is_file():
        raise ValueError("缺少双 EXE 自检记录，请先运行 scripts/verify_exe.ps1")
    rows = json.loads(checks.read_text(encoding="utf-8-sig"))
    folder = dist / APP_NAME / f"{APP_NAME}.exe"
    portable = dist / f"{APP_NAME}单文件版.exe"
    if len(rows) != 2 or {row.get("sha256") for row in rows} != {sha256(folder), sha256(portable)}:
        raise ValueError("构建产物与自检摘要不一致")
    for row in rows:
        if (row.get("version") != APP_VERSION or row.get("commit") != commit
                or row.get("dirty") is not False):
            raise ValueError("自检版本、提交号或工作区状态不符合发布要求")
    return folder, portable


def check_prepared(paths, executables):
    folder, portable = executables
    with zipfile.ZipFile(paths[0]) as archive:
        with archive.open(f"{APP_NAME}/{APP_NAME}.exe") as handle:
            zipped = hashlib.file_digest(handle, "sha256").hexdigest()
    if zipped != sha256(folder) or sha256(paths[1]) != sha256(portable):
        raise ValueError("附件与已自检的 EXE 不一致")


def prepare(dist):
    dist = Path(dist)
    folder = dist / APP_NAME
    portable = dist / f"{APP_NAME}单文件版.exe"
    if not (folder / f"{APP_NAME}.exe").is_file() or not portable.is_file():
        raise ValueError("缺少构建产物，请先运行 py -3 scripts/build.py")
    files = sorted(folder.rglob("*"))
    for path in files:
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"发布目录不能包含链接：{path}")
        if path.is_file() and (path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".log", ".ini"}
                               or path.name.endswith(("-wal", "-shm"))):
            raise ValueError(f"发布目录包含用户数据或设置：{path}")
    destination = dist / f"release-v{APP_VERSION}"
    if destination.exists():
        raise ValueError(f"输出目录已存在，请检查后另行保存：{destination}")
    with tempfile.TemporaryDirectory(prefix="release-", dir=dist) as staging:
        stage = Path(staging)
        with zipfile.ZipFile(stage / NAMES[0], "w", zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                if path.is_file():
                    archive.write(path, path.relative_to(dist))
        shutil.copy2(portable, stage / NAMES[1])
        (stage / NAMES[2]).write_text(
            "".join(f"{sha256(stage / name)}  {name}\n" for name in NAMES[:2]),
            encoding="utf-8",
        )
        shutil.move(str(stage), str(destination))
    return destination


def local_assets(directory):
    directory = Path(directory)
    if {p.name for p in directory.iterdir()} != set(NAMES):
        raise ValueError("发布目录必须恰好包含 ZIP、便携 EXE 和 SHA256SUMS.txt")
    paths = [directory / name for name in NAMES]
    if any(not path.is_file() or path.stat().st_size == 0 for path in paths):
        raise ValueError("附件缺失或为空")
    expected = "".join(f"{sha256(path)}  {path.name}\n" for path in paths[:2])
    if paths[2].read_text(encoding="utf-8") != expected:
        raise ValueError("本地附件与校验文件不一致，请重新准备发布文件")
    return paths


def remote_release(repo):
    result = subprocess.run(
        ["gh", "release", "view", f"v{APP_VERSION}", "--repo", repo,
         "--json", "tagName,assets"], check=True, capture_output=True, text=True,
        encoding="utf-8",
    )
    return json.loads(result.stdout)


def verify_assets(paths, release):
    if missing_assets(paths, release):
        raise ValueError("远程附件数量不符合预期")


def missing_assets(paths, release):
    names = [asset["name"] for asset in release["assets"]]
    if len(names) != len(set(names)) or not set(names).issubset(NAMES):
        raise ValueError("目标发布已有附件与预期不符，停止上传")
    if release.get("tagName") != f"v{APP_VERSION}":
        raise ValueError("远程标签与应用版本不一致")
    by_name = {path.name: path for path in paths}
    for asset in release["assets"]:
        path = by_name[asset["name"]]
        if (asset.get("state") != "uploaded" or asset.get("size") != path.stat().st_size
                or asset.get("digest") != f"sha256:{sha256(path)}"):
            raise ValueError(f"已有附件与本地的大小、状态或 SHA-256 不一致：{path.name}")
    return [path for path in paths if path.name not in names]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "upload", "verify"))
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--repo", default=REPO)
    args = parser.parse_args()
    if args.action == "prepare":
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        verified_build(args.dist, commit)
        print(prepare(args.dist))
        return
    paths = local_assets(args.dist / f"release-v{APP_VERSION}")
    release = remote_release(args.repo)
    if args.action == "upload":
        missing = missing_assets(paths, release)
        if missing:
            commit = subprocess.check_output(
                ["gh", "api", f"repos/{args.repo}/commits/v{APP_VERSION}", "--jq", ".sha"],
                text=True).strip()
            check_prepared(paths, verified_build(args.dist, commit))
            subprocess.run(["gh", "release", "upload", f"v{APP_VERSION}",
                            *map(str, missing), "--repo", args.repo], check=True)
            release = remote_release(args.repo)
    verify_assets(paths, release)
    print("Release verified: names, count, sizes and SHA-256 match.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Release failed: {exc}", file=sys.stderr)
        sys.exit(1)
