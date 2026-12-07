#!/usr/bin/env python3
"""把 app/ 源码打进飞牛 FPK 安装包。

用法：
    python scripts/build_fpk.py
    python scripts/build_fpk.py --fnpack "C:/Users/YZ/fnpack/fnpack123.exe"

说明：
- 生成 build/fpk_stage/（打包工作目录）与 dist/shuati_<版本>.fpk
- Windows 上请使用 fnpack 1.2.3：官方 1.3.3 在 Windows 有 fsync 报错（Access is denied）
- 未签名包安装时飞牛会提示签名风险，个人自用勾选继续即可
"""

import argparse
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FPK_DIR = ROOT / "fpk"
STAGE = ROOT / "build" / "fpk_stage"
DIST = ROOT / "dist"


def read_manifest() -> dict:
    data = {}
    for line in (FPK_DIR / "manifest").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip()
    return data


def find_fnpack(explicit: str | None) -> str:
    candidates = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get("FNPACK"):
        candidates.append(os.environ["FNPACK"])
    candidates.append(str(ROOT / "tools" / "fnpack.exe"))
    candidates.append(str(ROOT / "tools" / "fnpack"))
    which = shutil.which("fnpack")
    if which:
        candidates.append(which)
    if os.name == "nt":
        home = Path(os.environ.get("USERPROFILE", "")).expanduser()
        candidates.append(str(home / "fnpack" / "fnpack123.exe"))
        candidates.append(str(home / "fnpack" / "fnpack.exe"))
    for path in candidates:
        if path and Path(path).is_file():
            return path
    raise SystemExit("找不到 fnpack，请用 --fnpack 指定可执行文件路径")


