"""GitHub stable releases for automatic and manual Windows upgrades."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
from contextlib import contextmanager
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import Path

import requests

from . import __version__, windows_version
from .capture_status import Win32Probe

API = "https://api.github.com/repos/SCP24317628/haikesi/releases/latest"
HOME = "https://github.com/SCP24317628/haikesi/releases"
SETUP = "Haikesi-Setup.exe"
MAX_SIZE = 512 * 1024**2
LOW_HINT = "当前为低完整性环境。请退出助手，用普通账户在本机用户目录重新安装，不要修改系统安全设置。"
FOLDER = re.compile(r"setup-[a-z0-9_]{8}")
EVENTS = {
    "startup": "启动时检查 GitHub 正式版",
    "background": "更新超过 10 秒，继续在后台处理",
    "deferred": "当前不适合升级，保留更新到下次启动确认",
    "staged": "已预下载并校验，等待助手内确认",
    "cached": "已复用校验通过的更新",
    "declined": "用户选择稍后安装，保留更新到下次启动",
    "automatic": "已请求 Windows 更新并重新启动助手",
    "check": "手动检查 GitHub 正式版",
    "current": "当前版本无需更新",
    "found": "发现新版本",
    "download": "已确认下载",
    "verified": "安装包哈希与版本校验通过",
    "folder": "已打开安装包所在文件夹，等待手动安装",
    "browser": "已请求浏览器下载正式版安装程序",
    "cancel": "更新已取消",
    "busy": "对局或数据任务开始，更新已暂停",
    "failed": "更新失败，未执行安装",
    "schedule": "已确认退出并打开安装向导",
    "opened": "已请求 Windows 打开安装向导",
}


class UpdateError(RuntimeError):
    pass


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}", value):
        raise UpdateError("版本号格式异常。")
    parts = tuple(map(int, value.split(".")))
    if max(parts) > 65535:
        raise UpdateError("版本号超出 Windows 文件版本范围。")
    return parts


def _newer_stable(number):
    """Only this installation may be an RC. Downloads must be stable releases."""
    return version(number) + (0,) > windows_version(__version__)


def append_log(directory: Path, event: str, number: str = __version__):
    """Only internal event codes and validated release numbers enter the local log."""
    try:
        windows_version(number)
        path = Path(directory) / "update.log"
        if event not in EVENTS or path.is_symlink() or path.is_junction():
            return
        if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
            return
        with path.open("a", encoding="utf-8") as out:
            out.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  v{number}  {EVENTS[event]}\n")
    except (OSError, ValueError):
        pass  # A read-only log must not block a request or mask its result.


def read_update_log(directory: Path, limit: int = 100) -> list[str]:
    path = Path(directory) / "update.log"
    try:
        if limit <= 0 or path.is_symlink() or not path.is_file():
            return []
        with path.open("rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - 32000))
            lines = stream.read(32000).decode("utf-8", errors="replace").splitlines()
        return [line for line in lines if re.fullmatch(
            r"[0-9-]{10} [0-9:]{8}  v[0-9]{1,5}(?:\.[0-9]{1,5}){2}(?:-rc\.[1-9][0-9]{0,4})?  .+", line)
            and line.split("  ", 2)[-1] in EVENTS.values()][-limit:]
    except OSError:
        return []


def _source_config():
    """Read the optional, packaged mirror configuration without network access."""
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    path = root / "resources" / "update_source.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if (not isinstance(data, dict) or data.get("schema") != 1
            or data.get("enabled") is not True):
        return {}
    template = data.get("asset_url_template")
    if not isinstance(template, str) or template.count("{version}") != 1:
        return {}
    remainder = template.replace("{version}", "")
    # A format expression or a second placeholder must never become a URL.
    if "{" in remainder or "}" in remainder:
        return {}
    try:
        parsed = urllib.parse.urlsplit(template.replace("{version}", "0.0.0"))
    except ValueError:
        return {}
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment
            or not parsed.path.endswith("/" + SETUP)):
        return {}
    manifest = data.get("manifest_url", "")
    if manifest:
        try:
            parsed_manifest = urllib.parse.urlsplit(manifest)
        except ValueError:
            return {}
        if (parsed_manifest.scheme != "https" or not parsed_manifest.hostname
                or parsed_manifest.username or parsed_manifest.password
                or parsed_manifest.query or parsed_manifest.fragment
                or parsed_manifest.path.rstrip("/").split("/")[-1] != "latest.json"):
            return {}
    return {"template": template, "manifest": manifest}


def mirror_url(number):
    """Return the configured mirror URL, or an empty string when disabled."""
    try:
        version(number)
    except UpdateError:
        return ""
    config = _source_config()
    template = config.get("template")
    if not template:
        return ""
    return template.replace("{version}", number)


def mirror_manifest_url():
    """Return the fixed, packaged COS manifest URL when configured."""
    config = _source_config()
    value = config.get("manifest")
    if not value:
        return ""
    return value


@dataclass(frozen=True)
class Release:
    number: str
    size: int
    sha256: str
    notes: str = ""

    @property
    def url(self):
        version(self.number)
        return f"{HOME}/download/v{self.number}/{SETUP}"

    @property
    def newer(self):
        return _newer_stable(self.number)

    @property
    def download_url(self):
        """Use the configured domestic mirror when enabled, otherwise GitHub."""
        return mirror_url(self.number) or self.url


def parse_release(data):
    if (not isinstance(data, dict) or data.get("draft") is not False
            or data.get("prerelease") is not False or not isinstance(data.get("assets"), list)):
        raise UpdateError("没有可验证的 GitHub 正式版。")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise UpdateError("发布标签异常。")
    number = tag[1:]
    version(number)
    if data.get("html_url") != f"{HOME}/tag/{tag}":
        raise UpdateError("发布来源不匹配。")
    assets = [a for a in data["assets"] if isinstance(a, dict) and a.get("name") == SETUP]
    if len(assets) != 1 or assets[0].get("state") != "uploaded":
        raise UpdateError("正式版缺少唯一可用的安装程序。")
    item = assets[0]
    digest, size = item.get("digest"), item.get("size")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise UpdateError("GitHub 未提供有效的 SHA-256，已停止更新。")
    if type(size) is not int or not 0 < size <= MAX_SIZE:
        raise UpdateError("安装程序大小异常。")
    release = Release(number, size, digest[7:], str(data.get("body") or "")[:5000])
    if item.get("browser_download_url") != release.url:
        raise UpdateError("安装程序来源不匹配。")
    return release


def parse_mirror_manifest(data):
    """Validate the small manifest served from the packaged COS mirror."""
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise UpdateError("镜像版本信息格式异常。")
    number = data.get("version")
    filename = data.get("filename")
    size = data.get("size")
    digest = data.get("sha256")
    if filename != SETUP or not isinstance(number, str):
        raise UpdateError("镜像版本信息不完整。")
    version(number)
    if type(size) is not int or not 0 < size <= MAX_SIZE:
        raise UpdateError("镜像安装程序大小异常。")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise UpdateError("镜像未提供有效的 SHA-256。")
    expected = mirror_url(number)
    if not expected or data.get("download") != expected:
        raise UpdateError("镜像安装程序来源不匹配。")
    return Release(number, size, digest, str(data.get("notes") or "")[:5000])


def _trusted_asset_url(url):
    github_asset = re.fullmatch(
        re.escape(HOME) + r"/download/v[0-9]+(?:\.[0-9]+){2}/" + re.escape(SETUP), url)
    if github_asset:
        return True
    match = re.search(r"/v([0-9]+(?:\.[0-9]+){2})/" + re.escape(SETUP) + r"$", url)
    return bool(match and url == mirror_url(match.group(1)))


def _trusted_metadata_url(url):
    return url == API or (bool(mirror_manifest_url()) and url == mirror_manifest_url())


def _stream(url, *, metadata=False):
    """Do not forward credentials or follow arbitrary redirects."""
    allowed = _trusted_metadata_url(url) if metadata else _trusted_asset_url(url)
    if not allowed:
        raise UpdateError("更新地址不受信任。")
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({"User-Agent": "Haikesi/" + __version__, "Accept-Encoding": "identity"})
        for _ in range(4):
            session.cookies.clear()
            with session.get(url, stream=True, timeout=(6, 10), allow_redirects=False) as response:
                if response.status_code == 200:
                    yield from response.iter_content(128 * 1024)
                    return
                if not metadata and response.is_redirect:
                    url = response.headers["Location"]
                    target = urllib.parse.urlsplit(url)
                    if target.scheme == "https" and target.netloc in (
                            "release-assets.githubusercontent.com", "objects.githubusercontent.com"):
                        continue
                if response.status_code in (403, 429):
                    raise UpdateError("GitHub 暂时限制访问，请稍后重试。")
                raise UpdateError("无法从 GitHub 获取正式发布文件。")
        raise UpdateError("下载跳转次数过多。")


def check_latest(cancel=None):
    def read_json(url):
        raw = bytearray()
        deadline = time.monotonic() + 20
        for chunk in _stream(url, metadata=True):
            _abort(cancel)
            raw.extend(chunk)
            if len(raw) > 2_000_000 or time.monotonic() > deadline:
                raise UpdateError("发布信息过大或读取超时。")
        return json.loads(raw)

    # The COS manifest is small and domestic. It avoids GitHub API rate limits
    # during the normal startup check. The GitHub endpoint remains a fallback
    # for an unavailable or stale mirror configuration.
    mirror = mirror_manifest_url()
    if mirror:
        try:
            release = parse_mirror_manifest(read_json(mirror))
            if release.newer:
                return release
            return release
        except (ValueError, OSError, RecursionError, UpdateError, requests.RequestException):
            pass
    try:
        return parse_release(read_json(API))
    except (ValueError, OSError, RecursionError, UpdateError, requests.RequestException) as exc:
        raise UpdateError("无法获取版本信息，请检查网络后重试。") from exc


def integrity():
    return Win32Probe().process(os.getpid()).integrity


def safe_label(path):
    """Read only the mandatory integrity label. No label means Windows medium."""
    if os.name != "nt" or path.is_junction() or path.is_symlink():
        return False
    api = ctypes.WinDLL("advapi32")
    kernel = ctypes.WinDLL("kernel32")
    query = api.GetNamedSecurityInfoW
    query.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, *([ctypes.c_void_p] * 5))
    convert = api.ConvertSecurityDescriptorToStringSecurityDescriptorW
    convert.argtypes = (ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p, ctypes.c_void_p)
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    desc, text = ctypes.c_void_p(), ctypes.c_wchar_p()
    try:
        if query(str(path), 1, 0x10, None, None, None, None, ctypes.byref(desc)):
            return False
        if not convert(desc, 1, 0x10, ctypes.byref(text), None):
            return False
        label = text.value or ""
        return not re.search(r";;;(?:LW|UN|S-1-16-(?:0|4096))\)", label)
    finally:
        if text:
            kernel.LocalFree(text)
        if desc:
            kernel.LocalFree(desc)


def installed_dir():
    """Only the running, local Inno installation may opt into in-place upgrades."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable)
    app = exe.parent
    marker = app / "_uninstall" / "unins000.dat"
    try:
        if (exe.name.lower() != "haikesi.exe" or not re.fullmatch("[a-zA-Z]:", app.drive)
                or ctypes.WinDLL("kernel32").GetDriveTypeW(app.anchor) != 3
                or not marker.is_file() or not exe.is_file()
                or any(p.resolve(strict=True) != p or not safe_label(p)
                       for p in (app, exe, marker.parent, marker, app / "_internal"))
                or integrity() not in (0x2000, 0x3000)):
            return None
        return app
    except OSError:
        return None


