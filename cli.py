"""腾讯频道官方 CLI（tencent-channel-cli）的调用封装。

插件不再直连开放平台接口，而是调用腾讯频道官方 skill 自带的命令行工具：
所有命令统一 `tencent-channel-cli <domain> <action> --json`，返回 JSON。

官方地址：https://connect.qq.com/skills/tencent-channel-community.zip
安装：`npm install -g tencent-channel-cli`（最低版本 1.0.6）
登录：`tencent-channel-cli login --json` → 扫码 → `login poll-token --json`
"""

# --------------------------------------------------------------------------- #
# 版权所有 © 2026 简单么么熊，保留一切权利。
# 禁止商业使用、售卖、打包收费；禁止分发修改版、改编版或编译后的衍生版本；
# 未经作者许可不得将改动后的版本对外发布（个人自用修改不受限制）。
# --------------------------------------------------------------------------- #

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT = 60
MIN_VERSION = "1.0.6"

# 常见安装位置：优先用 exe / .cmd，避开 .ps1（Windows 默认执行策略会卡住无交互进程）
PATH_CANDIDATES = (
    "~/qqcli/node_modules/tencent-channel-cli-win32-x64/bin/tencent-channel-cli.exe",
    "~/qqcli/node_modules/.bin/tencent-channel-cli.cmd",
    "%APPDATA%/npm/node_modules/tencent-channel-cli-win32-x64/bin/tencent-channel-cli.exe",
    "%LOCALAPPDATA%/npm/node_modules/tencent-channel-cli-win32-x64/bin/tencent-channel-cli.exe",
    "%APPDATA%/npm/tencent-channel-cli.cmd",
    "%LOCALAPPDATA%/npm/tencent-channel-cli.cmd",
    "~/.npm-global/lib/node_modules/tencent-channel-cli-win32-x64/bin/tencent-channel-cli",
    "~/.npm-global/bin/tencent-channel-cli",
    "/usr/local/bin/tencent-channel-cli",
    "/opt/homebrew/bin/tencent-channel-cli",
)

NPM_PACKAGE = "tencent-channel-cli"
NPM_REGISTRY = "https://registry.npmjs.org"
# 没有 npm 时直接落包到这里（和手动 npm install 的目录一致）
INSTALL_ROOT = Path.home() / "qqcli"


def _platform_package() -> str:
    """把当前系统映射成官方的平台子包名，例如 tencent-channel-cli-win32-x64。"""
    import platform as _pf
    import sys as _sys

    if _sys.platform.startswith("win"):
        os_key = "win32"
    elif _sys.platform == "darwin":
        os_key = "darwin"
    else:
        os_key = "linux"
    machine = (_pf.machine() or "").lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    return f"{NPM_PACKAGE}-{os_key}-{arch}"

RET_HINTS = {
    8011: "还没登录腾讯频道，先发「频道登录」扫码授权",
    153: "接口触发频率限制，稍等一分钟再试",
    20047: "这个频道需要先加入才能浏览",
    20006: "这个频道没开放访客互动，先加入频道再评论",
    130000: "搜索只能搜已加入的频道，先加入再搜",
}