def copy_app() -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)

    # 1) 包元数据：manifest / cmd / config / wizard / 图标 / ui
    shutil.copytree(FPK_DIR, STAGE, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    # 2) 应用主体：target/app 下保留 server.py 与 static
    shutil.copytree(
        ROOT / "app",
        STAGE / "app" / "app",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    (STAGE / "wizard").mkdir(exist_ok=True)

    # 3) 模板文件随 app/static 一起打包
    template = STAGE / "app" / "app" / "static" / "template.xlsx"
    if not template.is_file():
        raise SystemExit("缺少 app/static/template.xlsx")

    # 4) 生命周期脚本可执行权限（在 Linux 上有效）
    for name in (STAGE / "cmd").iterdir():
        if name.is_file():
            try:
                name.chmod(0o755)
            except OSError:
                pass


def run_build(fnpack: str) -> Path:
    help_text = subprocess.run(
        [fnpack, "build", "--help"], capture_output=True, text=True
    ).stdout
    args = [fnpack, "build", "-d", str(STAGE)]
    if "--nosign" in help_text:
        args.append("--nosign")
    proc = subprocess.run(args, cwd=STAGE, text=True, capture_output=True)
    if proc.returncode != 0 or "Packing successfully" not in (proc.stdout + proc.stderr):
        print(proc.stdout)
        print(proc.stderr, file=sys.stderr)
        raise SystemExit("fnpack 打包失败")

    packages = sorted(STAGE.glob("*.fpk"), key=lambda p: p.stat().st_mtime)
    if not packages:
        raise SystemExit("fnpack 未生成 .fpk 文件")
    return packages[-1]


def repack_tar(source, mode_for) -> bytes:
    """按给定权限重写 tar.gz，避免 Windows 下 fnpack 统一写成 0666。"""
    members = []
    with tarfile.open(fileobj=source, mode="r:gz") as archive:
        for member in archive.getmembers():
            data = archive.extractfile(member).read() if member.isfile() else None
            member.mode = mode_for(member)
            members.append((member, data))

    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for member, data in members:
            if data is None:
                archive.addfile(member)
            else:
                archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


def normalize_modes(package: Path) -> None:
    app_checksum = None

    def app_mode(member: tarfile.TarInfo) -> int:
        # CGI 入口必须可执行；其余应用资源保持只读
        if member.isdir():
            return 0o755
        if member.name == "ui/index.cgi" or member.name.endswith("/ui/index.cgi"):
            return 0o755
        return 0o644

    with tarfile.open(package, "r:gz") as outer:
        entries = []
        for member in outer.getmembers():
            payload = outer.extractfile(member).read() if member.isfile() else None
            if member.name == "app.tgz" and payload is not None:
                payload = repack_tar(io.BytesIO(payload), app_mode)
                member.size = len(payload)
                app_checksum = hashlib.md5(payload).hexdigest()
            if member.name.startswith("cmd/"):
                mode = 0o755 if member.isdir() else 0o755
            else:
                mode = 0o755 if member.isdir() else 0o644
            member.mode = mode
            entries.append((member, payload))

    if app_checksum:
        for member, payload in entries:
            if member.name == "manifest" and payload is not None:
                text = payload.decode("utf-8")
                text = re.sub(
                    r"(?m)^checksum\s*=.*$",
                    f"checksum              = {app_checksum}",
                    text,
                )
                payload = text.encode("utf-8")
                member.size = len(payload)
                for index, item in enumerate(entries):
                    if item[0] is member:
                        entries[index] = (member, payload)
                        break

    temp = package.with_suffix(".fpk.tmp")
    try:
        with tarfile.open(temp, "w:gz") as archive:
            for member, payload in entries:
                if payload is None:
                    archive.addfile(member)
                else:
                    archive.addfile(member, io.BytesIO(payload))
        temp.replace(package)
    finally:
        if temp.exists():
            temp.unlink()


def verify(fpkg: Path, manifest: dict) -> None:
    with tarfile.open(fpkg, "r:gz") as outer:
        names = outer.getnames()
        for required in ("manifest", "ICON.PNG", "ICON_256.PNG", "cmd/main", "app.tgz"):
            if required not in names:
                raise SystemExit(f"包内缺少 {required}")
        app_tgz = outer.extractfile("app.tgz")
        app_bytes = app_tgz.read()
        manifest_text = outer.extractfile("manifest").read().decode("utf-8")
        checksum = ""
        for line in manifest_text.splitlines():
            if line.startswith("checksum"):
                checksum = line.split("=", 1)[1].strip()
        if checksum != hashlib.md5(app_bytes).hexdigest():
            raise SystemExit("manifest checksum 与 app.tgz 不一致")
        with tarfile.open(fileobj=io.BytesIO(app_bytes), mode="r:gz") as inner:
            inner_names = inner.getnames()
            for required in (
                "ui/config",
                "ui/index.cgi",
                "ui/images/icon_v109_0.png",
                "ui/images/icon_v109_64.png",
                "ui/images/icon_v109_128.png",
                "ui/images/icon_v109_256.png",
                "ui/images/icon_v109_512.png",
                "app/server.py",
            ):
                if required not in inner_names:
                    raise SystemExit(f"应用目录缺少 {required}")
            cgi = inner.getmember("ui/index.cgi")
            if not cgi.mode & 0o111:
                raise SystemExit("ui/index.cgi 没有可执行权限")
    print(f"校验通过：{fpkg.name}，{fpkg.stat().st_size} bytes")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fnpack", help="fnpack 可执行文件路径")
    args = parser.parse_args()

    manifest = read_manifest()
    fnpack = find_fnpack(args.fnpack)
    print(f"使用 fnpack：{fnpack}")

    copy_app()
    package = run_build(fnpack)
    normalize_modes(package)

    DIST.mkdir(exist_ok=True)
    version = manifest.get("version", "0.0.0")
    target = DIST / f"shuati_{version}.fpk"
    shutil.copy2(package, target)

    verify(target, manifest)

    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (DIST / f"shuati_{version}.fpk.sha256").write_text(
        f"{digest}  shuati_{version}.fpk\n", encoding="utf-8"
    )
    print(f"输出：{target}")
    print(f"SHA256：{digest}")


if __name__ == "__main__":
    main()