def update_root(*, download_only=False):
    """Prefer the real app's update directory. Keep portable helper restrictions."""
    level = integrity()
    if level is None:
        raise UpdateError("无法确认助手的 Windows 权限级别，已停止安装。")
    if level < 0x2000:
        raise UpdateError(LOW_HINT)
    if level >= 0x3000 and not (download_only and level == 0x3000):
        raise UpdateError("请用普通用户权限重启助手后更新，无需管理员权限。")
    if app := installed_dir():
        root = app / "update"
        try:
            root.mkdir(exist_ok=True)
            if root.resolve(strict=True) != root or not safe_label(root):
                raise UpdateError("安装目录下的更新文件夹不安全。")
            with tempfile.TemporaryFile(dir=root):
                pass
            return root
        except OSError as exc:
            # Installed users must keep update files beside the application.
            # Falling back to LocalAppData made the download appear in an
            # unrelated C: path and prevented the in-app handoff from being
            # predictable.
            raise UpdateError("无法写入安装目录下的 update 文件夹。") from exc
    buf = ctypes.create_unicode_buffer(32768)
    if ctypes.WinDLL("shell32").SHGetFolderPathW(None, 28, None, 0, buf) != 0 or not buf.value:
        raise UpdateError("无法定位本机用户目录。")
    root = Path(buf.value)
    if (not re.fullmatch("[A-Za-z]:", root.drive) or root.resolve(strict=True) != root
            or ctypes.WinDLL("kernel32").GetDriveTypeW(root.anchor) != 3 or not safe_label(root)):
        raise UpdateError("无法确认本机用户目录的完整性级别。")
    for name in ("HaikesiPure", "updates"):
        root = root / name
        root.mkdir(exist_ok=True)
        if root.resolve() != root or root.is_junction() or root.is_symlink() or not safe_label(root):
            raise UpdateError("更新目录权限异常，请在普通用户目录重新安装。")
    return root