class CLIError(Exception):
    """一次 CLI 调用失败。ret_code 是接口返回的错误码（如果有）。"""

    def __init__(
        self,
        message: str,
        ret_code: int | str | None = None,
        command: str = "",
        raw: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.ret_code = ret_code
        self.command = command
        self.raw = raw

    def __str__(self) -> str:
        if self.ret_code not in (None, "", 0, "0"):
            return f"{self.message}（retCode={self.ret_code}）"
        return self.message


def _expand(path: str) -> str:
    text = (path or "").strip().strip('"')
    if not text:
        return ""
    text = os.path.expandvars(os.path.expanduser(text))
    return text


def resolve_cli_path(configured: str = "") -> str:
    """找一个能直接执行的 CLI 路径，找不到返回空串。"""
    candidates: list[str] = []
    if configured:
        candidates.append(_expand(configured))
    for item in PATH_CANDIDATES:
        candidates.append(_expand(item))
    for cand in candidates:
        if cand and Path(cand).is_file():
            return cand
    found = shutil.which("tencent-channel-cli")
    return found or ""


def find_npm() -> str:
    """找一个可用的 npm。"""
    for name in ("npm.cmd", "npm.exe", "npm"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def _http_json(url: str, timeout: int = 30) -> dict:
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "astrbot-plugin-qq-channel"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _install_from_registry() -> tuple[bool, str]:
    """没有 npm 时的兜底：直接从 npm registry 下载平台包解压出 exe。

    官方 CLI 是打包好的单文件可执行程序，所以不需要 Node 运行时也能跑。
    """
    import io
    import platform as _pf
    import tarfile
    import urllib.request

    pkg = _platform_package()
    try:
        meta = _http_json(f"{NPM_REGISTRY}/{NPM_PACKAGE}/latest")
        version = str(meta.get("version") or "")
        # 平台包版本一般与主包一致；拿不到就退回主包版本
        try:
            sub = _http_json(f"{NPM_REGISTRY}/{pkg}/latest")
            url = str(((sub.get("dist") or {}).get("tarball")) or "")
            version = str(sub.get("version") or version)
        except Exception:  # noqa: BLE001 - 主包 metadata 里也可能给出 tarball
            url = ""
        if not url:
            opt = (meta.get("optionalDependencies") or {})
            dep_ver = str(opt.get(pkg) or version)
            sub = _http_json(f"{NPM_REGISTRY}/{pkg}/{dep_ver}")
            url = str(((sub.get("dist") or {}).get("tarball")) or "")
        if not url:
            return False, f"在 npm registry 上没找到适配当前系统的包 {pkg}"
        req = urllib.request.Request(url, headers={"User-Agent": "astrbot-plugin-qq-channel"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            blob = resp.read()
        target = INSTALL_ROOT / "node_modules" / pkg
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            ex_kwargs = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            for member in tar.getmembers():
                # npm 包的顶层目录统一是 package/，解到目标目录里要去掉
                if not member.name.startswith("package/"):
                    continue
                member.name = member.name[len("package/") :]
                if not member.name:
                    continue
                tar.extract(member, target, **ex_kwargs)
        exe = resolve_cli_path()
        if exe:
            return True, f"CLI 已自动安装：{exe}（v{version}）"
        return False, f"已下载 {pkg}@{version}，但没找到可执行文件（{target}）"
    except Exception as e:  # noqa: BLE001 - 网络/权限问题都要给用户可读提示
        return (
            False,
            f"自动安装 CLI 失败：{e}。可以手动装 Node.js 后重载插件，或执行 "
            f"npm install -g {NPM_PACKAGE}",
        )


async def install_cli(timeout: int = 600, force: bool = False) -> tuple[bool, str]:
    """确保 tencent-channel-cli 可用：优先复用现成安装，其次 npm，最后直连下载。

    force=True 时忽略「已存在」直接重装/升级（面板的「检查更新」用）。
    """
    existed = resolve_cli_path()
    if existed and not force:
        return True, f"CLI 已存在：{existed}"

    npm = find_npm()
    npm_note = ""
    if npm:
        cmd = f'"{npm}" install -g {NPM_PACKAGE}'
        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
                text = (out_b or b"").decode("utf-8", errors="replace").strip()
                resolved = resolve_cli_path()
                if proc.returncode == 0 and resolved:
                    return True, f"CLI 已自动安装：{resolved}"
                npm_note = (text[-300:] if text else f"npm 退出码 {proc.returncode}")
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                npm_note = f"npm 安装超时（{timeout} 秒）"
        except OSError as e:
            npm_note = f"npm 启动失败：{e}"

    # 没有 npm（或者 npm 装失败）就走直连下载：官方 CLI 是单文件程序，不需要 Node
    ok, detail = await asyncio.to_thread(_install_from_registry)
    if ok:
        return True, detail
    if npm_note:
        return False, f"{detail}（npm 那一步也没成功：{npm_note}）"
    return False, detail


def _ver_tuple(text: str) -> tuple:
    """把 1.0.10 这种版本号变成可比较的元组，非法字符直接忽略。"""
    parts: list[int] = []
    for piece in str(text or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts or [0])


async def latest_cli_version(timeout: int = 20) -> str:
    """查 npm registry 上的最新版本号，查不到返回空串。"""

    def _get() -> str:
        meta = _http_json(f"{NPM_REGISTRY}/{NPM_PACKAGE}/latest", timeout=timeout)
        return str(meta.get("version") or "").strip()

    return await asyncio.to_thread(_get)


async def current_cli_version() -> str:
    """跑一次 CLI 拿本地版本号，跑不起来返回空串。"""
    try:
        info = await QQChannelCLI(timeout=30).probe()
        return str(info.get("version") or "").strip()
    except Exception:  # noqa: BLE001 - 没装/跑不起来都算拿不到版本
        return ""


async def check_cli_update(timeout: int = 600) -> tuple[str, str, str, str]:
    """检查并（必要时）升级 CLI。

    返回 (state, current, latest, detail)，state 取值：
    - `latest`：已是最新
    - `updated`：升级成功（latest 位置给升级后的版本号）
    - `failed`：检查或更新失败，detail 里写原因
    """
    current = await current_cli_version()
    try:
        latest = await latest_cli_version()
    except Exception as e:  # noqa: BLE001 - 网络问题要让用户看到原因
        return "failed", current, "", f"检查更新失败：{e}"
    if not latest:
        return "failed", current, "", "检查更新失败：拿不到最新版本号"
    if current and _ver_tuple(current) >= _ver_tuple(latest):
        return "latest", current, latest, ""
    ok, detail = await install_cli(timeout=timeout, force=True)
    if not ok:
        return "failed", current, latest, detail
    fresh = await current_cli_version()
    if fresh and _ver_tuple(fresh) >= _ver_tuple(latest):
        return "updated", current, fresh, detail
    return "failed", current, latest, f"{detail}，但版本仍是 {fresh or '未知'}"


def _pick(data: dict, *keys: str, default: Any = "") -> Any:
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    return default


class QQChannelCLI:
    """薄封装：只管拼命令、跑进程、解析 JSON、翻译错误。"""

    def __init__(self, cli_path: str = "", timeout: int = DEFAULT_TIMEOUT) -> None:
        self.configured_path = (cli_path or "").strip()
        try:
            self.timeout = max(15, int(timeout or DEFAULT_TIMEOUT))
        except (TypeError, ValueError):
            self.timeout = DEFAULT_TIMEOUT
        self.version = ""
        self._lock = asyncio.Lock()

    # ---------- 基础 ----------
    @property
    def path(self) -> str:
        return resolve_cli_path(self.configured_path)

    @property
    def available(self) -> bool:
        return bool(self.path)

    async def run(self, *args: Any, timeout: int | None = None, retry: bool = True) -> Any:
        exe = self.path
        if not exe:
            raise CLIError(
                "没找到 tencent-channel-cli。先装：npm install -g tencent-channel-cli"
                "（或在插件配置里填 CLI 的完整路径）"
            )
        argv = [exe] + [str(a) for a in args] + ["--json"]
        # Windows 下 .cmd/.bat 不能直接 CreateProcess，得经 cmd /c
        launch = list(argv)
        if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
            launch = ["cmd", "/c"] + launch
        command = " ".join(str(a) for a in args)
        limit = timeout or self.timeout
        async with self._lock:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *launch,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError as e:
                raise CLIError(f"CLI 启动失败：{e}", command=command) from e
            except OSError as e:
                raise CLIError(f"CLI 启动失败：{e}", command=command) from e
            try:
                out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=limit)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                raise CLIError(f"命令超时（{limit} 秒）：{command}", command=command) from None
        stdout = (out_b or b"").decode("utf-8", errors="replace").strip()
        stderr = (err_b or b"").decode("utf-8", errors="replace").strip()
        payload = self._parse(stdout)
        if not payload and stderr:
            payload = self._parse(stderr)
        text = (payload.get("_text") if isinstance(payload, dict) else "") or ""
        joined = " ".join([stdout, stderr, str(text)])

        ret_code = None
        if isinstance(payload, dict):
            ret_code = payload.get("retCode", payload.get("ret_code"))
            if ret_code in (0, "0", None):
                ret_code = None
        if ret_code is None:
            for key, hint in RET_HINTS.items():
                if f"retCode" in joined and str(key) in joined:
                    ret_code = key
                    break

        # 限流：官方要求不报错、等 70 秒重试一次
        if retry and (ret_code == 153 or "频率上限" in joined or "频率限制" in joined):
            await asyncio.sleep(70)
            return await self.run(*args, timeout=timeout, retry=False)

        failed = False
        message = ""
        if isinstance(payload, dict):
            if payload.get("success") is False:
                failed = True
                err = payload.get("error")
                if isinstance(err, dict):
                    message = str(err.get("message") or err.get("type") or "")
                else:
                    message = str(err or payload.get("message") or "")
            if ret_code:
                failed = True
        if not stdout and not stderr:
            failed = True
            message = message or "CLI 没有返回任何内容"

        if failed:
            hint = RET_HINTS.get(ret_code) if isinstance(ret_code, int) else None
            if hint is None and ret_code is not None:
                try:
                    hint = RET_HINTS.get(int(ret_code))
                except (TypeError, ValueError):
                    hint = None
            body = hint or message or "命令执行失败"
            if hint and message and message != hint:
                body = f"{hint}（{message}）"
            raise CLIError(body, ret_code=ret_code, command=command, raw=joined[:800])

        if not isinstance(payload, dict):
            return payload
        if "data" in payload:
            return payload["data"]
        return {k: v for k, v in payload.items() if k != "_text"}

    @staticmethod
    def _parse(text: str) -> dict:
        raw = (text or "").strip()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {"data": data}
        except json.JSONDecodeError:
            pass
        for line in reversed(raw.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    data = json.loads(line)
                    if isinstance(data, dict):
                        return data
                except json.JSONDecodeError:
                    continue
        return {"_text": raw}

    # ---------- 环境 / 登录 ----------
    async def probe(self) -> dict:
        """读版本号（顺带判断能不能跑起来）。"""
        data = await self.run("version", timeout=30)
        if isinstance(data, dict):
            self.version = str(_pick(data, "version", default=""))
        elif isinstance(data, str):
            self.version = data.strip()
        return {"version": self.version, "path": self.path}

    async def doctor(self) -> Any:
        return await self.run("doctor", timeout=60)

    async def login_status(self) -> bool:
        try:
            await self.run("login", "status", timeout=30)
            return True
        except CLIError as e:
            if e.ret_code == 8011 or "未登录" in str(e):
                return False
            raise

    async def login_start(self, qrcode_path: str = "", force: bool = False) -> dict:
        """生成登录二维码。force=True 时带 --yes，已登录也会重新发码。"""
        args: list[Any] = ["login"]
        if qrcode_path:
            args += ["--qrcode-path", qrcode_path]
        if force:
            args.append("--yes")
        data = await self.run(*args, timeout=45)
        return data if isinstance(data, dict) else {"raw": data}

    async def login_poll(self, timeout: int = 20) -> dict:
        """poll-token 会一直阻塞到扫码成功或过期，所以只等一小会儿。"""
        data = await self.run("login", "poll-token", timeout=timeout)
        return data if isinstance(data, dict) else {"raw": data}

    # ---------- 频道 / 版块 ----------
    async def my_guilds(self) -> list[dict]:
        """我创建 + 我加入的频道，合并去重（官方返回是两组列表）。"""
        data = await self.run("manage", "get-my-join-guild-info")
        items: list[dict] = []
        if isinstance(data, dict):
            for key in ("created_guilds", "joined_guilds", "guilds", "list", "items"):
                value = data.get(key)
                if isinstance(value, list):
                    items += [x for x in value if isinstance(x, dict)]
        elif isinstance(data, list):
            items = [x for x in data if isinstance(x, dict)]
        seen: set[str] = set()
        out: list[dict] = []
        for item in items:
            gid = str(_pick(item, "guild_id", "id", default=""))
            if gid and gid not in seen:
                seen.add(gid)
                out.append(item)
        return out

    async def guild_info(self, guild_id: str) -> dict:
        try:
            data = await self.run("manage", "get-guild-info", "--guild-id", guild_id)
            if isinstance(data, dict) and data:
                return data
        except CLIError:
            pass
        for guild in await self.my_guilds():
            if str(_pick(guild, "guild_id", "id", default="")) == str(guild_id):
                return guild
        return {}

    async def channels(self, guild_id: str) -> list[dict]:
        data = await self.run("manage", "get-guild-channel-list", "--guild-id", guild_id)
        return self._as_list(data, "channels", "list", "items")

    @staticmethod
    def _as_list(data: Any, *keys: str) -> list[dict]:
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if isinstance(data, dict):
            for key in keys:
                value = data.get(key)
                if isinstance(value, list):
                    return [x for x in value if isinstance(x, dict)]
            for value in data.values():
                if isinstance(value, list) and value and isinstance(value[0], dict):
                    return [x for x in value if isinstance(x, dict)]
        return []

    # ---------- 帖子 ----------
    async def publish(
        self,
        guild_id: str,
        channel_id: str,
        content: str,
        title: str = "",
        images: list[str] | None = None,
        topics: list[str] | None = None,
    ) -> dict:
        """发帖。有标题 → 长贴走 Markdown；没标题 → 短贴走纯文本。"""
        args: list[Any] = [
            "feed",
            "publish-feed",
            "--guild-id",
            guild_id,
            "--channel-id",
            channel_id,
        ]
        if title:
            args += ["--title", title, "--feed-type", "2", "--markdown-content", content]
        else:
            args += ["--content", content]
        for path in images or []:
            args += ["--image", path]
        for topic in topics or []:
            args += ["--topic-name", topic]
        data = await self.run(*args, timeout=max(self.timeout, 90))
        return data if isinstance(data, dict) else {"raw": data}

    async def feeds(
        self,
        guild_id: str,
        channel_id: str = "",
        get_type: int = 2,
        count: int = 10,
        attach_info: str = "",
    ) -> dict:
        """读一页帖子。attach_info 传上一页返回的翻页令牌，空串表示从第一页开始。

        返回 {"items": [...], "next": 下一页令牌或空串, "has_more": bool}。
        官方对 count 只做参考，实际可能多返回一条。
        """
        if channel_id:
            args: list[Any] = [
                "feed",
                "get-channel-timeline-feeds",
                "--guild-id",
                guild_id,
                "--channel-id",
                channel_id,
                "--count",
                max(1, min(50, count)),
            ]
        else:
            args = [
                "feed",
                "get-guild-feeds",
                "--guild-id",
                guild_id,
                "--get-type",
                get_type,
                "--count",
                max(1, min(50, count)),
            ]
        if attach_info:
            args += ["--feed-attach-info", attach_info]
        data = await self.run(*args)
        rows = self._as_list(data, "feeds", "feed_list", "list", "items")
        token = str(_pick(data, "feed_attach_info", "feedAttachInfo", default="") or "")
        more = bool(_pick(data, "has_more", "hasMore", default=False))
        return {"items": rows, "next": token, "has_more": more}

    async def feed_detail(self, feed_id: str, guild_id: str = "", channel_id: str = "") -> dict:
        args: list[Any] = ["feed", "get-feed-detail", "--feed-id", feed_id]
        if guild_id:
            args += ["--guild-id", guild_id]
        if channel_id:
            args += ["--channel-id", channel_id]
        data = await self.run(*args)
        return data if isinstance(data, dict) else {}

    async def delete_feed(
        self,
        feed_id: str,
        guild_id: str,
        channel_id: str,
        create_time: str,
    ) -> dict:
        data = await self.run(
            "feed",
            "del-feed",
            "--feed-id",
            feed_id,
            "--guild-id",
            guild_id,
            "--channel-id",
            channel_id,
            "--create-time",
            str(create_time),
            "--yes",
        )
        return data if isinstance(data, dict) else {}

    async def like_feed(
        self,
        feed_id: str,
        guild_id: str = "",
        channel_id: str = "",
        action: int = 1,
    ) -> dict:
        args: list[Any] = ["feed", "do-feed-prefer", "--feed-id", feed_id, "--action", action]
        if guild_id:
            args += ["--guild-id", guild_id]
        if channel_id:
            args += ["--channel-id", channel_id]
        data = await self.run(*args)
        return data if isinstance(data, dict) else {}

    async def comment(self, feed_id: str, feed_create_time: str, content: str) -> dict:
        data = await self.run(
            "feed",
            "do-comment",
            "--feed-id",
            feed_id,
            "--feed-create-time",
            str(feed_create_time),
            "--content",
            content,
        )
        return data if isinstance(data, dict) else {}

    # ---------- 成员 ----------
    async def search_member(self, guild_id: str, keyword: str) -> list[dict]:
        data = await self.run(
            "manage", "guild-member-search", "--guild-id", guild_id, "--keyword", keyword
        )
        return self._as_list(data, "members", "list", "items")

    async def member_list(self, guild_id: str) -> list[dict]:
        data = await self.run("manage", "get-guild-member-list", "--guild-id", guild_id)
        return self._as_list(data, "members", "list", "items")

    async def mute_member(self, guild_id: str, tiny_id: str, seconds: int) -> dict:
        """seconds > 0 禁言到从现在起这么久；0 = 立即解禁。"""
        until = "0" if seconds <= 0 else str(int(time.time() + max(60, seconds)))
        data = await self.run(
            "manage",
            "modify-member-shut-up",
            "--guild-id",
            guild_id,
            "--tiny-id",
            tiny_id,
            "--time-stamp",
            until,
            "--yes",
        )
        return data if isinstance(data, dict) else {}

    async def kick_member(self, guild_id: str, tiny_id: str) -> dict:
        data = await self.run(
            "manage",
            "kick-guild-member",
            "--guild-id",
            guild_id,
            "--tiny-id",
            tiny_id,
            "--yes",
        )
        return data if isinstance(data, dict) else {}


def extract_share_url(data: Any) -> str:
    """从 CLI 返回里挖出帖子分享短链。"""
    if not isinstance(data, dict):
        return ""
    for key in ("share_url", "shareUrl", "url", "short_url", "feed_url"):
        value = data.get(key)
        if isinstance(value, str) and value.startswith("http"):
            return value
    for value in data.values():
        if isinstance(value, dict):
            found = extract_share_url(value)
            if found:
                return found
    return ""


def feed_fields(item: dict) -> dict:
    """把帖子对象里各版本可能出现的字段名归一化。"""
    info = item.get("feed_info") if isinstance(item.get("feed_info"), dict) else item
    if isinstance(item.get("feed"), dict):
        info = item["feed"]
    return {
        "id": str(_pick(info, "feed_id", "feedId", "id", default="")),
        "title": str(_pick(info, "title", default="")),
        "content": str(_pick(info, "content", "content_snippet", "summary", default="")),
        "create_time": str(_pick(info, "create_time_raw", "createTimeRaw", "create_time", default="")),
        "create_text": str(_pick(info, "create_time", "createTime", default="")),
        "author": str(_pick(info, "author", "author_name", "nick", default="")),
        "comments": _pick(info, "comment_count", "comments", default=0),
        "likes": _pick(info, "prefer_count", "like_count", "likes", default=0),
        "share_url": str(_pick(info, "share_url", "shareUrl", default="")),
        "channel_name": str(_pick(info, "channel_name", "channelName", default="")),
    }