def _pe_versions(path):
    # Inno Setup can use an x86 bootstrap even for our x64 application.
    with path.open("rb") as stream:
        dos = stream.read(64)
        if len(dos) != 64 or dos[:2] != b"MZ":
            raise UpdateError("安装程序缺少 Windows 可执行文件头。")
        offset, = struct.unpack_from("<I", dos, 60)
        stream.seek(offset)
        header = stream.read(94)
    if offset < 64 or len(header) != 94 or header[:4] != b"PE\0\0":
        raise UpdateError("安装程序 PE 文件头异常。")
    machine, sections = struct.unpack_from("<HH", header, 4)
    size, flags, magic = struct.unpack_from("<HHH", header, 20)
    if ((machine, magic) not in {(0x14C, 0x10B), (0x8664, 0x20B)}
            or not 0 < sections <= 96 or size < 70 or flags & 0x2002 != 2
            or struct.unpack_from("<H", header, 92)[0] != 2):
        raise UpdateError("安装程序不是受支持的 Windows 图形程序。")
    api = ctypes.WinDLL("version")
    size = api.GetFileVersionInfoSizeW(str(path), None)
    if not 0 < size < 4_000_000:
        raise UpdateError("缺少安装程序版本信息。")
    data = ctypes.create_string_buffer(size)
    ptr, length = ctypes.c_void_p(), w.UINT()
    if (not api.GetFileVersionInfoW(str(path), 0, size, data)
            or not api.VerQueryValueW(data, "\\", ctypes.byref(ptr), ctypes.byref(length))
            or length.value < 52):
        raise UpdateError("安装程序版本信息无效。")
    fields = ctypes.cast(ptr, ctypes.POINTER(w.DWORD))
    if fields[0] != 0xFEEF04BD or fields[9] != 1:
        raise UpdateError("安装程序版本信息损坏。")
    versions = [(fields[i] >> 16, fields[i] & 65535, fields[i+1] >> 16, fields[i+1] & 65535)
                for i in (2, 4)]
    if (not api.VerQueryValueW(data, r"\VarFileInfo\Translation", ctypes.byref(ptr), ctypes.byref(length))
            or length.value < 4):
        raise UpdateError("缺少安装程序产品信息。")
    language = ctypes.cast(ptr, ctypes.POINTER(w.WORD))
    base = f"\\StringFileInfo\\{language[0]:04x}{language[1]:04x}\\"
    for key, expected in (("ProductName", "海克斯助手 · 纯净版"), ("CompanyName", "SCP24317628"),
                          ("FileDescription", "海克斯助手 · 纯净版 安装程序")):
        if (not api.VerQueryValueW(data, base + key, ctypes.byref(ptr), ctypes.byref(length))
                or not 0 < length.value <= 512
                or ctypes.wstring_at(ptr, length.value).rstrip("\0 ") != expected):
            raise UpdateError("安装程序产品信息与正式版不匹配。")
    return versions


def verify_download(path, release):
    if not release.newer:
        raise UpdateError("不支持重复安装或降级。")
    if (path.is_symlink() or not path.is_file() or not safe_label(path)
            or not 0 < release.size <= MAX_SIZE or path.stat().st_nlink != 1
            or path.stat().st_size != release.size):
        raise UpdateError("安装包权限、类型或大小异常。")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != release.sha256:
            raise UpdateError("SHA-256 校验失败，请重新下载。")
    if _pe_versions(path) != [version(release.number) + (0,)] * 2:
        raise UpdateError("安装包的文件版本或产品版本与发布标签不一致。")


def _abort(cancel):
    if cancel is not None and cancel.is_set():
        raise UpdateError("下载已取消，未执行安装。")


def discard_download(path):
    """Discard only the current unlaunched setup, never earlier user files."""
    try:
        if (path.name != SETUP or not FOLDER.fullmatch(path.parent.name)
                or path.parent.parent != update_root(download_only=True) or path.resolve() != path
                or path.is_symlink() or path.parent.is_junction() or path.stat().st_nlink != 1):
            return
        path.unlink()
        path.parent.rmdir()
    except (OSError, UpdateError):
        pass


def download(release, cancel, progress):
    _abort(cancel)
    if not release.newer:
        raise UpdateError("当前版本无需升级。")
    if (type(release.size) is not int or not 0 < release.size <= MAX_SIZE
            or not re.fullmatch("[0-9a-f]{64}", release.sha256)):
        raise UpdateError("安装包大小或摘要异常。")
    root = update_root(download_only=True)
    if shutil.disk_usage(root).free < release.size * 4:
        raise UpdateError("用户目录剩余空间不足，请先释放磁盘空间。")
    folder = Path(tempfile.mkdtemp(prefix="setup-", dir=root))
    target = folder / SETUP
    partial = folder / "download.part"
    # _stream bounds idle reads. A slow but active transfer can take well
    # over five minutes, so bound it by the verified size, not elapsed time.
    total = 0
    try:
        if folder.resolve() != folder or not safe_label(folder):
            raise UpdateError("下载目录权限异常。")
        sources = [release.download_url]
        if release.download_url != release.url:
            sources.append(release.url)
        last_error = None
        for source in sources:
            total = 0
            try:
                with partial.open("wb") as out:
                    for block in _stream(source):
                        _abort(cancel)
                        total += len(block)
                        if total > release.size:
                            raise UpdateError("安装程序大小异常。")
                        out.write(block)
                        progress(total, release.size)
                verify_download(partial, release)
                last_error = None
                break
            except (OSError, ValueError, UpdateError, requests.RequestException) as exc:
                last_error = exc
                partial.unlink(missing_ok=True)
                _abort(cancel)
        if last_error is not None:
            raise last_error
        _abort(cancel)
        # Keep Windows' internet-origin checks for the interactive installer.
        if os.name == "nt":
            Path(str(partial) + ":Zone.Identifier").write_bytes(b"[ZoneTransfer]\r\nZoneId=3\r\n")
        _abort(cancel)
        partial.rename(target)
        return target
    except (OSError, ValueError) as exc:
        raise UpdateError("下载或保存失败，请检查网络、磁盘空间和用户目录权限。") from exc
    finally:
        try:
            partial.unlink(missing_ok=True)
            if not target.exists():
                folder.rmdir()
        except OSError:
            pass


def cached_setup(release, cancel):
    """Resume a deferred *complete* setup only after fresh GitHub verification."""
    root = update_root(download_only=True)
    for folder in root.glob("setup-????????"):
        _abort(cancel)
        path = folder / SETUP
        try:
            if (FOLDER.fullmatch(folder.name) and folder.resolve(strict=True) == folder
                    and safe_label(folder) and set(folder.iterdir()) == {path}
                    and path.resolve(strict=True) == path
                    and path.stat().st_size == release.size):
                verify_download(path, release)
                _abort(cancel)
                return path
        except (UpdateError, OSError):
            _abort(cancel)
    return None


def launch_upgrade(path, release, minimized):
    """Called by the running installation only, after releasing the app mutex."""
    app = installed_dir()
    if (not app or path.name != SETUP or not FOLDER.fullmatch(path.parent.name)
            or path.parent.parent != update_root(download_only=True)
            or path.resolve(strict=True) != path or not safe_label(path.parent)
            or set(path.parent.iterdir()) != {path}):
        raise UpdateError("安装位置或更新目录不匹配。")
    with _read_lock(path):
        verify_download(path, release)
        if _game_running():
            raise UpdateError("对局已开始，暂缓安装。")
        # Keep Inno's self-extraction and rollback files on the installation
        # drive.  The previous process-wide TEMP location could resolve to a
        # restricted C: profile directory and leave an is-*.tmp failure.
        temp_root = _installer_temp(update_root(download_only=True))
        # Let the Windows shell enforce its normal origin and consent checks.
        args = ["/SILENT", "/NORESTART", "/SP-", f"/DIR={app}", f"/HAIKESIUPDATE={os.getpid()}"]
        if minimized:
            args.append("/HAIKESIMIN=1")
        with _installer_environment(temp_root):
            os.startfile(str(path), "open", arguments=subprocess.list2cmdline(args), cwd=str(app))


def manual_install_folder(path, release):
    """Revalidate the exact download before revealing its folder. Never execute the file."""
    if (integrity() != 0x3000 or path.name != SETUP or not FOLDER.fullmatch(path.parent.name)
            or path.parent.parent != update_root(download_only=True) or path.resolve() != path
            or path.parent.is_junction() or path.parent.is_symlink() or not safe_label(path.parent)):
        raise UpdateError("无法确认安装包目录，请重新下载。")
    verify_download(path, release)
    return path.parent


def schedule_install(path, release):
    if not getattr(sys, "frozen", False) or os.name != "nt":
        raise UpdateError("仅打包后的 Windows 助手可以启动安装向导。")
    if (path.parent.parent != update_root() or path.name != SETUP or not path.is_file()
            or not FOLDER.fullmatch(path.parent.name) or not safe_label(path.parent)
            or path.resolve() != path or not release.newer):
        raise UpdateError("更新目录或版本不匹配。")
    # The child receives a short-lived request over an anonymous pipe. No paths,
    # URLs, action arguments or credentials from the CLI are accepted.
    payload = json.dumps([os.getpid(), path.parent.name, release.number, release.sha256]).encode()
    proc = subprocess.Popen([sys.executable, "--install-update"], stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)
    with proc.stdin:
        proc.stdin.write(payload)


def _installer_temp(root):
    """Create a private, same-drive temp directory for the setup process."""
    root = Path(root)
    temp = root / "installer-temp"
    temp.mkdir(exist_ok=True)
    if (temp.resolve(strict=True) != temp or temp.is_symlink()
            or temp.is_junction() or not safe_label(temp)):
        raise UpdateError("安装临时目录不安全。")
    try:
        with tempfile.TemporaryFile(dir=temp):
            pass
    except OSError as exc:
        raise UpdateError("无法创建安装临时目录。") from exc
    return temp


@contextmanager
def _installer_environment(temp):
    """Temporarily direct the installer's TEMP/TMP to the app update folder."""
    previous = {key: os.environ.get(key) for key in ("TEMP", "TMP")}
    value = str(Path(temp))
    try:
        os.environ["TEMP"] = value
        os.environ["TMP"] = value
        yield
    finally:
        for key, old in previous.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


def _game_running():
    from .vision.window import find_game_window
    return bool(find_game_window())


@contextmanager
def _read_lock(path):
    """Keep the checked file immutable until Windows has opened it for execution."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p,
                                   w.DWORD, w.DWORD, w.HANDLE)
    kernel.CreateFileW.restype = w.HANDLE
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    handle = kernel.CreateFileW(str(path), 0x80000000, 1, None, 3, 0, None)
    if handle == w.HANDLE(-1).value:
        raise UpdateError("安装程序被占用，已停止更新。")
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def _install(request):
    import psutil
    try:
        pid, folder, number, digest = json.loads(request)
    except (TypeError, ValueError) as exc:
        raise UpdateError("更新请求无效。") from exc
    if (type(pid) is not int or pid != os.getppid() or not isinstance(folder, str)
            or not FOLDER.fullmatch(folder) or not isinstance(digest, str)
            or not re.fullmatch("[a-f0-9]{64}", digest) or not _newer_stable(number)):
        raise UpdateError("更新请求无效。")
    path = update_root() / folder / SETUP
    if (path.parent.is_junction() or path.resolve() != path
            or not safe_label(path.parent) or not path.is_file()):
        raise UpdateError("安装程序路径无效。")
    if psutil.pid_exists(pid):
        parent = psutil.Process(pid)
        if Path(parent.exe()).resolve() != Path(sys.executable).resolve():
            raise UpdateError("更新请求来源异常。")
        parent.wait(timeout=60)
    if _game_running():
        raise UpdateError("对局已开始，请在对局后重试。")
    release = check_latest()
    if release.number != number or release.sha256 != digest:
        raise UpdateError("GitHub 正式版已变更，请重新检查。")
    with _read_lock(path):
        verify_download(path, release)
        if _game_running():
            raise UpdateError("对局已开始，已取消安装。")
        temp_root = _installer_temp(update_root(download_only=True))
        with _installer_environment(temp_root):
            os.startfile(str(path), "open", cwd=str(path.parent))
    append_log(path.parents[2], "opened", number)


def install_after_exit():
    """Only the frozen, GUI-less helper uses this branch. Never changes ACLs."""
    if not getattr(sys, "frozen", False) or os.name != "nt":
        return 1
    try:
        # PyInstaller windowed builds set sys.stdin to None.
        import msvcrt
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetStdHandle.restype = w.HANDLE
        handle = kernel.GetStdHandle(-10)
        if not handle or kernel.GetFileType(w.HANDLE(handle)) != 3:
            return 1
        with os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb") as source:
            _install(source.read(512))
        return 0
    except Exception as exc:
        message = str(exc) if isinstance(exc, UpdateError) else "未能启动安装程序。请重新打开助手并检查更新。"
        ctypes.WinDLL("user32").MessageBoxW(None, message, "海克斯助手 · 更新暂停", 0x30)
        return 1
