"""腾讯频道管家 —— 用机器人管理 QQ 腾讯频道（频道/Guild）社区。

执行层是腾讯频道官方 CLI（tencent-channel-cli，也就是官方 skill
tencent-channel-community 自带的命令行工具）：
机器人发指令 → 插件拼 CLI 命令 → CLI 用你扫码授权的账号身份去发帖、评论、
点赞、禁言、踢人，并支持定时发帖与 AI 写帖。

版本状态：1.0.4 公测版。命令与返回字段仍在跟随官方 CLI 微调，
遇到问题请把报错原文贴到反馈群。
"""

# --------------------------------------------------------------------------- #
# 版权声明 / Copyright Notice
# 版权所有 © 2026 简单么么熊，保留一切权利。
# 本插件及其全部源码、文档、图标与配套素材的一切权利归作者 简单么么熊 所有。
# 禁止商业使用、售卖、打包收费；
# 禁止分发修改版、改编版或编译后的衍生版本（含反编译、二次打包与换名发布）；
# 未经作者许可，不得将改动后的版本对外发布，个人自用修改不受限制；
# 转载请保留本声明与作者署名。
# 商用、二次开发或集成分发请先取得授权（QQ：1023286457）。
# --------------------------------------------------------------------------- #

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools, register

try:
    # 让指令后面的整段文字都当参数收下，多词内容不会被拆散
    from astrbot.core.star.filter.command import GreedyStr
except Exception:  # pragma: no cover - 老版本没有这个类型
    GreedyStr = str

try:
    from astrbot.api.web import request as web_request
except Exception:  # pragma: no cover - 老版本没有 web 模块
    web_request = None

try:
    from .cli import (
        CLIError,
        QQChannelCLI,
        check_cli_update,
        extract_share_url,
        feed_fields,
        install_cli,
    )
except ImportError:  # pragma: no cover - 兼容单文件加载
    from cli import (
        CLIError,
        QQChannelCLI,
        check_cli_update,
        extract_share_url,
        feed_fields,
        install_cli,
    )

PLUGIN_NAME = "astrbot_plugin_qq_channel"
VERSION = "1.0.4"

# 帖子变化快，单独给一个短缓存；频道与版块沿用 cache_ttl
FEEDS_TTL = 60
# 预热：每隔多久检查一次、多久真正刷一次、面板多久没人看就停
WARM_TICK = 60
WARM_INTERVAL = 600
PANEL_KEEP = 900

# 兜底入口：不带命令前缀直接发「频道xx」「定时xx」也能用
CMD_RE = r"^(频道|定时|删除定时|暂停定时|恢复定时)"

# (指令名, 面板里显示的说明)：每条都注册成独立指令，面板一行一条
COMMANDS: list[tuple[str, str]] = [
    ("频道帮助", "查看全部指令与写法。"),
    ("频道登录", "生成登录二维码与授权链接，扫码后自动检测结果。"),
    ("频道登录完成", "查询扫码授权是否已完成。"),
    ("频道状态", "查看 CLI 版本、登录态、绑定频道与任务数量。"),
    ("频道列表", "列出我加入的频道与版块（含 ID），标出可发帖的版块。"),
    ("频道绑定", "绑定默认发帖位置：频道 ID 与版块 ID。"),
    ("频道设置", "修改默认发帖位置，写法与绑定相同。"),
    ("频道发帖", "发布帖子：标题|正文。有标题按长贴发，无标题按短贴发。"),
    ("频道帖子", "查看帖子列表，可翻页：频道帖子 2。"),
    ("频道详情", "查看单条帖子的正文与数据，参数为帖子 ID。"),
    ("频道评论", "给指定帖子评论：帖子 ID 与评论内容。"),
    ("频道点赞", "给帖子点赞，参数为帖子 ID。"),
    ("频道取消赞", "取消帖子点赞，参数为帖子 ID。"),
    ("频道删帖", "删除帖子，参数为帖子 ID，发布时间会自动补齐。"),
    ("频道AI", "让 AI 按主题写一篇并直接发布。"),
    ("频道AI预览", "让 AI 按主题写一篇，只出草稿不发布。"),
    ("频道AI评论", "读取帖子后由 AI 写一条评论并发布。"),
    ("频道互动", "按主题生成带讨论引导的互动帖并发布。"),
    ("频道禁言", "禁言成员，参数为昵称或 ID，可选时长。"),
    ("频道解禁", "解除成员的禁言状态，参数为昵称或 ID。"),
    ("频道踢人", "将成员移出频道。"),
    ("定时发帖", "定时发布固定文案：时间、标题与正文。"),
    ("定时AI", "定时由 AI 写帖并发布：时间与主题。"),
    ("定时任务", "查看全部定时任务与下次执行时间。"),
    ("暂停定时", "暂停指定任务，参数为任务 ID。"),
    ("恢复定时", "恢复指定任务，参数为任务 ID。"),
    ("删除定时", "删除指定任务，参数为任务 ID。"),
]

WEEKDAY_CN = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
WEEKDAY_NAME = ["一", "二", "三", "四", "五", "六", "日"]

SCHED_DAILY = re.compile(r"^每天\s*(\d{1,2})\s*[:：]\s*(\d{1,2})\s*")
SCHED_WEEKLY = re.compile(r"^每周([一二三四五六日天])\s*(\d{1,2})\s*[:：]\s*(\d{1,2})\s*")
SCHED_INTERVAL = re.compile(r"^每隔\s*(\d+)\s*(分钟|分|小时|时|天)\s*")
SCHED_ONCE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})\s+(\d{1,2})\s*[:：]\s*(\d{1,2})\s*")
SCHED_CLOCK = re.compile(r"^(\d{1,2})\s*[:：]\s*(\d{1,2})\s*")

MENTION_MARK_RE = re.compile(
    r'qqbot-at-user\s+id\s*=\s*"([^"]+)"|<@!?([0-9A-Za-z_\-]{5,})>', re.I
)
MD_HINT = re.compile(
    r"(^|\n)\s*(#{1,6}\s|[-*+]\s|\d+\.\s|>\s|\|.*\|)|(\*\*|__|```|\[[^\]]+\]\([^)]+\))"
)

AI_SYSTEM = (
    "你是腾讯频道（QQ 频道）的社区运营助手，负责写社区公告和互动帖。"
    "要求：标题不超过 24 个字；正文用 Markdown 简单排版（小标题用 ###，列表用 -），"
    "不要出现「作为一个 AI」这类自我指涉，不要编造数据、活动和链接；"
    "语气自然、有社区感，适合手机端阅读，正文控制在 120~260 字。"
    "只输出一个完整的 JSON 对象：{\"title\": \"标题\", \"content\": \"正文\"}，不要拆成多个对象，不要代码块或额外解释。"
)

# 评论默认沿用 AstrBot 自己的人格，下面这段只作为「输出格式」补丁追加在人格后面
COMMENT_FORMAT_RULE = (
    "【本次输出格式】现在只需要在频道帖子下面留一句评论：只输出这一句中文，20~60 字，"
    "不要标题、不要 JSON、不要 Markdown、不要引号、不要「评论：」这类前缀；"
    "不要 @ 人，不编造活动、奖品和链接。"
)

AI_COMMENT_SYSTEM = COMMENT_FORMAT_RULE


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def _pick(data: Any, *keys: str, default: Any = "") -> Any:
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if value not in (None, ""):
                return value
    return default


def _fmt_ts(ts: float | int | None) -> str:
    try:
        value = float(ts or 0)
    except (TypeError, ValueError):
        return "-"
    if value <= 0:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))


def _now_text() -> str:
    return time.strftime("%m-%d %H:%M")


def _parse_seconds(text: str, default: int = 600) -> int:
    """'10分' / '2小时' / '1天' / '600秒' → 秒。纯数字按分钟。"""
    raw = (text or "").strip()
    if not raw:
        return default
    if raw in ("0", "解除", "解禁", "取消"):
        return 0
    match = re.search(r"(\d+)\s*(秒|分钟|分|小时|时|天|日)?", raw)
    if not match:
        return default
    num = int(match.group(1))
    unit = match.group(2) or "分"
    if unit == "秒":
        return num
    if unit in ("分", "分钟"):
        return num * 60
    if unit in ("小时", "时"):
        return num * 3600
    return num * 86400


def _parse_schedule(text: str) -> tuple[str, dict | None]:
    """从指令里拆出时间规则，返回 (剩余文本, 规则)。"""
    raw = (text or "").strip()
    match = SCHED_DAILY.match(raw)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour < 24 and minute < 60:
            return raw[match.end():].strip(), {
                "type": "daily",
                "hour": hour,
                "minute": minute,
                "label": f"每天 {hour:02d}:{minute:02d}",
            }
    match = SCHED_WEEKLY.match(raw)
    if match:
        weekday = WEEKDAY_CN[match.group(1)]
        hour, minute = int(match.group(2)), int(match.group(3))
        if hour < 24 and minute < 60:
            return raw[match.end():].strip(), {
                "type": "weekly",
                "weekday": weekday,
                "hour": hour,
                "minute": minute,
                "label": f"每周{WEEKDAY_NAME[weekday]} {hour:02d}:{minute:02d}",
            }
    match = SCHED_INTERVAL.match(raw)
    if match:
        num = int(match.group(1))
        unit = match.group(2)
        seconds = num * {"分钟": 60, "分": 60, "小时": 3600, "时": 3600, "天": 86400}[unit]
        if seconds >= 60:
            return raw[match.end():].strip(), {
                "type": "interval",
                "seconds": seconds,
                "label": f"每隔 {num}{unit}",
            }
    match = SCHED_ONCE.match(raw)
    if match:
        try:
            at = datetime(
                int(match.group(1)),
                int(match.group(2)),
                int(match.group(3)),
                int(match.group(4)),
                int(match.group(5)),
            )
            return raw[match.end():].strip(), {
                "type": "once",
                "at": at.timestamp(),
                "label": at.strftime("%Y-%m-%d %H:%M"),
            }
        except ValueError:
            return raw, None
    match = SCHED_CLOCK.match(raw)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour < 24 and minute < 60:
            return raw[match.end():].strip(), {
                "type": "daily",
                "hour": hour,
                "minute": minute,
                "label": f"每天 {hour:02d}:{minute:02d}",
            }
    return raw, None


def _next_run(sched: dict, base: float | None = None) -> float:
    now = base or time.time()
    kind = sched.get("type")
    if kind == "once":
        return float(sched.get("at") or 0)
    if kind == "interval":
        return now + max(60, int(sched.get("seconds") or 3600))
    moment = datetime.fromtimestamp(now)
    hour = int(sched.get("hour") or 0)
    minute = int(sched.get("minute") or 0)
    if kind == "daily":
        candidate = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate.timestamp() <= now + 1:
            candidate += timedelta(days=1)
        return candidate.timestamp()
    if kind == "weekly":
        weekday = int(sched.get("weekday") or 0)
        candidate = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
        candidate += timedelta(days=(weekday - candidate.weekday()) % 7)
        if candidate.timestamp() <= now + 1:
            candidate += timedelta(days=7)
        return candidate.timestamp()
    return 0


def _strip_code_fence(text: str) -> str:
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    return raw


def _decode_json_fragments(raw: str) -> list[dict]:
    """从模型输出里尽量捡出 JSON 对象：兼容多个对象拼接、前后夹着解释文字。"""
    text = raw or ""
    decoder = json.JSONDecoder()
    found: list[dict] = []
    i = 0
    n = len(text)
    while i < n:
        pos = text.find("{", i)
        if pos < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
        except Exception:
            i = pos + 1
            continue
        if isinstance(obj, dict):
            found.append(obj)
        i = max(end, pos + 1)
    return found


def _regex_json_field(raw: str, key: str) -> str:
    """JSON 不完整（缺括号、单引号等）时按字段名硬抓一段文本，并还原转义。"""
    text = raw or ""
    pattern = re.compile(
        r'["\']' + re.escape(key) + r'["\']\s*[:：]\s*(?:"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\')',
        re.S,
    )
    m = pattern.search(text)
    val = ""
    if m:
        val = m.group(1) if m.group(1) is not None else (m.group(2) or "")
    else:
        loose = re.search(
            r'["\']' + re.escape(key) + r'["\']\s*[:：]\s*["\'](.+)["\']\s*[,}]?\s*$',
            text,
            re.S,
        )
        if loose:
            val = loose.group(1)
    if val == "":
        # 连结尾引号都没有（输出被截断 / 漏写右括号）：从字段名后面一直取到末尾
        tail = re.search(
            r'["\']' + re.escape(key) + r'["\']\s*[:：]\s*["\'](.*)$', text, re.S
        )
        if tail:
            val = re.sub(r'["\'}\]\s,]+$', "", tail.group(1)).strip()
    if val == "":
        return ""
    try:
        decoded = json.loads('"' + val + '"')
        if isinstance(decoded, str):
            return decoded.strip()
    except Exception:
        pass
    out = (
        val.replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace("\\r", "")
        .replace('\\"', '"')
        .replace("\\/", "/")
        .replace("\\\\", "\\")
    )
    return out.strip()


def split_post(text: str, fallback_title: str = "") -> tuple[str, str]:
    """把 AI 输出拆成 (标题, 正文)。兼容标准 JSON、多个 JSON 拼接与不完整 JSON。"""
    raw = _strip_code_fence(text)
    if not raw:
        return fallback_title or "社区动态", ""
    title = ""
    content = ""
    # 1) 标准整段 JSON（外面可能还包了一层说明文字）
    for candidate in (raw, raw[raw.find("{"):] if "{" in raw else ""):
        if not candidate or not candidate.startswith("{"):
            continue
        try:
            data = json.loads(candidate)
        except Exception:
            continue
        if isinstance(data, dict):
            title = str(data.get("title") or "").strip()
            content = str(data.get("content") or data.get("body") or "").strip()
            if content:
                break
    # 2) 多个 JSON 对象拼接 / 夹在文字里：例如 {"title": "早上好！"},{"content": "..."}
    if not content:
        frags = _decode_json_fragments(raw)
        for obj in frags:
            t = str(obj.get("title") or "").strip()
            c = obj.get("content") or obj.get("body") or obj.get("text") or ""
            if t and not title:
                title = t
            if c and not content:
                content = str(c).strip()
    # 3) JSON 本身不合法（缺括号、单引号、正文里带未转义引号）：按字段名硬抓
    if not content and re.search(r'["\']content["\']\s*[:：]', raw):
        title = title or _regex_json_field(raw, "title")
        content = _regex_json_field(raw, "content")
    if content:
        return (title or fallback_title or content[:24]), content
    match = re.search(r"^\s*标题\s*[:：]\s*(.+)$", raw, re.M)
    if match:
        title = match.group(1).strip().strip("*# ")
        rest = raw[match.end():]
        rest = re.sub(r"^\s*正文\s*[:：]\s*", "", rest).strip()
        return (title or fallback_title or "社区动态"), rest
    lines = raw.splitlines()
    head = lines[0].strip()
    if head.startswith("#"):
        title = head.lstrip("# ").strip()
        return (title or fallback_title or "社区动态"), "\n".join(lines[1:]).strip()
    first = head.strip("*# ").strip()
    if len(lines) > 1 and 0 < len(first) <= 30:
        return first, "\n".join(lines[1:]).strip()
    return (fallback_title or first[:24] or "社区动态"), raw


def _truncate(text: str, limit: int) -> str:
    raw = str(text or "").replace("\n", " ").strip()
    return raw if len(raw) <= limit else raw[: limit - 1] + "…"


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    """面板传上来的数字统一过一遍，越界就掰回区间内。"""
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def clean_comment(text: str, limit: int = 80) -> str:
    """把模型吐出的评论洗成一行干净文本：兼容 JSON、加引号、带前缀、多段的情况。"""
    raw = _strip_code_fence(text or "").strip()
    if not raw:
        return ""
    # 模型偶尔还是按发帖口径回 JSON（含拆成多个对象的情况），直接把 content/comment 取出来
    picked = ""
    if "{" in raw and re.search(r'["\'](content|comment|text|reply)["\']\s*[:：]', raw):
        for obj in _decode_json_fragments(raw):
            for key in ("content", "comment", "text", "reply"):
                value = str(obj.get(key) or "").strip()
                if value:
                    picked = value
                    break
            if picked:
                break
        if not picked:
            for key in ("comment", "content", "text", "reply"):
                picked = _regex_json_field(raw, key)
                if picked:
                    break
        if picked:
            raw = picked
    # 残留的 {"title": "...", "content": "..."} 片段，只留 content 里的句子
    if not picked:
        match = re.search(r'"content"\s*:\s*"(.+?)"\s*[,}]', raw, re.S)
        if match:
            raw = _regex_json_field(raw, "content") or match.group(1)
    raw = raw.replace("\\n", " ").replace("\\t", " ")
    raw = re.sub(r"^[\s\"'“”‘’]+|[\s\"'“”‘’]+$", "", raw)
    raw = re.sub(r"^(评论|回复|留言|答)\s*[:：]\s*", "", raw)
    raw = re.sub(r"```[a-zA-Z]*", "", raw)
    raw = re.sub(r"[*#>`]+", "", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return _truncate(raw, limit)


def looks_markdown(text: str) -> bool:
    return bool(MD_HINT.search(text or ""))


# --------------------------------------------------------------------------- #
# 插件主体
# --------------------------------------------------------------------------- #
@register(PLUGIN_NAME, "简单么么熊", "腾讯频道管家：调用官方 CLI 发帖、评论、点赞、成员管理与定时 AI 发帖", VERSION)
class QQChannelPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None) -> None:
        super().__init__(context, config)
        self.config = config or {}
        self.data_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.data_file = self.data_dir / "channel_data.json"
        self.tasks_file = self.data_dir / "tasks.json"
        self.tasks_bak = self.data_dir / "tasks.bak.json"
        self._tasks_mtime = 0
        self.data: dict = self._load_data()
        self._load_tasks()
        self._cli: QQChannelCLI | None = None
        self._cli_key: tuple | None = None
        self._sched_task: asyncio.Task | None = None
        self._cli_install_task: asyncio.Task | None = None
        self._cli_install_state = "idle"  # idle / running / ready / failed
        self._cli_install_error = ""
        self._cli_update_task: asyncio.Task | None = None
        self._stop = False
        self._last_error = ""
        self._publish_note = ""
        self._save_dirty = False
        self._save_task: asyncio.Task | None = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._provider_cache: tuple[float, str] = (0.0, "")
        self._warm_task: asyncio.Task | None = None
        self._warm_loop_task: asyncio.Task | None = None
        self._warm_state: dict = {"state": "idle", "at": 0.0, "step": "", "error": ""}
        self._panel_seen = 0.0
        self._register_routes()

    # ---------------- 数据 ----------------
    def _load_data(self) -> dict:
        default = {"settings": {}, "admins": [], "tasks": [], "records": [], "seq": 0}
        try:
            if self.data_file.exists():
                raw = json.loads(self.data_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key, value in default.items():
                        raw.setdefault(key, value)
                    return raw
        except Exception as e:
            logger.warning(f"[qq_channel] 读取数据失败：{e}")
        return default

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        """先写临时文件再原子替换，避免写到一半断电/被杀留下半截 JSON。"""
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def _save(self) -> None:
        try:
            self._atomic_write(
                self.data_file, json.dumps(self.data, ensure_ascii=False, indent=2)
            )
            self._save_dirty = False
        except Exception as e:
            logger.error(f"[qq_channel] 写入数据失败：{e}")

    # ---------------- 定时任务持久化（独立文件）----------------
    # 任务单独存 tasks.json：缓存/记录写 channel_data.json 时不会把任务冲掉，
    # 面板读取前也会按磁盘最新内容同步一次，不会再出现「面板没有、后台在跑」。
    @staticmethod
    def _read_tasks_file(path: Path) -> list | None:
        try:
            if not path.exists():
                return None
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                raw = raw.get("tasks")
            if not isinstance(raw, list):
                return None
            return [
                t for t in raw if isinstance(t, dict) and t.get("id") is not None
            ]
        except Exception:
            return None

    def _load_tasks(self) -> None:
        """启动时读任务：优先 tasks.json，坏了看备份，再退回旧数据文件里的 tasks。"""
        tasks = self._read_tasks_file(self.tasks_file)
        migrated = False
        if tasks is None:
            tasks = self._read_tasks_file(self.tasks_bak)
        if tasks is None:
            legacy = self.data.get("tasks")
            tasks = [t for t in legacy if isinstance(t, dict)] if isinstance(legacy, list) else []
            migrated = bool(tasks)
        self.data["tasks"] = tasks
        self._bump_seq(tasks)
        try:
            self._tasks_mtime = self.tasks_file.stat().st_mtime_ns if self.tasks_file.exists() else 0
        except OSError:
            self._tasks_mtime = 0
        if tasks and (migrated or self._tasks_mtime == 0):
            self._save_tasks()

    def _bump_seq(self, tasks: list) -> None:
        """新任务编号取 max(seq, 已有最大 ID)，避免数据文件丢失后 ID 撞车。"""
        nums = [int(t.get("id")) for t in tasks if str(t.get("id") or "").isdigit()]
        if nums:
            try:
                self.data["seq"] = max(int(self.data.get("seq") or 0), max(nums))
            except (TypeError, ValueError):
                pass

    def _save_tasks(self) -> None:
        """任务单独写盘：原子替换并留一份上一次的备份。"""
        tasks = self.data.get("tasks")
        if not isinstance(tasks, list):
            tasks = []
            self.data["tasks"] = tasks
        try:
            text = json.dumps(tasks, ensure_ascii=False, indent=2)
            self._atomic_write(self.tasks_file, text)
            try:
                self._atomic_write(self.tasks_bak, text)
            except OSError:
                pass
            try:
                self._tasks_mtime = self.tasks_file.stat().st_mtime_ns
            except OSError:
                self._tasks_mtime = 0
        except Exception as e:
            logger.error(f"[qq_channel] 写入定时任务失败：{e}")

    def _tasks_sync(self) -> None:
        """读取任务前先和磁盘对齐：磁盘更新过就用磁盘的；内存空了但磁盘有就自愈回来。"""
        try:
            mtime = self.tasks_file.stat().st_mtime_ns if self.tasks_file.exists() else 0
        except OSError:
            mtime = 0
        if mtime and mtime != self._tasks_mtime:
            tasks = self._read_tasks_file(self.tasks_file)
            if tasks is not None:
                self.data["tasks"] = tasks
                self._bump_seq(tasks)
            self._tasks_mtime = mtime
            return
        if self.data.get("tasks"):
            return
        for source in (self.tasks_file, self.tasks_bak, self.data_file):
            recovered = self._read_tasks_file(source)
            if recovered:
                self.data["tasks"] = recovered
                self._bump_seq(recovered)
                logger.info(f"[qq_channel] 已从 {source.name} 恢复 {len(recovered)} 个定时任务")
                self._save_tasks()
                return

    def _save_soon(self) -> None:
        """缓存类改动合并写盘：避免每次 _cache_set 都同步写文件卡住事件循环。"""
        self._save_dirty = True
        if self._save_task is not None and not self._save_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # 没有事件循环（离线脚本）时退回同步写
            self._save()
            return
        self._save_task = loop.create_task(self._flush_save())

    async def _flush_save(self) -> None:
        try:
            await asyncio.sleep(1.2)
        except asyncio.CancelledError:
            if self._save_dirty:
                self._save()
            raise
        if self._save_dirty:
            self._save()

    def _opt(self, key: str, default: Any = None) -> Any:
        try:
            value = self.config.get(key, default)
        except Exception:
            value = default
        return default if value is None else value

    def _settings(self) -> dict:
        st = self.data.setdefault("settings", {})
        seeds = {
            "cli_path": self._opt("cli_path", ""),
            "ai_style": self._opt("ai_style", ""),
            "timeout": self._opt("timeout", 60),
        }
        for key, value in seeds.items():
            if not st.get(key) and value:
                st[key] = value
        st.setdefault("guild_id", str(self._opt("default_guild", "") or ""))
        st.setdefault("channel_id", str(self._opt("default_channel", "") or ""))
        st.setdefault("guild_name", "")
        st.setdefault("channel_name", "")
        if not isinstance(st.get("targets"), list):
            st["targets"] = []
        return st

    def _record(self, kind: str, title: str, ok: bool, message: str = "") -> None:
        records = self.data.setdefault("records", [])
        records.insert(
            0,
            {
                "t": _now_text(),
                "kind": kind,
                "title": _truncate(title, 60),
                "ok": bool(ok),
                "msg": _truncate(message, 200),
            },
        )
        keep = max(10, int(self._opt("record_keep", 60) or 60))
        del records[keep:]
        self._save()

    # ---------------- CLI ----------------
    def _cli_singleton(self) -> QQChannelCLI:
        st = self._settings()
        key = (st.get("cli_path") or "", int(st.get("timeout") or 60))
        if self._cli is not None and self._cli_key == key:
            return self._cli
        self._cli = QQChannelCLI(cli_path=key[0], timeout=key[1])
        self._cli_key = key
        return self._cli

    async def _ensure_login(self) -> None:
        cli = self._cli_singleton()
        if not cli.available:
            raise CLIError(
                "没找到 tencent-channel-cli。请先安装：npm install -g tencent-channel-cli"
                "，或在插件配置里填 CLI 的完整路径"
            )
        if not await self._login_cached():
            raise CLIError("还没登录腾讯频道。发「频道登录」扫码授权，完成后再发「频道登录完成」")

    # ---------------- 缓存（CLI 每次调用都要起一个进程，频道/版块很贵）----------------
    def _cache_ttl(self) -> int:
        try:
            value = int(self._opt("cache_ttl", 600) or 600)
        except (TypeError, ValueError):
            value = 600
        return max(30, value)

    def _cache_bucket(self) -> dict:
        bucket = self.data.get("cache")
        if not isinstance(bucket, dict):
            bucket = {}
            self.data["cache"] = bucket
        return bucket

    def _cache_get(self, key: str, ttl: int | None = None) -> Any:
        item = self._cache_bucket().get(key)
        if not isinstance(item, dict):
            return None
        age = time.time() - float(item.get("t") or 0)
        if age > (ttl if ttl is not None else self._cache_ttl()):
            return None
        return item.get("v")

    def _cache_set(self, key: str, value: Any) -> None:
        self._cache_bucket()[key] = {"t": time.time(), "v": value}
        self._save_soon()

    def _cache_age(self, key: str) -> int:
        """这条缓存多少秒前写的；没有就返回 -1。"""
        item = self._cache_bucket().get(key)
        if not isinstance(item, dict):
            return -1
        return max(0, int(time.time() - float(item.get("t") or 0)))

    @staticmethod
    def _cli_error_text(e: Exception) -> str:
        """CLI 出错时补一句判断依据：超时可能是「已经做了但没回话」。"""
        text = str(e)
        if "超时" not in text:
            return text
        return (
            f"{text}。如果这一步是发帖、评论、点赞、删帖或禁言，"
            "先去频道里确认有没有生效，再决定要不要重发。"
        )

    def _cache_drop(self, *keys: str) -> None:
        bucket = self._cache_bucket()
        for key in keys:
            bucket.pop(key, None)
        self._save_soon()

    def _cache_drop_prefix(self, prefix: str) -> None:
        bucket = self._cache_bucket()
        for key in list(bucket):
            if key.startswith(prefix):
                bucket.pop(key, None)
        self._save_soon()

    def _cache_clear(self, keep: tuple[str, ...] = ()) -> None:
        bucket = self._cache_bucket()
        for key in list(bucket):
            if key not in keep:
                bucket.pop(key, None)
        self._save_soon()

    def _lock(self, key: str) -> asyncio.Lock:
        """同一个 key 只允许一个协程去起 CLI 进程，其余等它读完直接吃缓存。"""
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def _login_cached(self, force: bool = False) -> bool:
        if not force:
            cached = self._cache_get("login", ttl=120)
            if isinstance(cached, bool):
                return cached
        async with self._lock("login"):
            if not force:  # 等锁期间别人可能已经读完了
                cached = self._cache_get("login", ttl=120)
                if isinstance(cached, bool):
                    return cached
            cli = self._cli_singleton()
            logged = await cli.login_status()
            self._cache_set("login", bool(logged))
            return bool(logged)

    async def _probe_cached(self, force: bool = False) -> dict:
        """版本/环境探测，5 分钟内复用。"""
        if not force:
            cached = self._cache_get("probe", ttl=300)
            if isinstance(cached, dict) and cached:
                return cached
        async with self._lock("probe"):
            if not force:
                cached = self._cache_get("probe", ttl=300)
                if isinstance(cached, dict) and cached:
                    return cached
            cli = self._cli_singleton()
            info = {"available": bool(cli.available), "path": cli.path or "", "version": ""}
            if cli.available:
                try:
                    probed = await cli.probe()
                    if isinstance(probed, dict):
                        info.update({k: v for k, v in probed.items() if v not in (None, "")})
                except CLIError:
                    pass
            self._cache_set("probe", info)
            return info

    async def _guilds_cached(self, force: bool = False) -> list[dict]:
        if not force:
            cached = self._cache_get("guilds")
            if isinstance(cached, list) and cached:
                return cached
        async with self._lock("guilds"):
            if not force:
                cached = self._cache_get("guilds")
                if isinstance(cached, list) and cached:
                    return cached
            guilds = await self._cli_singleton().my_guilds()
            if guilds:
                self._cache_set("guilds", guilds)
            return guilds

    async def _channels_cached(self, guild: str, force: bool = False) -> list[dict]:
        key = f"channels:{guild}"
        if not force:
            cached = self._cache_get(key)
            if isinstance(cached, list) and cached:
                return cached
        async with self._lock(key):
            if not force:
                cached = self._cache_get(key)
                if isinstance(cached, list) and cached:
                    return cached
            channels = await self._cli_singleton().channels(guild)
            if channels:
                self._cache_set(key, channels)
            return channels

    def _feed_tokens(self) -> dict:
        """记录每个频道/版块已拿到的翻页令牌，翻回前面的页时不用重跑 CLI。"""
        cache = getattr(self, "_feed_token_cache", None)
        if cache is None:
            cache = {}
            self._feed_token_cache = cache
        return cache

    def _feed_end(self) -> set:
        """记下已经翻到底的频道/版块，免得每次都白跑一次 CLI 再发现是空的。"""
        done = getattr(self, "_feed_end_cache", None)
        if done is None:
            done = set()
            self._feed_end_cache = done
        return done

    async def _feeds_page(
        self,
        guild: str,
        channel: str,
        page: int = 1,
        count: int = 10,
        force: bool = False,
    ) -> dict:
        """读第 page 页帖子。官方翻页只有令牌、不能跳页，所以按令牌顺序前进。

        版块时间线的 has_more 不可靠（帖子少时永远报 true），所以连续空页即算到底。
        """
        page = max(1, min(9, int(page or 1)))
        span = f"{guild}:{channel}:{count}"
        if page > 1 and span in self._feed_end():
            return {
                "items": [],
                "has_more": False,
                "next": "",
                "page": page,
                "count": count,
                "cached": False,
                "end": True,
            }
        ckey = f"feeds:{guild}:{channel}:{count}:{page}"
        if not force:
            cached = self._cache_get(ckey, ttl=FEEDS_TTL)
            if isinstance(cached, dict):
                return {**cached, "cached": True}
        async with self._lock(f"feeds:{guild}:{channel}:{count}"):
            if not force:
                cached = self._cache_get(ckey, ttl=FEEDS_TTL)
                if isinstance(cached, dict):
                    return {**cached, "cached": True}
            cli = self._cli_singleton()
            tokens = self._feed_tokens().setdefault(f"{guild}:{channel}:{count}", [])
            while len(tokens) < page - 1:
                current = tokens[-1] if tokens else ""
                data = await cli.feeds(guild, channel, count=count, attach_info=current)
                nxt = str(data.get("next") or "")
                if not data.get("has_more") or not nxt:
                    break
                tokens.append(nxt)
            token = tokens[page - 2] if page > 1 and len(tokens) >= page - 1 else ""
            if page > 1 and not token:
                return {
                    "items": [],
                    "has_more": False,
                    "next": "",
                    "page": page,
                    "count": count,
                    "cached": False,
                    "end": True,
                }
            # 版块时间线在帖子少时会「空页 + 还有下一页」无限循环，最多顺延一次
            hops = 1 if page > 1 else 0
            rows: list[dict] = []
            more = False
            nxt = ""
            for _hop in range(hops + 1):
                data = await cli.feeds(guild, channel, count=count, attach_info=token)
                rows = [feed_fields(item) for item in (data.get("items") or [])]
                more = bool(data.get("has_more"))
                nxt = str(data.get("next") or "")
                if rows or not more or not nxt:
                    break
                token = nxt
            if not rows:
                more = False
                nxt = ""
            out = {
                "items": rows,
                "has_more": more,
                "next": nxt,
                "page": page,
                "count": count,
            }
            if not rows and page > 1:
                out["end"] = True
                self._feed_end().add(span)
            self._cache_set(ckey, out)
            # 顺手把下一页令牌存下来，翻下一页时不用再拉一次当前页
            if len(tokens) == page - 1 and out["next"]:
                tokens.append(out["next"])
            return {**out, "cached": False}

    async def _feeds_cached(
        self, guild: str, channel: str, count: int = 10, force: bool = False
    ) -> tuple[list[dict], bool]:
        """第一页缓存：命中返回 (列表, True)，重新拉返回 (列表, False)。"""
        data = await self._feeds_page(guild, channel, 1, count, force)
        return list(data.get("items") or []), bool(data.get("cached"))

    def _target(self) -> tuple[str, str]:
        st = self._settings()
        guild_id = str(st.get("guild_id") or "").strip()
        channel_id = str(st.get("channel_id") or "").strip()
        if not guild_id:
            raise CLIError("还没绑定频道：发「频道绑定 <频道ID> <版块ID>」，或在面板里选")
        return guild_id, channel_id

    # ---------------- 发帖位置（可多选）----------------
    @staticmethod
    def _clean_targets(raw: Any) -> list[dict]:
        """整理发帖位置列表：去空、去重，顺便把字段名统一。"""
        out: list[dict] = []
        seen: set[tuple[str, str]] = set()
        if not isinstance(raw, list):
            return out
        for item in raw:
            if not isinstance(item, dict):
                continue
            gid = str(item.get("guild_id") or "").strip()
            cid = str(item.get("channel_id") or "").strip()
            if not gid:
                continue
            key = (gid, cid)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "guild_id": gid,
                    "channel_id": cid,
                    "guild_name": str(item.get("guild_name") or "").strip(),
                    "channel_name": str(item.get("channel_name") or "").strip(),
                }
            )
        return out

    @staticmethod
    def _target_label(item: dict) -> str:
        guild = str(item.get("guild_name") or item.get("guild_id") or "-")
        channel = str(item.get("channel_name") or item.get("channel_id") or "")
        return f"{guild} / {channel}" if channel else guild

    def _set_targets(self, targets: Any, save: bool = True) -> list[dict]:
        """保存发帖位置列表；第一条同步为主频道（帖子列表、评论等仍读它）。"""
        st = self._settings()
        clean = self._clean_targets(targets)
        st["targets"] = clean
        if clean:
            first = clean[0]
            st["guild_id"] = first["guild_id"]
            st["channel_id"] = first["channel_id"]
            st["guild_name"] = first["guild_name"]
            st["channel_name"] = first["channel_name"]
        else:
            st["guild_id"] = ""
            st["channel_id"] = ""
            st["guild_name"] = ""
            st["channel_name"] = ""
        if save:
            self._save()
        return clean

    def _targets(self) -> list[dict]:
        """当前选中的全部发帖位置；兼容只有 guild_id/channel_id 的旧数据。"""
        st = self._settings()
        raw = st.get("targets") if isinstance(st.get("targets"), list) else []
        targets = self._clean_targets(raw)
        primary = {
            "guild_id": str(st.get("guild_id") or "").strip(),
            "channel_id": str(st.get("channel_id") or "").strip(),
            "guild_name": str(st.get("guild_name") or "").strip(),
            "channel_name": str(st.get("channel_name") or "").strip(),
        }
        if not targets:
            if primary["guild_id"]:
                targets = [primary]
                st["targets"] = [dict(primary)]
            return targets
        first = targets[0]
        # 主频道被旧逻辑直接改过（例如命令行绑定、旧插件代码）：以主频道为准回到单目标
        if primary["guild_id"] != first["guild_id"] or primary["channel_id"] != first["channel_id"]:
            targets = [primary] if primary["guild_id"] else []
            st["targets"] = [dict(t) for t in targets]
            return targets
        if primary["guild_name"] and not first.get("guild_name"):
            first["guild_name"] = primary["guild_name"]
        if primary["channel_name"] and not first.get("channel_name"):
            first["channel_name"] = primary["channel_name"]
        return targets

    def _apply_fix(self, target: dict | None, old_channel: str, new_channel: str, new_name: str) -> None:
        """版块被自动纠正后写回：指定了 target 就改那一条，否则改主位置。"""
        st = self._settings()
        new_name = new_name or "全部"
        targets = self._targets()
        if isinstance(target, dict):
            gid = str(target.get("guild_id") or "").strip()
            old_cid = str(old_channel or "").strip()
            hit = None
            for item in targets:
                if item["guild_id"] == gid and item["channel_id"] == old_cid:
                    hit = item
                    break
            if hit is None:
                for item in targets:
                    if item["guild_id"] == gid and item["channel_id"] == str(target.get("channel_id") or ""):
                        hit = item
                        break
            if hit is not None:
                hit["channel_id"] = new_channel
                hit["channel_name"] = new_name
                self._set_targets(targets)
            else:
                self._save()
            target["channel_id"] = new_channel
            target["channel_name"] = new_name
            return
        if targets:
            targets[0]["channel_id"] = new_channel
            targets[0]["channel_name"] = new_name
            self._set_targets(targets)
        else:
            st["channel_id"] = new_channel
            st["channel_name"] = new_name
            self._save()

    # ---------------- 发帖 ----------------
    @staticmethod
    def _feed_channel(channels: list[dict]) -> tuple[str, str]:
        """挑出发帖用的版块：官方要求用「全部」（帖子广场）。"""
        best = ("", "")
        for chan in channels or []:
            cid = str(_pick(chan, "channel_id", "channelId", "id", default=""))
            name = str(_pick(chan, "channel_name", "name", "channelName", default=""))
            if not cid:
                continue
            if name in ("全部", "帖子广场", "帖子") or "全部" in name:
                return cid, name
            if not best[0] and not name.startswith("空间"):
                best = (cid, name)
        return best

    async def _publish(
        self,
        title: str,
        content: str,
        guild_id: str = "",
        channel_id: str = "",
    ) -> dict:
        self._publish_note = ""
        st = self._settings()
        target = getattr(self, "_publish_target", None)
        guild = guild_id or str(st.get("guild_id") or "").strip()
        channel = channel_id or str(st.get("channel_id") or "").strip()
        if not guild:
            raise CLIError("还没绑定频道和版块，先「频道绑定 <频道ID> <版块ID>」")
        title = (title or "").strip()
        content = (content or "").strip()
        if not content:
            raise CLIError("正文不能为空")
        # 含 Markdown 语法必须走长贴（Markdown 模式要标题），否则 CLI 会拦截
        if not title and looks_markdown(content):
            first = content.splitlines()[0].strip().lstrip("# ").strip()
            title = _truncate(first, 24) or "社区动态"
        elif title:
            title = _truncate(title, 40)
        cli = self._cli_singleton()
        # 先核一遍版块归属：版块 id 和频道对不上，官方一定回 10046
        joined, channels = await self._channel_of(guild, channel)
        if not joined:
            feed_id, feed_name = self._feed_channel(channels)
            if feed_id:
                bad = channel
                self._apply_fix(target, bad, feed_id, feed_name or "全部")
                channel = feed_id
                self._publish_note = (
                    f"原版块 {bad} 不在这个频道里，已自动改用「{feed_name or '全部'}」"
                    if bad
                    else f"还没选版块，已自动用「{feed_name or '全部'}」"
                )
        if not channel:
            raise CLIError("这个频道还没选版块，发「频道列表」看看版块 ID，再「频道绑定 <频道ID> <版块ID>」")
        try:
            result = await cli.publish(guild, channel, content, title=title)
            self._cache_drop_prefix("feeds:")
            return self._mark_own(result)
        except CLIError as e:
            # 10046：所选版块不存在 —— 换「全部」或频道内其它版块再试
            if e.ret_code not in (10046,) and "版块不存在" not in str(e):
                raise
            # 缓存里的版块可能已过期，这里强制重读一次再挑备用版块
            try:
                fresh = await self._channels_cached(guild, force=True)
                if fresh:
                    channels = fresh
            except CLIError:
                pass
            if not channels:
                # 连版块都读不到，先确认这个「频道」到底存不存在
                try:
                    known = {
                        str(_pick(g, "guild_id", "id", default=""))
                        for g in await self._guilds_cached()
                    }
                except CLIError:
                    known = set()
                if known and guild not in known:
                    raise CLIError(
                        f"绑定的频道 ID {guild} 不在你加入的频道里（可能把版块 ID 填成了频道 ID）。"
                        "发「频道列表」重新选，或在面板「频道与版块」里重新选一次"
                    ) from e
            candidates: list[tuple[str, str]] = []
            feed_id, feed_name = self._feed_channel(channels)
            if feed_id and feed_id != channel:
                candidates.append((feed_id, feed_name))
            for chan in channels or []:
                cid = str(_pick(chan, "channel_id", "channelId", "id", default=""))
                name = str(_pick(chan, "channel_name", "name", "channelName", default=""))
                if cid and cid != channel and (cid, name) not in candidates:
                    candidates.append((cid, name))
            last: CLIError = e
            for cid, name in candidates[:4]:
                try:
                    result = await cli.publish(guild, cid, content, title=title)
                except CLIError as e2:
                    last = e2
                    if e2.ret_code not in (10046,) and "版块不存在" not in str(e2):
                        raise
                    continue
                self._apply_fix(target, channel, cid, name or "全部")
                self._publish_note = (
                    f"原版块不能发帖（10046），已自动改用「{name or '全部'}」版块发出，绑定也换过去了"
                )
                self._cache_drop_prefix("feeds:")
                return self._mark_own(result)
            raise CLIError(
                "这个频道里没有能发帖的版块（官方错误码 10046）。发「频道列表」看看有哪些版块，"
                "再用「频道绑定 <频道ID> <版块ID>」换一个"
            ) from last

    async def _publish_many(
        self, title: str, content: str, targets: Any = None
    ) -> list[dict]:
        """向一个或多个发帖位置发布；一个失败不影响其它位置，返回每个位置的结果。"""
        items = self._clean_targets(targets) if targets else self._targets()
        if not items:
            raise CLIError("还没绑定频道和版块，先在面板「频道与版块」里选，或发「频道绑定 <频道ID> <版块ID>」")
        results: list[dict] = []
        for item in items:
            label = self._target_label(item)
            self._publish_target = item
            try:
                res = await self._publish(
                    title,
                    content,
                    guild_id=str(item.get("guild_id") or ""),
                    channel_id=str(item.get("channel_id") or ""),
                )
                results.append(
                    {
                        "ok": True,
                        "label": label,
                        "guild_id": item.get("guild_id") or "",
                        "channel_id": item.get("channel_id") or "",
                        "share_url": extract_share_url(res),
                        "note": self._publish_note,
                    }
                )
            except CLIError as e:
                results.append(
                    {
                        "ok": False,
                        "label": label,
                        "guild_id": item.get("guild_id") or "",
                        "channel_id": item.get("channel_id") or "",
                        "error": str(e),
                    }
                )
            finally:
                self._publish_target = None
        return results

    async def _channel_of(self, guild: str, channel: str) -> tuple[bool, list[dict]]:
        """确认版块是否属于该频道；查询失败时按「属于」处理，交给发帖时的错误兜底。"""
        try:
            channels = await self._channels_cached(guild)
        except Exception:  # noqa: BLE001 - 查询失败不该挡住发帖
            return True, []
        ids = {str(_pick(c, "channel_id", "channelId", "id", default="")) for c in channels or []}
        if not ids:
            return True, []
        return (channel in ids if channel else False), channels

    async def _feed_meta(self, feed_id: str) -> dict:
        guild_id, channel_id = self._target()
        cli = self._cli_singleton()
        if not channel_id:
            _, channels = await self._channel_of(guild_id, channel_id)
            feed_id_ch, _ = self._feed_channel(channels)
            channel_id = feed_id_ch
        if not channel_id:
            raise CLIError("还没绑定版块，发「频道列表」看看版块 ID")
        data = await cli.feed_detail(feed_id, guild_id, channel_id)
        fields = feed_fields(data) if isinstance(data, dict) else {}
        if not fields.get("create_time") and isinstance(data, dict):
            nested = _pick(data, "feed", "data", default={})
            if isinstance(nested, dict):
                merged = feed_fields(nested)
                for key, value in fields.items():
                    if value:
                        merged[key] = value
                fields = merged
        return fields

    # ---------------- 生命周期 ----------------
    async def initialize(self) -> None:
        self._stop = False
        if self._sched_task is None or self._sched_task.done():
            self._sched_task = asyncio.create_task(self._scheduler_loop())
        # 没装 CLI 时后台自动补装，不阻塞插件加载
        self._kick_off_cli_install()
        # 启动就把面板要的数据读一遍，进页面直接吃缓存
        self._kick_off_warm()
        if self._warm_loop_task is None or self._warm_loop_task.done():
            self._warm_loop_task = asyncio.create_task(self._warm_loop())
        logger.info(f"[qq_channel] 已启动，定时任务 {len(self.data.get('tasks') or [])} 个")

    def _kick_off_cli_install(self) -> None:
        """CLI 不在就丢一个后台任务去 npm 装，避免重复触发。"""
        try:
            if self._cli_singleton().available:
                self._cli_install_state = "ready"
                return
        except Exception:  # noqa: BLE001 - 探测失败也要继续尝试安装
            pass
        if self._cli_install_state in ("running", "ready"):
            return
        if self._cli_install_task is not None and not self._cli_install_task.done():
            return
        self._cli_install_state = "running"
        self._cli_install_task = asyncio.create_task(self._auto_install_cli())

    async def _auto_install_cli(self) -> None:
        try:
            ok, detail = await install_cli()
        except Exception as e:  # noqa: BLE001 - 自动安装失败不能把插件带崩
            ok, detail = False, f"自动安装 CLI 出错：{e}"
        if ok:
            # 装好后重新解析路径，并清掉旧的探测结果
            self._cli = None
            self._cli_key = None
            self._cache_drop("probe")
            self._cli_install_state = "ready"
            self._cli_install_error = ""
            logger.info(f"[qq_channel] {detail}")
            self._kick_off_warm()  # 装好就把面板数据补上
        else:
            self._cli_install_state = "failed"
            self._cli_install_error = detail
            logger.warning(f"[qq_channel] {detail}")

    async def terminate(self) -> None:
        self._stop = True
        if self._sched_task is not None:
            self._sched_task.cancel()
            try:
                await self._sched_task
            except (asyncio.CancelledError, Exception):
                pass
            self._sched_task = None
        for task in (self._warm_loop_task, self._warm_task):
            if task is not None and not task.done():
                task.cancel()
        self._warm_loop_task = None
        self._warm_task = None
        if self._save_task is not None and not self._save_task.done():
            self._save_task.cancel()
        self._save()

    # ---------------- 预热：面板要用的数据先读好 ----------------
    def _kick_off_warm(self) -> None:
        if self._warm_task is not None and not self._warm_task.done():
            return
        self._warm_task = asyncio.create_task(self._warm_once("startup"))

    async def _warm_once(self, reason: str) -> None:
        """把频道、版块、帖子先读进缓存；任何一步失败都不影响插件运行。"""
        self._warm_state = {"state": "running", "at": time.time(), "step": "环境", "error": ""}
        try:
            cli = self._cli_singleton()
            if reason == "startup":
                await asyncio.sleep(1 if cli.available else 3)  # 让 CLI 安装与登录探测先走
            cli = self._cli_singleton()
            if not cli.available:
                self._warm_state.update({"state": "skip", "step": "CLI 未就绪"})
                return
            # 版本探测与登录态互不依赖，并行省一半时间
            await asyncio.gather(self._probe_cached(), self._login_cached())
            if not await self._login_cached():
                self._warm_state.update({"state": "skip", "step": "未登录"})
                return

            self._warm_state["step"] = "频道"
            guilds = await self._guilds_cached()
            guild = str(self._settings().get("guild_id") or "")
            if not guild and guilds:
                guild = str(_pick(guilds[0], "guild_id", "id", default=""))

            self._warm_state["step"] = "版块"
            channels = await self._channels_cached(guild) if guild else []

            self._warm_state["step"] = "帖子"
            target_guild, target_channel = guild, ""
            try:
                target_guild, target_channel = self._target()
            except CLIError:
                pass
            if not target_channel and channels:
                target_channel = self._feed_channel(channels)[0]
            if target_guild and target_channel:
                await self._feeds_cached(target_guild, target_channel, 10)

            self._warm_state.update({"state": "done", "at": time.time(), "step": "", "error": ""})
            logger.info("[qq_channel] 面板数据已预热（频道 / 版块 / 帖子）")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - 预热失败不该影响插件
            self._warm_state.update({"state": "failed", "at": time.time(), "error": str(e)})
            logger.warning(f"[qq_channel] 预热失败：{e}")

    async def _warm_loop(self) -> None:
        """面板开着时定期刷新，让下次进页面还是热的；没人看就停。"""
        while not self._stop:
            await asyncio.sleep(WARM_TICK)
            try:
                if time.time() - self._panel_seen > PANEL_KEEP:
                    continue
                # 回温间隔跟着缓存有效期走，别让缓存先过期
                interval = max(300, min(self._cache_ttl(), 900))
                if time.time() - float(self._warm_state.get("at") or 0) < interval:
                    continue
                if self._warm_task is not None and not self._warm_task.done():
                    continue
                self._warm_task = asyncio.create_task(self._warm_once("panel"))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.debug(f"[qq_channel] 预热循环跳过一轮：{e}")

    # ---------------- 定时任务 ----------------
    def _check_interval(self) -> int:
        try:
            return max(10, int(self._opt("check_interval", 30) or 30))
        except (TypeError, ValueError):
            return 30

    async def _scheduler_loop(self) -> None:
        await asyncio.sleep(5)
        while not self._stop:
            try:
                await self._tick_tasks()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"[qq_channel] 定时任务循环出错：{e}")
            try:
                await self._tick_auto()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"[qq_channel] 自动发送循环出错：{e}")
            await asyncio.sleep(self._check_interval())

    async def _tick_tasks(self) -> None:
        self._tasks_sync()
        now = time.time()
        changed = False
        for task in list(self.data.get("tasks") or []):
            if not task.get("enabled", True):
                continue
            nxt = float(task.get("next_run") or 0)
            if not nxt or nxt > now:
                continue
            sched = task.get("sched") or {}
            if sched.get("type") == "once":
                task["next_run"] = 0
                task["enabled"] = False
            else:
                task["next_run"] = _next_run(sched, now)
            task["last_run"] = now
            task["runs"] = int(task.get("runs") or 0) + 1
            changed = True
            self._save_tasks()
            self._save()
            try:
                await self._execute_task(task)
            except Exception as e:
                logger.error(f"[qq_channel] 定时任务 #{task.get('id')} 执行失败：{e}")
                self._record(
                    "定时", str(task.get("title") or task.get("prompt") or ""), False, str(e)
                )
        if changed:
            self._save_tasks()
            self._save()

    async def _execute_task(self, task: dict) -> None:
        if task.get("ai"):
            title, content = await self._ai_post(str(task.get("prompt") or ""))
        else:
            title = str(task.get("title") or "")
            content = str(task.get("content") or "")
        targets = self._task_targets(task)
        results = await self._publish_many(title, content, targets)
        ok_rows = [r for r in results if r.get("ok")]
        bad_rows = [r for r in results if not r.get("ok")]
        parts = []
        for row in ok_rows:
            parts.append(f"{row.get('label')}：{row.get('share_url') or '已发布'}")
        for row in bad_rows:
            parts.append(f"{row.get('label')}：失败（{row.get('error') or '未知原因'}）")
        self._record("定时", title, not bad_rows, _truncate("；".join(parts), 200) or "已发布")
        logger.info(
            f"[qq_channel] 定时任务 #{task.get('id')} 已发帖：{title}（成功 {len(ok_rows)}/{len(results)}）"
        )

    def _task_targets(self, task: dict) -> list[dict]:
        """任务要发到的位置：新任务存 targets 列表；旧任务只有 guild_id，按单目标处理。"""
        items = self._clean_targets(task.get("targets")) if isinstance(task.get("targets"), list) else []
        if items:
            return items
        gid = str(task.get("guild_id") or "").strip()
        if gid:
            return [
                {
                    "guild_id": gid,
                    "channel_id": str(task.get("channel_id") or "").strip(),
                    "guild_name": str(task.get("guild_name") or "").strip(),
                    "channel_name": str(task.get("channel_name") or "").strip(),
                }
            ]
        return self._targets()

    def _task_labels(self, task: dict) -> list[str]:
        return [self._target_label(item) for item in self._task_targets(task)]

    def _new_task_id(self) -> str:
        self.data["seq"] = int(self.data.get("seq") or 0) + 1
        return str(self.data["seq"])

    # ---------------- 自动发送（AI 按概率发帖 / 评论）----------------
    def _auto_settings(self) -> dict:
        """自动发送的开关、概率与间隔，存在 settings.auto 里，面板改完立即生效。"""
        st = self._settings()
        auto = st.get("auto")
        if not isinstance(auto, dict):
            auto = {}
            st["auto"] = auto
        seeds = {
            "post_on": bool(self._opt("auto_post_enabled", False)),
            "post_chance": _clamp_int(self._opt("auto_post_chance", 30), 0, 100, 30),
            "comment_on": bool(self._opt("auto_comment_enabled", False)),
            "comment_chance": _clamp_int(self._opt("auto_comment_chance", 30), 0, 100, 30),
            "interval": _clamp_int(self._opt("auto_interval", 60), 5, 1440, 60),
            "prompt": str(self._opt("auto_post_prompt", "") or ""),
        }
        for key, value in seeds.items():
            if key not in auto:
                auto[key] = value
        auto["post_on"] = bool(auto.get("post_on"))
        auto["comment_on"] = bool(auto.get("comment_on"))
        auto["post_chance"] = _clamp_int(auto.get("post_chance"), 0, 100, 30)
        auto["comment_chance"] = _clamp_int(auto.get("comment_chance"), 0, 100, 30)
        auto["interval"] = _clamp_int(auto.get("interval"), 5, 1440, 60)
        auto["prompt"] = str(auto.get("prompt") or "")
        return auto

    def _auto_live(self) -> bool:
        auto = self._auto_settings()
        return bool(auto.get("post_on") or auto.get("comment_on"))

    def _auto_state(self) -> dict:
        st = self.data.get("auto_state")
        if not isinstance(st, dict):
            st = {}
            self.data["auto_state"] = st
        st.setdefault("post", 0)
        st.setdefault("comment", 0)
        st.setdefault("last", 0)
        st.setdefault("last_kind", "")
        return st

    def _auto_payload(self) -> dict:
        auto = self._auto_settings()
        state = self._auto_state()
        live = bool(auto.get("post_on") or auto.get("comment_on"))
        return {
            "post_on": bool(auto.get("post_on")),
            "post_chance": int(auto.get("post_chance") or 0),
            "comment_on": bool(auto.get("comment_on")),
            "comment_chance": int(auto.get("comment_chance") or 0),
            "interval": int(auto.get("interval") or 60),
            "prompt": auto.get("prompt") or "",
            "next": _fmt_ts(self.data.get("auto_next") or 0) if live else "",
            "post_runs": int(state.get("post") or 0),
            "comment_runs": int(state.get("comment") or 0),
            "last": _fmt_ts(state.get("last") or 0),
            "last_kind": state.get("last_kind") or "",
        }

    def _auto_hit(self, kind: str) -> None:
        state = self._auto_state()
        if kind == "comment":
            state["comment"] = int(state.get("comment") or 0) + 1
        else:
            state["post"] = int(state.get("post") or 0) + 1
        state["last"] = time.time()
        state["last_kind"] = kind
        self._save()

    def _mark_own(self, result: dict) -> dict:
        """记下自己发过的帖子 ID，自动评论时跳过，避免自评自。"""
        try:
            feed_id = str(_pick(result, "feed_id", "feedId", "id", default=""))
            if not feed_id:
                nested = _pick(result, "feed", "data", default={})
                if isinstance(nested, dict):
                    feed_id = str(_pick(nested, "feed_id", "feedId", "id", default=""))
            if feed_id:
                own = self.data.get("own_feeds")
                if not isinstance(own, list):
                    own = []
                    self.data["own_feeds"] = own
                if feed_id not in own:
                    own.insert(0, feed_id)
                    del own[60:]
                    self._save()
        except Exception:  # noqa: BLE001 - 记录失败不影响发帖结果
            pass
        return result

    async def _tick_auto(self) -> None:
        """到点掷一次骰子：命中概率才让 AI 发帖 / 评论。"""
        if self._stop:
            return
        if not self._auto_live():
            if self.data.get("auto_next"):
                self.data["auto_next"] = 0
                self._save()
            return
        now = time.time()
        nxt = float(self.data.get("auto_next") or 0)
        interval = int(self._auto_settings().get("interval") or 60) * 60
        if not nxt:
            # 刚开开关：先排一个完整间隔，避免保存后立刻发一条
            self.data["auto_next"] = now + interval
            self._save()
            return
        if nxt > now:
            return
        self.data["auto_next"] = now + interval
        self._save()
        auto = self._auto_settings()
        if auto.get("post_on") and random.random() * 100 < float(auto.get("post_chance") or 0):
            try:
                await self._auto_post_once(auto)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - 自动任务失败只记录，不影响调度
                logger.warning(f"[qq_channel] 自动发帖失败：{e}")
                self._record("自动发帖", "AI 自动发帖", False, str(e))
        if auto.get("comment_on") and random.random() * 100 < float(
            auto.get("comment_chance") or 0
        ):
            try:
                await self._auto_comment_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[qq_channel] 自动评论失败：{e}")
                self._record("自动评论", "AI 自动评论", False, str(e))

    async def _auto_post_once(self, auto: dict) -> None:
        await self._ensure_login()
        prompt = str(auto.get("prompt") or "").strip()
        if prompt:
            title, content = await self._ai_post(prompt)
        else:
            title, content = await self._ai_interactive(f"{datetime.now():%m月%d日} 的社区日常")
        results = await self._publish_many(title, content)
        ok_rows = [r for r in results if r.get("ok")]
        if not ok_rows:
            first = next((r.get("error") for r in results if r.get("error")), "发帖失败")
            raise RuntimeError(str(first))
        detail = "；".join(
            f"{r.get('label')}：{r.get('share_url') or ('已发布' if r.get('ok') else '失败')}"
            for r in results
        )
        self._auto_hit("post")
        self._record("自动发帖", title, len(ok_rows) == len(results), _truncate(detail, 200))
        logger.info(
            f"[qq_channel] 自动发帖命中概率，已发布：{title}（成功 {len(ok_rows)}/{len(results)}）"
        )

    async def _auto_comment_once(self) -> None:
        await self._ensure_login()
        guild_id, channel_id = self._target()
        feeds = await self._cli_singleton().feeds(guild_id, channel_id, count=8)
        rows = [feed_fields(item) for item in (feeds.get("items") or []) if isinstance(item, dict)]
        seen = [str(x) for x in (self.data.get("auto_seen") or [])]
        own = {str(x) for x in (self.data.get("own_feeds") or [])}
        pick: dict | None = None
        for row in rows:
            feed_id = str(row.get("id") or "")
            if not feed_id or feed_id in seen or feed_id in own:
                continue
            if not str(row.get("create_time") or ""):
                continue
            pick = row
            break
        if pick is None:
            raise RuntimeError("最近 8 条帖子都评论过了，没有可评论的新帖")
        feed_id = str(pick.get("id") or "")
        content = await self._ai_comment(feed_id, "")
        meta = await self._feed_meta(feed_id)
        create_time = str(meta.get("create_time") or pick.get("create_time") or "")
        if not create_time:
            raise RuntimeError("拿不到帖子发布时间，这条先跳过")
        await self._cli_singleton().comment(feed_id, create_time, content)
        seen.insert(0, feed_id)
        del seen[120:]
        self.data["auto_seen"] = seen
        self._auto_hit("comment")
        self._record(
            "自动评论", f"{_truncate(pick.get('title') or feed_id, 40)}：{content}", True
        )
        logger.info(f"[qq_channel] 自动评论命中概率，已评论 {feed_id}")

    # ---------------- AI ----------------
    async def _ai_raw(self, prompt: str, system: str | None = None) -> str:
        """system=None 用发帖提示词；system="" 表示完全交给 AstrBot 自己的人格，不覆盖。"""
        try:
            provider = await self.context.get_using_provider_async()
        except Exception as e:
            raise RuntimeError(f"取对话模型失败：{e}") from e
        if provider is None:
            raise RuntimeError("AstrBot 里还没有可用的对话模型，请先在「服务提供商」里配一个")
        style = str(self._settings().get("ai_style") or "").strip()
        if system is None:
            sys_prompt = AI_SYSTEM
        else:
            sys_prompt = system
        if style and sys_prompt:
            sys_prompt += f"\n社区调性：{style}"
        try:
            if sys_prompt:
                resp = await provider.text_chat(prompt=prompt, system_prompt=sys_prompt)
            else:
                # 不传 system_prompt，AstrBot 会用它配置的人格与框架提示词
                resp = await provider.text_chat(prompt=prompt)
        except Exception as e:
            raise RuntimeError(f"模型调用失败：{e}") from e
        text = getattr(resp, "completion_text", "") or ""
        if not text.strip():
            raise RuntimeError("模型返回了空内容，换个说法再试一次")
        return text.strip()

    async def _ai_post(self, prompt: str) -> tuple[str, str]:
        if not (prompt or "").strip():
            raise RuntimeError("先说清楚想发什么，例如「周末活动预告」")
        raw = await self._ai_raw(f"请围绕下面的要求写一条腾讯频道帖子：\n{prompt}\n\n只输出 JSON。")
        return split_post(raw, _truncate(prompt, 20))

    async def _ai_interactive(self, topic: str) -> tuple[str, str]:
        brief = (
            f"主题：{topic}\n"
            "写一条能带动评论的社区互动帖：先用一句有画面感的开场，中间抛出 1 个具体、好回答的问题"
            "（或者一个二选一），最后用一句话邀请大家在评论区接龙。不要写活动规则、奖品和链接。"
        )
        raw = await self._ai_raw(f"{brief}\n\n只输出 JSON。")
        return split_post(raw, _truncate(topic, 20))

    async def _ai_comment(self, feed_id: str, prompt: str) -> str:
        meta = await self._feed_meta(feed_id)
        source = meta.get("content") or meta.get("title") or ""
        if not source:
            raise RuntimeError("没读到这条帖子的内容，先发「频道详情 <帖子ID>」确认一下")
        # 用人格：配置里填了提示词就用它，否则读 AstrBot 当前人格原文，只追加输出格式补丁
        custom = str(self._opt("ai_comment_prompt", "") or "").strip()
        if custom:
            system: str | None = custom
            persona_name = "自定义提示词"
        else:
            persona, persona_name = await self._persona_prompt()
            system = f"{persona}\n\n{COMMENT_FORMAT_RULE}" if persona else ""
        emphasis = str(prompt or "").strip()
        ask = ""
        if emphasis and emphasis not in ("自然接一句", "自然接一句话"):
            ask = f"\n这次特别想说：{emphasis}"
        brief = (
            f"下面这条腾讯频道帖子，你要在评论区留一句话。{('按你的人格和口吻来说。' if persona_name != '自定义提示词' else '')}\n"
            f"帖子标题：{_truncate(meta.get('title') or '(无标题)', 60)}\n"
            f"帖子正文：{_truncate(source, 400)}{ask}\n\n"
            "只回一句评论本身，不要标题、不要 JSON、不要引号、不要前缀。"
        )
        raw = await self._ai_raw(brief, system=system)
        text = clean_comment(raw, 80)
        if not text:
            raise RuntimeError("模型没给出能用的评论，再点一次试试")
        logger.info(f"[qq_channel] AI 评论（人格来源：{persona_name}）：{text}")
        return text

    async def _persona_prompt(self) -> tuple[str, str]:
        """读 AstrBot 当前使用的人格原文，取不到就返回空（表示不覆盖、交给框架默认）。"""
        pm = getattr(self.context, "persona_manager", None)
        if pm is None:
            return "", "AstrBot 默认"
        persona = None
        try:
            persona = await pm.get_default_persona_v3(None)
        except Exception:
            try:
                persona = pm.get_persona_v3_by_id(None)
            except Exception:
                persona = None
        if persona is None:
            return "", "AstrBot 默认"
        if isinstance(persona, dict):
            text = str(persona.get("system_prompt") or persona.get("prompt") or "").strip()
            name = str(persona.get("name") or "AstrBot 人格")
        else:
            text = str(getattr(persona, "system_prompt", "") or getattr(persona, "prompt", "") or "").strip()
            name = str(getattr(persona, "name", "") or "AstrBot 人格")
        return text, name

    # ---------------- 管理员 ----------------
    def _admin_ids(self) -> list[str]:
        ids = [str(x).strip() for x in (self.data.get("admins") or []) if str(x).strip()]
        extra = self._opt("extra_admins", []) or []
        if isinstance(extra, str):
            extra = [x.strip() for x in re.split(r"[,，\s]+", extra)]
        for item in extra:
            text = str(item).strip()
            if text and text not in ids:
                ids.append(text)
        return ids

    @staticmethod
    def _sender_ids(event: AstrMessageEvent) -> set[str]:
        out: set[str] = set()
        try:
            sender = event.get_sender_id()
        except Exception:
            sender = None
        if sender:
            out.add(str(sender).strip())
        umo = getattr(event, "unified_msg_origin", None)
        if isinstance(umo, str) and umo.strip():
            out.add(umo.strip())
        return {v for v in out if v}

    def _is_admin(self, event: AstrMessageEvent) -> bool:
        ids = self._admin_ids()
        senders = self._sender_ids(event)
        if ids:
            lower = {i.lower() for i in ids}
            if any(s.lower() in lower for s in senders):
                return True
        # 配置里列了管理员时，平台自带的管理员身份同样放行
        try:
            return bool(event.is_admin())
        except Exception:
            return False

    # ---------------- 指令权限 ----------------
    # 三档：read 谁都能用、write 按配置、danger 默认只给管理员
    _CMD_LEVEL = {
        "帮助": "read",
        "状态": "read",
        "列表": "read",
        "帖子": "read",
        "详情": "read",
        "AI预览": "read",
        "登录": "write",
        "登录完成": "write",
        "发帖": "write",
        "评论": "write",
        "点赞": "write",
        "取消赞": "write",
        "AI": "write",
        "ai": "write",
        "AI评论": "write",
        "互动": "write",
        "绑定": "danger",
        "设置": "danger",
        "删帖": "danger",
        "禁言": "danger",
        "解禁": "danger",
        "踢人": "danger",
    }

    @staticmethod
    def _as_bool(value: Any, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, str):
            return value.strip().lower() not in ("", "0", "false", "no", "off", "关", "否")
        return bool(value)

    def _flag(self, key: str, default: bool = False) -> bool:
        return self._as_bool(self._opt(key, default), default)

    def _perm_level(self, scope: str, action: str) -> str:
        if scope == "定时":
            return "read" if action in ("AI预览", "任务") else "danger"
        if scope == "定时开关":
            return "write"
        return self._CMD_LEVEL.get(action, "write")

    def _perm_ok(self, event: AstrMessageEvent, level: str) -> bool:
        if level == "read":
            return True
        if level == "danger":
            return self._is_admin(event) or self._flag("commands_open_danger", False)
        return self._is_admin(event) or not self._flag("commands_admin_only", False)

    @staticmethod
    def _perm_hint(level: str) -> str:
        if level == "danger":
            return (
                "这条指令涉及删帖、禁言、踢人或改发帖位置，默认只给管理员。\n"
                "要开放就在插件配置里打开「危险指令对所有人开放」，"
                "或把账号加进「额外管理员」。"
            )
        return (
            "发帖、评论这类指令现在限定管理员。\n"
            "要放开就在插件配置里关掉「发帖指令仅管理员」。"
        )

    def _perm_block(self, event: AstrMessageEvent, level: str) -> str:
        return "" if self._perm_ok(event, level) else self._perm_hint(level)

    def _whitelist(self) -> list[str]:
        raw = self._opt("commands_whitelist", []) or []
        if isinstance(raw, str):
            raw = re.split(r"[,，\s]+", raw)
        return [str(x).strip() for x in raw if str(x).strip()]

    def _whitelist_ok(self, event: AstrMessageEvent) -> bool:
        """白名单为空表示不限制；填了则只在这些会话里响应。"""
        allow = self._whitelist()
        if not allow:
            return True
        keys = {k.lower() for k in self._sender_ids(event)}
        for attr in ("get_group_id", "get_guild_id"):
            fn = getattr(event, attr, None)
            if not callable(fn):
                continue
            try:
                got = fn()
            except Exception:
                got = None
            if got:
                keys.add(str(got).strip().lower())
        for item in allow:
            low = item.lower()
            for key in keys:
                if low == key:
                    return True
                # 短 ID（群号、sender）与完整 UMO 互相包含，短的太短就不参与包含比较
                if len(key) >= 3 and (low in key or key in low):
                    return True
        return False

    # ---------------- 文本工具 ----------------
    @staticmethod
    def _clean(raw: str) -> str:
        text = str(raw or "")
        text = re.sub(r"^\s*(\[At:[^\]]*\]|\[CQ:at,[^\]]*\])\s*", "", text)
        return text.strip()

    @staticmethod
    def _raw_text(event: AstrMessageEvent) -> str:
        obj = getattr(event, "message_obj", None)
        raw = getattr(obj, "raw_message", None)
        parts = [str(getattr(event, "message_str", "") or "")]
        for attr in ("content", "raw_content"):
            value = getattr(raw, attr, None) if raw is not None else None
            if isinstance(value, str):
                parts.append(value)
        return "\n".join(p for p in parts if p)

    # ---------------- LLM 工具（让 AI 自己调用频道能力） ----------------
    def _llm_enabled(self) -> bool:
        value = self._opt("enable_llm_tools", True)
        if value is None:
            return True
        if isinstance(value, str):
            return value.strip().lower() not in ("", "0", "false", "no", "off", "关", "否")
        return bool(value)

    def _llm_write_admin_only(self) -> bool:
        value = self._opt("llm_tools_admin_only", True)
        if value is None:
            return True
        if isinstance(value, str):
            return value.strip().lower() not in ("0", "false", "no", "off", "关", "否")
        return bool(value)

    def _llm_block(self, event: AstrMessageEvent, write: bool = False, danger: bool = False) -> str:
        """工具前置检查：白名单 / 配置关闭 / 权限不足时返回提示语，空串表示放行。"""
        if not self._whitelist_ok(event):
            return "当前会话不在频道管家的可用范围里（插件配置「可用会话白名单」）"
        if not self._llm_enabled():
            return "频道工具已在插件配置里关掉了（「启用 LLM 工具」），让管理员打开后再试"
        if danger and not self._perm_ok(event, "danger"):
            return self._perm_hint("danger")
        if write:
            need_admin = self._llm_write_admin_only() or self._flag("commands_admin_only", False)
            if need_admin and not self._is_admin(event):
                return (
                    "只有管理员才能让 AI 发帖、评论、点赞、删帖或改绑定。"
                    "需要的话让管理员把你的账号加进「额外管理员」，或关掉「AI 写操作仅管理员」"
                )
        return ""

    def _llm_record(self, kind: str, title: str, ok: bool, message: str = "") -> None:
        """写操作记录，记录失败不影响工具返回结果。"""
        try:
            self._record(kind, title, ok, message)
        except Exception:  # noqa: BLE001
            pass
    @filter.llm_tool(name="qq_channel_status")
    async def llm_status(self, event: AstrMessageEvent):
        """查看腾讯频道管家当前状态：有没有登录、绑定的是哪个频道和版块、CLI 版本。
        用户问「频道登录了吗」「现在绑的是哪个频道」时调用。
        """
        blocked = self._llm_block(event)
        if blocked:
            return blocked
        try:
            return await self._cmd_status()
        except CLIError as e:
            return f"查询失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"查询失败：{e}"

    @filter.llm_tool(name="qq_channel_guilds")
    async def llm_guilds(self, event: AstrMessageEvent, guild_id: str = ""):
        """列出腾讯频道，或列出某个频道下面的版块。

        Args:
            guild_id(str): 频道ID。留空就列出我加入/创建的所有频道；填了就列出这个频道的版块（含版块ID）
        """
        blocked = self._llm_block(event)
        if blocked:
            return blocked
        try:
            if guild_id.strip():
                channels = await self._channels_cached(guild_id.strip())
                if not channels:
                    return f"频道 {guild_id.strip()} 下没读到版块，确认ID对不对"
                lines = [f"频道 {guild_id.strip()} 的版块："]
                for chan in channels:
                    cid = str(_pick(chan, "channel_id", "channelId", "id", default=""))
                    name = str(_pick(chan, "channel_name", "name", "channelName", default=""))
                    lines.append(f"· {name or '(未命名)'}  ID {cid}")
                return "\n".join(lines)
            guilds = await self._guilds_cached()
            if not guilds:
                return "没读到频道列表，可能还没登录：让用户发「频道登录」扫码"
            lines = ["我加入/创建的腾讯频道："]
            for item in guilds:
                gid = str(_pick(item, "guild_id", "id", default=""))
                name = str(_pick(item, "name", "guild_name", default=""))
                lines.append(f"· {name or '(未命名)'}  ID {gid}")
            return "\n".join(lines)
        except CLIError as e:
            return f"读取失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"读取失败：{e}"

    @filter.llm_tool(name="qq_channel_feeds")
    async def llm_feeds(self, event: AstrMessageEvent, count: int = 10, page: int = 1):
        """读取当前绑定版块里的帖子（标题、帖子ID、作者、点赞数、评论数）。
        想评论、点赞、删帖之前先用这个工具拿帖子ID。帖子多时用 page 往后翻。

        Args:
            count(int): 每页读几条，1~20，默认 10
            page(int): 第几页，从 1 开始，默认 1；返回里 has_more 为真说明还有更早的
        """
        blocked = self._llm_block(event)
        if blocked:
            return blocked
        try:
            await self._ensure_login()
            guild_id, channel_id = self._target()
            try:
                num = max(1, min(20, int(count or 10)))
            except (TypeError, ValueError):
                num = 10
            try:
                pg = max(1, min(9, int(page or 1)))
            except (TypeError, ValueError):
                pg = 1
            data = await self._feeds_page(guild_id, channel_id, pg, num)
            feeds = data.get("items") or []
            if not feeds:
                if pg > 1:
                    return f"第 {pg} 页没有帖子了，从第 1 页重新开始（page=1）"
                return "这个版块最近没有帖子"
            st = self._settings()
            lines = [
                f"{st.get('channel_name') or channel_id or '频道'} 第 {data.get('page') or pg} 页，"
                f"共 {len(feeds)} 条："
            ]
            for item in feeds:
                f = feed_fields(item)
                lines.append(
                    f"· {_truncate(f['title'] or f['content'] or '(无标题)', 30)}"
                    f" | 帖子ID {f['id'] or '-'} | {f['author'] or '未知'} | "
                    f"{f['create_text'] or '-'} | 赞 {f['likes']} | 评论 {f['comments']}"
                )
            if data.get("has_more"):
                lines.append(f"has_more: 还有更早的帖子，用 page={int(data.get('page') or pg) + 1} 继续读")
            else:
                lines.append("has_more: false，已经到最后一页")
            return "\n".join(lines)
        except CLIError as e:
            return f"读取失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"读取失败：{e}"

    @filter.llm_tool(name="qq_channel_post")
    async def llm_post(self, event: AstrMessageEvent, content: str = "", title: str = ""):
        """用扫码登录的账号在腾讯频道里发一条新帖子。

        Args:
            content(str): 帖子正文，可以用 Markdown
            title(str): 帖子标题；短贴可以留空
        """
        blocked = self._llm_block(event, write=True)
        if blocked:
            return blocked
        if not str(content or "").strip():
            return "正文是空的，没法发帖"
        try:
            await self._ensure_login()
            results = await self._publish_many(str(title or ""), str(content))
            ok_rows = [r for r in results if r.get("ok")]
            detail = "；".join(
                f"{r.get('label')}：{r.get('share_url') or ('已发布' if r.get('ok') else r.get('error'))}"
                for r in results
            )
            self._llm_record("发帖", str(title or content)[:20], bool(ok_rows), _truncate(detail, 200) or "已发布")
            text = self._publish_reply(f"已发帖：{title or '(短贴)'}", results)
            return text
        except CLIError as e:
            return f"发帖失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"发帖失败：{e}"

    @filter.llm_tool(name="qq_channel_ai_post")
    async def llm_ai_post(self, event: AstrMessageEvent, topic: str = "", interactive: bool = False):
        """让插件自带的写作 AI 写一篇帖子并直接发出去（适合公告、活动预告、互动话题）。

        Args:
            topic(str): 主题或要求，例如「周末活动预告，语气活泼」
            interactive(bool): 是否写成引导大家回复的互动帖
        """
        blocked = self._llm_block(event, write=True)
        if blocked:
            return blocked
        if not str(topic or "").strip():
            return "得先给个主题，AI 才知道写什么"
        try:
            await self._ensure_login()
            if interactive:
                title, content = await self._ai_interactive(str(topic))
            else:
                title, content = await self._ai_post(str(topic))
            results = await self._publish_many(title, content)
            ok_rows = [r for r in results if r.get("ok")]
            detail = "；".join(
                f"{r.get('label')}：{r.get('share_url') or ('已发布' if r.get('ok') else r.get('error'))}"
                for r in results
            )
            self._llm_record("AI", title, bool(ok_rows), _truncate(detail, 200) or "已发布")
            return self._publish_reply(f"AI 写好并发出了：{title}", results)
        except CLIError as e:
            return f"发帖失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"发帖失败：{e}"

    @filter.llm_tool(name="qq_channel_comment")
    async def llm_comment(self, event: AstrMessageEvent, feed_id: str = "", content: str = ""):
        """给某一条帖子发评论。帖子ID要先用 qq_channel_feeds 查出来。

        Args:
            feed_id(str): 帖子ID
            content(str): 评论内容，一两句话就够
        """
        blocked = self._llm_block(event, write=True)
        if blocked:
            return blocked
        feed_id = str(feed_id or "").strip()
        content = str(content or "").strip()
        if not feed_id or not content:
            return "帖子ID和评论内容都要有"
        try:
            await self._ensure_login()
            meta = await self._feed_meta(feed_id)
            create_time = str(meta.get("create_time") or "")
            if not create_time:
                return "拿不到这条帖子的发布时间，暂时不能评论"
            await self._cli_singleton().comment(feed_id, create_time, content)
            self._llm_record("评论", f"{feed_id}：{content}", True)
            return f"已评论 {feed_id}：{_truncate(content, 40)}"
        except CLIError as e:
            return f"评论失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"评论失败：{e}"

    @filter.llm_tool(name="qq_channel_like")
    async def llm_like(self, event: AstrMessageEvent, feed_id: str = "", unlike: bool = False):
        """给帖子点赞，或者取消点赞。

        Args:
            feed_id(str): 帖子ID
            unlike(bool): 传 true 表示取消点赞，默认是点赞
        """
        blocked = self._llm_block(event, write=True)
        if blocked:
            return blocked
        feed_id = str(feed_id or "").strip()
        if not feed_id:
            return "得先给帖子ID"
        try:
            await self._ensure_login()
            st = self._settings()
            await self._cli_singleton().like_feed(
                feed_id,
                str(st.get("guild_id") or ""),
                str(st.get("channel_id") or ""),
                action=3 if unlike else 1,
            )
            word = "取消点赞" if unlike else "点赞"
            self._llm_record(word, feed_id, True)
            return f"已{word}：{feed_id}"
        except CLIError as e:
            return f"操作失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"操作失败：{e}"

    @filter.llm_tool(name="qq_channel_delete")
    async def llm_delete(self, event: AstrMessageEvent, feed_id: str = ""):
        """删除一条帖子（只有管理员能做）。删之前最好先跟用户确认一次。

        Args:
            feed_id(str): 要删除的帖子ID
        """
        blocked = self._llm_block(event, write=True, danger=True)
        if blocked:
            return blocked
        feed_id = str(feed_id or "").strip()
        if not feed_id:
            return "得先给帖子ID"
        try:
            await self._ensure_login()
            guild_id, channel_id = self._target()
            meta = await self._feed_meta(feed_id)
            create_time = str(meta.get("create_time") or "")
            if not create_time:
                return "拿不到这条帖子的发布时间，删不了"
            await self._cli_singleton().delete_feed(feed_id, guild_id, channel_id, create_time)
            self._llm_record("删帖", feed_id, True)
            return f"已删除帖子 {feed_id}"
        except CLIError as e:
            return f"删帖失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"删帖失败：{e}"

    @filter.llm_tool(name="qq_channel_bind")
    async def llm_bind(self, event: AstrMessageEvent, guild_id: str = "", channel_id: str = ""):
        """把插件绑定到某个频道（和版块），绑定之后才能发帖。

        Args:
            guild_id(str): 频道ID，可以先用 qq_channel_guilds 查
            channel_id(str): 版块ID，留空会自动挑「全部」版块
        """
        blocked = self._llm_block(event, write=True, danger=True)
        if blocked:
            return blocked
        guild_id = str(guild_id or "").strip()
        channel_id = str(channel_id or "").strip()
        if not guild_id:
            return "得先给频道ID"
        try:
            await self._ensure_login()
            return await self._cmd_bind(event, f"{guild_id} {channel_id}".strip())
        except CLIError as e:
            return f"绑定失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"绑定失败：{e}"

    # ---------------- 指令入口 ----------------
    @filter.regex(CMD_RE)
    async def on_command(self, event: AstrMessageEvent):
        """不带命令前缀也能用：直接发「频道发帖 标题|正文」即可，等价于加前缀的写法。"""
        if getattr(event, "is_at_or_wake_command", False):
            # 带前缀的消息交给上面的标准指令，避免同一条被执行两次
            return
        raw = self._clean(event.get_message_str())
        if not raw:
            return
        try:
            async for item in self._dispatch(event, raw):
                yield item
        except CLIError as e:
            self._last_error = str(e)
            event.stop_event()
            yield event.plain_result(f"频道操作失败：{self._cli_error_text(e)}")
        except RuntimeError as e:
            event.stop_event()
            yield event.plain_result(str(e))
        except Exception as e:
            logger.error(f"[qq_channel] 指令执行失败：{e}", exc_info=True)
            event.stop_event()
            yield event.plain_result(f"出错了：{e}")

    # ---------------- 标准指令（面板里一行一条，各带说明）----------------
    def _register_commands():
        """每条「频道xx」单独注册，面板才能一条一条列出来。"""

        for idx, (name, desc) in enumerate(COMMANDS, 1):

            async def _entry(self, event: AstrMessageEvent, text: GreedyStr = ""):
                raw = self._clean(event.get_message_str())
                if not raw:
                    return
                try:
                    async for item in self._dispatch(event, raw):
                        yield item
                except CLIError as e:
                    self._last_error = str(e)
                    event.stop_event()
                    yield event.plain_result(f"频道操作失败：{self._cli_error_text(e)}")
                except RuntimeError as e:
                    event.stop_event()
                    yield event.plain_result(str(e))
                except Exception as e:  # noqa: BLE001
                    logger.error(f"[qq_channel] 指令执行失败：{e}", exc_info=True)
                    event.stop_event()
                    yield event.plain_result(f"出错了：{e}")

            _entry.__doc__ = desc
            _entry.__name__ = f"cmd_{idx:02d}"
            _entry.__qualname__ = f"QQChannelPlugin.cmd_{idx:02d}"
            filter.command(name)(_entry)

    _register_commands()

    async def _dispatch(self, event: AstrMessageEvent, raw: str):
        if not self._whitelist_ok(event):
            return
        match = re.match(
            r"^频道\s*(帮助|登录完成|登录|状态|列表|绑定|设置|发帖|帖子|详情|删帖|点赞|取消赞|评论"
            r"|AI预览|AI评论|AI|ai|互动|禁言|解禁|踢人)\s*(.*)$",
            raw,
            re.S,
        )
        if match:
            action = match.group(1)
            rest = match.group(2).strip()
            blocked = self._perm_block(event, self._perm_level("频道", action))
            if blocked:
                event.stop_event()
                yield event.plain_result(blocked)
                return
            if action == "帮助":
                event.stop_event()
                yield event.plain_result(self._help_text())
                return
            if action in ("登录", "登录完成"):
                event.stop_event()
                async for item in self._cmd_login(event, poll=(action == "登录完成")):
                    yield item
                return
            if action == "状态":
                event.stop_event()
                yield event.plain_result(await self._cmd_status())
                return
            if action == "列表":
                event.stop_event()
                yield event.plain_result(await self._cmd_list())
                return
            if action in ("绑定", "设置"):
                event.stop_event()
                yield event.plain_result(await self._cmd_bind(event, rest))
                return
            if action == "帖子":
                event.stop_event()
                yield event.plain_result(await self._cmd_feeds(rest, event))
                return
            if action == "详情":
                event.stop_event()
                yield event.plain_result(await self._cmd_detail(rest))
                return
            if action == "删帖":
                event.stop_event()
                yield event.plain_result(await self._cmd_delete(event, rest))
                return
            if action in ("点赞", "取消赞"):
                event.stop_event()
                yield event.plain_result(await self._cmd_like(event, rest, action == "点赞"))
                return
            if action == "评论":
                event.stop_event()
                yield event.plain_result(await self._cmd_comment(event, rest))
                return
            if action in ("AI预览", "AI", "ai"):
                event.stop_event()
                yield event.plain_result(
                    await self._cmd_ai(event, rest, publish=(action != "AI预览"))
                )
                return
            if action == "AI评论":
                event.stop_event()
                yield event.plain_result(await self._cmd_ai_comment(event, rest))
                return
            if action == "互动":
                event.stop_event()
                yield event.plain_result(await self._cmd_interactive(event, rest))
                return
            if action == "发帖":
                event.stop_event()
                yield event.plain_result(await self._cmd_post(event, rest))
                return
            if action in ("禁言", "解禁", "踢人"):
                event.stop_event()
                yield event.plain_result(await self._cmd_member(event, action, rest))
                return

        match = re.match(r"^定时\s*(发帖|AI预览|AI|ai|任务)\s*(.*)$", raw, re.S)
        if match:
            action = match.group(1)
            rest = match.group(2).strip()
            blocked = self._perm_block(event, self._perm_level("定时", action))
            if blocked:
                event.stop_event()
                yield event.plain_result(blocked)
                return
            event.stop_event()
            if action == "任务":
                yield event.plain_result(self._cmd_tasks())
                return
            yield event.plain_result(await self._cmd_add_task(event, rest, ai=(action != "发帖")))
            return

        match = re.match(r"^(删除定时|暂停定时|恢复定时)\s*(\S+)?\s*$", raw)
        if match:
            blocked = self._perm_block(event, self._perm_level("定时开关", match.group(1)))
            if blocked:
                event.stop_event()
                yield event.plain_result(blocked)
                return
            event.stop_event()
            yield event.plain_result(self._cmd_task_toggle(match.group(1), match.group(2) or ""))
            return

    # ---------------- 指令实现 ----------------
    def _help_text(self) -> str:
        return (
            "腾讯频道管家 · 指令\n"
            "【登录】频道登录 —— 出二维码，扫码授权；扫完发「频道登录完成」\n"
            "频道状态 —— CLI 版本、登录状态、绑定的频道\n"
            "频道列表 —— 我加入的频道与版块（带 ID）\n"
            "频道绑定 <频道ID> [版块ID] —— 记住默认发帖位置（管理员）\n"
            "\n【帖子】\n"
            "频道发帖 标题|正文 —— 有标题按长贴发（Markdown），没标题按短贴发\n"
            "频道帖子 —— 看最近帖子（带帖子ID）；频道帖子 2 / 频道帖子 下一页 往后翻\n"
            "频道详情 <帖子ID> —— 看一条帖子\n"
            "频道评论 <帖子ID> <内容> / 频道AI评论 <帖子ID> <要求>\n"
            "频道点赞 <帖子ID> / 频道取消赞 <帖子ID>\n"
            "频道删帖 <帖子ID> —— 删帖（管理员）\n"
            "频道AI <要求> / 频道AI预览 <要求> / 频道互动 <主题>\n"
            "\n【成员】频道禁言 <昵称或用户ID> [10分] / 频道解禁 / 频道踢人（管理员）\n"
            "【定时】定时发帖 每天 09:00 标题|正文 / 定时AI 每周一 09:00 <主题>\n"
            "定时任务 / 删除定时 <ID> / 暂停定时 <ID> / 恢复定时 <ID>\n"
            "时间写法：每天 09:00、每周五 20:30、2026-12-13 09:00、每隔 2小时\n"
            "以上直接发即可，不用加前缀；加了 / 也认。\n"
            "删帖、禁言、踢人、绑定、加定时任务默认仅管理员，可在插件配置里调整。"
        )

    async def _cmd_login(self, event: AstrMessageEvent, poll: bool):
        cli = self._cli_singleton()
        if not cli.available:
            yield event.plain_result(
                "没找到 tencent-channel-cli，先装：\n"
                "npm install -g tencent-channel-cli\n"
                "装完在插件配置里确认「CLI 路径」，或直接重试。"
            )
            return
        if poll:
            # poll-token 会一直挂着等扫码，所以只等一小会儿，最终以 login status 为准
            try:
                await cli.login_poll(timeout=20)
            except CLIError:
                pass
            try:
                logged = await cli.login_status()
            except CLIError as e:
                yield event.plain_result(f"读登录状态失败：{e}")
                return
            if logged:
                self._record("登录", "扫码授权", True)
                yield event.plain_result("登录成功，现在可以发帖了。先发「频道列表」看频道。")
            else:
                yield event.plain_result(
                    "还没拿到授权。确认手机上点了「同意」，再发一次「频道登录完成」。"
                )
            return
        if await cli.login_status():
            yield event.plain_result(
                "已经登录过了，可以直接发帖。\n要换账号，先在服务器上执行："
                "tencent-channel-cli login --yes"
            )
            return
        qr_dir = self.data_dir / "login"
        qr_dir.mkdir(parents=True, exist_ok=True)
        qr_path = str(qr_dir / "login-qrcode.png")
        data = await cli.login_start(qr_path)
        uri = str(_pick(data, "verification_uri", "verificationUri", "login_url", default=""))
        expires = _pick(data, "expires_in_s", "expires_in", default=0)
        path = str(_pick(data, "qrcode_path", "qrcodePath", default=qr_path))
        lines = ["用手机 QQ 扫下面这张二维码授权腾讯频道"]
        if uri:
            lines.append(f"或在手机上打开：{uri}")
        if expires:
            try:
                lines.append(f"有效期约 {max(1, int(expires) // 60)} 分钟")
            except (TypeError, ValueError):
                pass
        lines.append("扫完点「同意」后，回来发「频道登录完成」。")
        yield event.plain_result("\n".join(lines))
        target = path if Path(path).is_file() else qr_path
        if Path(target).is_file():
            yield event.image_result(str(target))

    async def _cmd_status(self) -> str:
        cli = self._cli_singleton()
        st = self._settings()
        lines = ["腾讯频道管家 · 状态"]
        if not cli.available:
            lines.append("CLI：未找到（npm install -g tencent-channel-cli）")
            return "\n".join(lines)
        lines.append(f"CLI：{cli.path}")
        try:
            info = await cli.probe()
            lines.append(f"版本：{info.get('version') or '未知'}")
        except CLIError as e:
            lines.append(f"版本读取失败：{e}")
        logged = False
        try:
            logged = await cli.login_status()
        except CLIError as e:
            lines.append(f"登录状态读取失败：{e}")
        lines.append(f"登录：{'已登录' if logged else '未登录（发「频道登录」）'}")
        targets = self._targets()
        if targets:
            first = targets[0]
            lines.append(
                f"绑定：{first.get('guild_name') or '-'} / {first.get('channel_name') or '-'}"
            )
            lines.append(f"  频道 {first.get('guild_id')} · 版块 {first.get('channel_id') or '-'}")
            if len(targets) > 1:
                lines.append(f"发帖位置：共 {len(targets)} 个")
                for item in targets[1:6]:
                    lines.append(f"  · {self._target_label(item)}")
                if len(targets) > 6:
                    lines.append(f"  …… 还有 {len(targets) - 6} 个")
        else:
            lines.append("绑定：未绑定（发「频道列表」再「频道绑定」）")
        self._tasks_sync()
        tasks = self.data.get("tasks") or []
        lines.append(
            f"定时任务：{len(tasks)} 个（启用 {len([t for t in tasks if t.get('enabled', True)])}）"
        )
        if self._last_error:
            lines.append(f"最近一次报错：{self._last_error}")
        return "\n".join(lines)

    async def _cmd_list(self) -> str:
        await self._ensure_login()
        guilds = await self._guilds_cached()
        if not guilds:
            return "这个账号还没有加入任何腾讯频道"
        current = str(self._settings().get("guild_id") or "")
        lines = ["我加入的腾讯频道："]
        for guild in guilds[:10]:
            gid = str(_pick(guild, "guild_id", "guildId", "id", default=""))
            name = str(_pick(guild, "guild_name", "name", "guildName", default=""))
            mark = " ← 已绑定" if gid == current else ""
            lines.append(f"· {name or '(无名)'}  {gid}{mark}")
        if len(guilds) > 10:
            lines.append(f"…… 还有 {len(guilds) - 10} 个")
        target = current or str(_pick(guilds[0], "guild_id", "guildId", "id", default=""))
        if target:
            try:
                channels = await self._channels_cached(target)
            except CLIError as e:
                lines.append(f"版块读取失败：{e}")
                channels = []
            if channels:
                feed_id, _ = self._feed_channel(channels)
                lines.append(f"「{target}」的版块：")
                for chan in channels[:12]:
                    cid = str(_pick(chan, "channel_id", "channelId", "id", default=""))
                    cname = str(_pick(chan, "channel_name", "name", "channelName", default=""))
                    tip = ""
                    if cid == feed_id:
                        tip = "  ← 发帖用这个"
                    elif cname.startswith("空间"):
                        tip = "  （空间版块，不能直接发帖）"
                    lines.append(f"    {cname or '(无名)'}  {cid}{tip}")
        lines.append("发「频道绑定 <频道ID> <版块ID>」记住发帖位置；发帖请选「全部」版块。")
        return "\n".join(lines)

    async def _cmd_bind(self, event: AstrMessageEvent, rest: str) -> str:
        if not self._perm_ok(event, "danger"):
            return self._perm_hint("danger")
        parts = [p for p in re.split(r"[\s,，]+", rest.strip()) if p]
        if not parts:
            return "用法：频道绑定 <频道ID> [版块ID]"
        guild_id = parts[0]
        channel_id = parts[1] if len(parts) > 1 else ""
        await self._ensure_login()
        cli = self._cli_singleton()
        st = self._settings()
        guild_name = ""
        try:
            info = await cli.guild_info(guild_id)
            guild_name = str(_pick(info, "guild_name", "name", default=""))
        except CLIError:
            guild_name = ""
        try:
            channels = await self._channels_cached(guild_id, force=True)
        except CLIError as e:
            return f"读不到这个频道的版块：{e}"
        if not channel_id:
            if not channels:
                return "这个频道没有可用版块，请手动带版块 ID：频道绑定 <频道ID> <版块ID>"
            # 官方要求发帖落在「全部」（帖子广场）版块，默认就绑它
            channel_id, _ = self._feed_channel(channels)
            if not channel_id:
                channel_id = str(_pick(channels[0], "channel_id", "channelId", "id", default=""))
        channel_name = ""
        for chan in channels:
            cid = str(_pick(chan, "channel_id", "channelId", "id", default=""))
            if cid == channel_id:
                channel_name = str(_pick(chan, "channel_name", "name", "channelName", default=""))
                break
        self._set_targets(
            [
                {
                    "guild_id": guild_id,
                    "channel_id": channel_id,
                    "guild_name": guild_name,
                    "channel_name": channel_name,
                }
            ]
        )
        tip = ""
        feed_id, feed_name = self._feed_channel(channels)
        if channel_name.startswith("空间") or (channel_name and not feed_name):
            tip = f"\n提醒：发帖要用「全部」版块（ID {feed_id or '-'}），空间版块会报 10046"
        return (
            f"已绑定：{guild_name or guild_id} / {channel_name or channel_id}\n"
            f"频道 {guild_id} · 版块 {channel_id}{tip}"
        )

    @staticmethod
    def _publish_reply(head: str, results: list[dict]) -> str:
        """把多位置发布结果拼成一句回复：一个位置保持原文案，多个位置逐条列出。"""
        if len(results) == 1:
            row = results[0]
            if row.get("ok"):
                text = head
                if row.get("share_url"):
                    text += f"\n{row['share_url']}"
                if row.get("note"):
                    text += f"\n（{row['note']}）"
                return text
            return f"发布失败：{row.get('error') or '未知错误'}"
        ok = [r for r in results if r.get("ok")]
        bad = [r for r in results if not r.get("ok")]
        lines = [f"{head}（发到 {len(ok)}/{len(results)} 个位置）"]
        for row in ok:
            line = f"· {row.get('label')}：{row.get('share_url') or '已发布'}"
            if row.get("note"):
                line += f"（{row['note']}）"
            lines.append(line)
        for row in bad:
            lines.append(f"· {row.get('label')}：失败 - {row.get('error')}")
        return "\n".join(lines)

    async def _cmd_post(self, event: AstrMessageEvent, rest: str) -> str:
        if not rest.strip():
            return "用法：频道发帖 标题|正文（只用竖线；不写标题就直接是短贴）"
        if "|" in rest:
            title, content = rest.split("|", 1)
        else:
            title, content = "", rest
        await self._ensure_login()
        results = await self._publish_many(title, content)
        if len(results) == 1 and not results[0].get("ok"):
            raise CLIError(str(results[0].get("error") or "发帖失败"))
        self._record("发帖", title or content[:20], any(r.get("ok") for r in results),
                     _truncate("；".join(
                         f"{r.get('label')}：{r.get('share_url') or ('已发布' if r.get('ok') else r.get('error'))}"
                         for r in results), 200))
        return self._publish_reply(f"已发帖：{title or '(短贴)'}", results)

    async def _cmd_feeds(self, rest: str = "", event: AstrMessageEvent | None = None) -> str:
        await self._ensure_login()
        st = self._settings()
        guild_id, channel_id = self._target()
        pos = self.data.setdefault("feed_pos", {})
        holder = str(getattr(event, "unified_msg_origin", "") or "default")
        arg = rest.strip()
        page = 1
        if arg:
            if arg in ("下一页", "下页", "next", "+", "更多"):
                page = int(pos.get(holder) or 1) + 1
            else:
                digits = re.sub(r"\D", "", arg)
                page = int(digits) if digits else 1
        data = await self._feeds_page(guild_id, channel_id, page, 10)
        page = int(data.get("page") or page)
        feeds = data.get("items") or []
        pos[holder] = page
        self._save_soon()
        if not feeds:
            if page > 1:
                return f"第 {page} 页没有帖子了，发「频道帖子」回到第一页"
            return "这个版块最近没有帖子"
        lines = [f"{st.get('channel_name') or channel_id or '频道'} 帖子 · 第 {page} 页："]
        for item in feeds:
            f = feed_fields(item)
            lines.append(
                f"· {_truncate(f['title'] or f['content'] or '(无标题)', 30)}"
                f"\n  {f['author'] or '未知作者'} · {f['create_text'] or '-'}"
                f" · 赞 {f['likes']} · 评论 {f['comments']}"
                f"\n  帖子ID {f['id'] or '-'}"
            )
        lines.append("详情：频道详情 <帖子ID>；删帖：频道删帖 <帖子ID>")
        if data.get("has_more"):
            lines.append(f"本页 {len(feeds)} 条，还有更早的：发「频道帖子 {page + 1}」或「频道帖子 下一页」")
        else:
            lines.append(f"本页 {len(feeds)} 条，已经是最后一页")
        return "\n".join(lines)

    async def _cmd_detail(self, rest: str) -> str:
        feed_id = rest.strip().split()[0] if rest.strip() else ""
        if not feed_id:
            return "用法：频道详情 <帖子ID>（先发「频道帖子」查）"
        await self._ensure_login()
        f = await self._feed_meta(feed_id)
        if not f.get("id") and not f.get("content"):
            return "没读到这条帖子，确认帖子 ID 对不对"
        return "\n".join(
            [
                f"标题：{f.get('title') or '(无)'}",
                f"作者：{f.get('author') or '-'} · {f.get('create_text') or '-'}",
                f"赞 {f.get('likes')} · 评论 {f.get('comments')}",
                "",
                _truncate(f.get("content") or "", 500),
                "",
                f"帖子ID {feed_id}（评论：频道评论 {feed_id} <内容>）",
            ]
        )

    async def _cmd_delete(self, event: AstrMessageEvent, rest: str) -> str:
        if not self._perm_ok(event, "danger"):
            return self._perm_hint("danger")
        parts = rest.strip().split()
        if not parts:
            return "用法：频道删帖 <帖子ID>"
        feed_id = parts[0]
        await self._ensure_login()
        guild_id, channel_id = self._target()
        create_time = parts[1] if len(parts) > 1 else ""
        if not create_time:
            meta = await self._feed_meta(feed_id)
            create_time = str(meta.get("create_time") or "")
        if not create_time:
            return "拿不到这条帖子的发布时间，请补上：频道删帖 <帖子ID> <发布时间>"
        await self._cli_singleton().delete_feed(feed_id, guild_id, channel_id, create_time)
        self._record("删帖", feed_id, True)
        return f"已删除帖子 {feed_id}"

    async def _cmd_like(self, event: AstrMessageEvent, rest: str, like: bool) -> str:
        feed_id = rest.strip().split()[0] if rest.strip() else ""
        if not feed_id:
            return f"用法：频道{'点赞' if like else '取消赞'} <帖子ID>"
        await self._ensure_login()
        st = self._settings()
        await self._cli_singleton().like_feed(
            feed_id,
            str(st.get("guild_id") or ""),
            str(st.get("channel_id") or ""),
            action=1 if like else 3,
        )
        word = "点赞" if like else "取消点赞"
        self._record(word, feed_id, True)
        return f"已{word}：{feed_id}"

    async def _cmd_comment(self, event: AstrMessageEvent, rest: str) -> str:
        parts = rest.strip().split(None, 1)
        if len(parts) < 2:
            return "用法：频道评论 <帖子ID> <评论内容>"
        feed_id, content = parts[0], parts[1].strip()
        await self._ensure_login()
        meta = await self._feed_meta(feed_id)
        create_time = str(meta.get("create_time") or "")
        if not create_time:
            return "拿不到这条帖子的发布时间，暂时不能评论"
        await self._cli_singleton().comment(feed_id, create_time, content)
        self._record("评论", f"{feed_id}：{content}", True)
        return f"已评论 {feed_id}：{_truncate(content, 40)}"

    async def _cmd_ai(self, event: AstrMessageEvent, rest: str, publish: bool) -> str:
        title, content = await self._ai_post(rest)
        if not publish:
            return f"AI 草稿：\n标题：{title}\n\n{content}\n\n确认后发「频道AI」重写并发布"
        await self._ensure_login()
        results = await self._publish_many(title, content)
        if len(results) == 1 and not results[0].get("ok"):
            raise CLIError(str(results[0].get("error") or "发帖失败"))
        self._record("AI", title, any(r.get("ok") for r in results),
                     _truncate("；".join(
                         f"{r.get('label')}：{r.get('share_url') or ('已发布' if r.get('ok') else r.get('error'))}"
                         for r in results), 200))
        return self._publish_reply(f"AI 已写好并发出：{title}", results)

    async def _cmd_ai_comment(self, event: AstrMessageEvent, rest: str) -> str:
        parts = rest.strip().split(None, 1)
        if not parts:
            return "用法：频道AI评论 <帖子ID> <想要什么角度的评论>"
        feed_id = parts[0]
        prompt = parts[1] if len(parts) > 1 else ""
        await self._ensure_login()
        content = await self._ai_comment(feed_id, prompt)
        meta = await self._feed_meta(feed_id)
        create_time = str(meta.get("create_time") or "")
        if not create_time:
            return "拿不到这条帖子的发布时间，暂时不能评论"
        await self._cli_singleton().comment(feed_id, create_time, content)
        self._record("AI评论", f"{feed_id}：{content}", True)
        return f"AI 评论已发布：\n{content}"

    async def _cmd_interactive(self, event: AstrMessageEvent, rest: str) -> str:
        if not rest.strip():
            return "用法：频道互动 <主题>，例如：频道互动 周末都在玩什么"
        title, content = await self._ai_interactive(rest.strip())
        await self._ensure_login()
        results = await self._publish_many(title, content)
        if len(results) == 1 and not results[0].get("ok"):
            raise CLIError(str(results[0].get("error") or "发帖失败"))
        detail = "；".join(
            f"{r.get('label')}：{r.get('share_url') or ('已发布' if r.get('ok') else r.get('error'))}"
            for r in results
        )
        self._record("互动", title, any(r.get("ok") for r in results), _truncate(detail, 200))
        return self._publish_reply(f"互动帖已发出：{title}", results)

    async def _resolve_tiny_id(self, guild_id: str, token: str) -> str:
        if token.isdigit() and len(token) > 10:
            return token
        members = await self._cli_singleton().search_member(guild_id, token)
        if not members:
            raise CLIError(f"没搜到昵称含「{token}」的成员，可以改用用户ID（tiny_id）")
        tiny = str(_pick(members[0], "tiny_id", "tinyId", "id", default=""))
        if not tiny:
            raise CLIError("搜到了成员但没拿到用户ID")
        return tiny

    async def _cmd_member(self, event: AstrMessageEvent, action: str, rest: str) -> str:
        if not self._perm_ok(event, "danger"):
            return self._perm_hint("danger")
        cleaned = re.sub(r"<@!?[^>]*>", " ", rest)
        cleaned = re.sub(r"\[At:[^\]]*\]|\[CQ:at,[^\]]*\]", " ", cleaned)
        tokens = [t for t in re.split(r"[\s,，]+", cleaned) if t]
        mark = MENTION_MARK_RE.search(self._raw_text(event))
        if mark:
            extra = (mark.group(1) or mark.group(2) or "").strip()
            if extra and extra not in tokens:
                tokens.insert(0, extra)
        if not tokens:
            return (
                "用法：频道禁言 <昵称或用户ID> [10分] / 频道解禁 <昵称或用户ID> / "
                "频道踢人 <昵称或用户ID>"
            )
        target = tokens[0]
        st = self._settings()
        guild_id = str(st.get("guild_id") or "")
        if not guild_id:
            return "先「频道绑定 <频道ID> <版块ID>」"
        await self._ensure_login()
        tiny_id = await self._resolve_tiny_id(guild_id, target)
        cli = self._cli_singleton()
        if action == "踢人":
            await cli.kick_member(guild_id, tiny_id)
            self._record("踢人", target, True)
            return f"已把 {target} 移出频道"
        if action == "解禁":
            await cli.mute_member(guild_id, tiny_id, 0)
            self._record("解禁", target, True)
            return f"已解除 {target} 的禁言"
        rest_clean = re.sub(r"\d{5,}", " ", " ".join(tokens[1:])).strip()
        seconds = _parse_seconds(rest_clean, 600)
        if seconds <= 0:
            seconds = 600
        await cli.mute_member(guild_id, tiny_id, seconds)
        self._record("禁言", target, True, f"{seconds}s")
        return f"已禁言 {target} {max(1, round(seconds / 60))} 分钟"

    # ---------------- 定时任务指令 ----------------
    async def _cmd_add_task(self, event: AstrMessageEvent, rest: str, ai: bool) -> str:
        if not self._perm_ok(event, "danger"):
            return self._perm_hint("danger")
        sched_text, sched = _parse_schedule(rest)
        if not sched:
            return "时间写法不对，支持：每天 09:00 / 每周一 09:00 / 2026-12-13 09:00 / 每隔 2小时"
        body = sched_text.strip()
        if not body:
            return "还差内容：定时发帖 每天 09:00 标题|正文；定时AI 每天 09:00 <主题要求>"
        if not ai and sched.get("type") == "once" and sched.get("at", 0) < time.time() - 60:
            return "这个时间已经过去了，换成将来的时间吧"
        st = self._settings()
        task_id = self._new_task_id()
        task = {
            "id": task_id,
            "sched": sched,
            "label": sched.get("label") or "",
            "guild_id": str(st.get("guild_id") or ""),
            "enabled": True,
            "runs": 0,
            "last_run": 0,
            "next_run": _next_run(sched),
            "created": time.time(),
            "ai": bool(ai),
        }
        if ai:
            task["prompt"] = body
            task["title"] = _truncate(body, 30)
        else:
            if "|" in body:
                title, content = body.split("|", 1)
            else:
                title, content = "", body
            task["title"] = _truncate(title.strip() or content.strip(), 40)
            task["content"] = content.strip()
        self._tasks_sync()
        self.data.setdefault("tasks", []).append(task)
        self._save_tasks()
        self._save()
        return (
            f"定时任务 #{task_id} 已添加\n"
            f"规则：{task['label']}\n"
            f"标题：{task['title']}\n"
            f"下次执行：{_fmt_ts(task['next_run'])}"
        )

    def _cmd_tasks(self) -> str:
        self._tasks_sync()
        tasks = self.data.get("tasks") or []
        if not tasks:
            return "还没有定时任务。用法：定时发帖 每天 09:00 标题|正文"
        lines = ["定时任务："]
        for task in tasks[:15]:
            flag = "开" if task.get("enabled", True) else "停"
            kind = "AI" if task.get("ai") else "文案"
            lines.append(
                f"#{task.get('id')} [{flag}] {task.get('label')} · {kind} · "
                f"下次 {_fmt_ts(task.get('next_run'))} · 已跑 {task.get('runs') or 0} 次\n"
                f"    {task.get('title')}"
            )
        lines.append("删除定时 <ID> / 暂停定时 <ID> / 恢复定时 <ID>")
        return "\n".join(lines)

    def _cmd_task_toggle(self, action: str, task_id: str) -> str:
        if not task_id:
            return f"用法：{action} <任务ID>"
        self._tasks_sync()
        tasks = self.data.get("tasks") or []
        for index, task in enumerate(tasks):
            if str(task.get("id")) != task_id:
                continue
            if action == "删除定时":
                tasks.pop(index)
                self._save_tasks()
                self._save()
                return f"已删除定时任务 #{task_id}"
            if action == "暂停定时":
                task["enabled"] = False
                self._save_tasks()
                self._save()
                return f"已暂停定时任务 #{task_id}"
            task["enabled"] = True
            task["next_run"] = _next_run(task.get("sched") or {})
            self._save_tasks()
            self._save()
            return f"已恢复定时任务 #{task_id}，下次 {_fmt_ts(task.get('next_run'))}"
        return f"没找到任务 #{task_id}"

    # ---------------- WebUI 接口 ----------------
    def _register_routes(self) -> None:
        routes = (
            ("stats", self.api_stats, ["GET", "POST"]),
            ("login", self.api_login, ["POST"]),
            ("guilds", self.api_guilds, ["POST"]),
            ("post", self.api_post, ["POST"]),
            ("ai", self.api_ai, ["POST"]),
            ("feeds", self.api_feeds, ["POST"]),
            ("task", self.api_task, ["POST"]),
            ("record", self.api_record, ["POST"]),
            ("settings", self.api_settings, ["POST"]),
            ("auto", self.api_auto, ["POST"]),
            ("like", self.api_like, ["POST"]),
            ("update", self.api_update, ["POST"]),
        )
        for name, handler, methods in routes:
            try:
                self.context.register_web_api(
                    f"{PLUGIN_NAME}/{name}", handler, methods, f"腾讯频道管家 {name}"
                )
            except Exception as e:
                logger.error(f"[qq_channel] 注册接口 {name} 失败：{e}")

    @staticmethod
    async def _body() -> dict:
        if web_request is None:
            return {}
        try:
            data = await web_request.json({})
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def _public_settings(self) -> dict:
        st = self._settings()
        return {
            "cli_path": st.get("cli_path") or "",
            "guild_id": st.get("guild_id") or "",
            "channel_id": st.get("channel_id") or "",
            "guild_name": st.get("guild_name") or "",
            "channel_name": st.get("channel_name") or "",
            "ai_style": st.get("ai_style") or "",
            "timeout": int(st.get("timeout") or 60),
            "targets": self._targets(),
        }

    async def api_auto(self, **_: Any) -> dict:
        """自动发送：action=test 立刻按当前设置试一次（不看概率）。"""
        body = await self._body()
        if str(body.get("action") or "") == "test":
            kind = "comment" if str(body.get("kind") or "") == "comment" else "post"
            try:
                if kind == "comment":
                    await self._auto_comment_once()
                else:
                    await self._auto_post_once(self._auto_settings())
            except (CLIError, RuntimeError) as e:
                return {"ok": False, "error": str(e), "auto": self._auto_payload()}
            except Exception as e:  # noqa: BLE001
                logger.error(f"[qq_channel] 自动发送试跑失败：{e}")
                return {"ok": False, "error": f"执行失败：{e}", "auto": self._auto_payload()}
            return {"ok": True, "auto": self._auto_payload()}
        return {"ok": True, "auto": self._auto_payload()}

    async def _provider_name(self) -> str:
        """当前对话模型名，60 秒内复用，省掉每次打开面板都去遍历 provider。"""
        stamp, cached = self._provider_cache
        if cached and time.time() - stamp < 60:
            return cached
        name = ""
        try:
            provider = await self.context.get_using_provider_async()
            if provider is not None:
                name = type(provider).__name__
        except Exception:
            name = ""
        if name:
            self._provider_cache = (time.time(), name)
        return name

    async def api_stats(self, **_: Any) -> dict:
        body = await self._body()
        self._panel_seen = time.time()
        cli = self._cli_singleton()
        info: dict = {"available": cli.available, "path": cli.path, "version": ""}
        logged = False
        if cli.available:
            # 版本探测与登录态并行；两者都带缓存，面板反复刷新不再每次都起进程
            async def _probe():
                try:
                    return await self._probe_cached(force=bool(body.get("force")))
                except CLIError as e:
                    return {"error": str(e)}

            async def _login():
                try:
                    return await self._login_cached(force=bool(body.get("force")))
                except CLIError:
                    return False

            probed, logged = await asyncio.gather(_probe(), _login())
            if isinstance(probed, dict):
                info.update(probed)
        else:
            # 没装 CLI：顺手起一个后台安装（只在第一次触发）
            self._kick_off_cli_install()
        provider_name = await self._provider_name()
        self._tasks_sync()
        tasks = self.data.get("tasks") or []
        return {
            "ok": True,
            "version": VERSION,
            "cli": info,
            "cli_install": {
                "state": self._cli_install_state,
                "error": self._cli_install_error,
            },
            "logged_in": logged,
            "settings": self._public_settings(),
            "provider": provider_name,
            "counts": {
                "tasks": len(tasks),
                "enabled": len([t for t in tasks if t.get("enabled", True)]),
                "records": len(self.data.get("records") or []),
                "admins": len(self._admin_ids()),
            },
            "tasks": [
                {
                    "id": t.get("id"),
                    "label": t.get("label"),
                    "title": t.get("title"),
                    "enabled": bool(t.get("enabled", True)),
                    "ai": bool(t.get("ai")),
                    "runs": t.get("runs") or 0,
                    "next_run": _fmt_ts(t.get("next_run")),
                    "targets": self._task_labels(t),
                }
                for t in tasks[:20]
            ],
            "records": (self.data.get("records") or [])[:15],
            "auto": self._auto_payload(),
            "warm": dict(self._warm_state),
            "last_error": self._last_error,
        }

    async def api_update(self, **_: Any) -> dict:
        """检查 tencent-channel-cli 是否有新版本，有就顺手升级。"""
        if self._cli_update_task is not None and not self._cli_update_task.done():
            return {"ok": False, "message": "正在检查更新，稍等一下"}
        task = asyncio.create_task(check_cli_update())
        self._cli_update_task = task
        try:
            state, current, latest, detail = await task
        except Exception as e:  # noqa: BLE001 - 检查失败要给面板一句能看懂的话
            return {"ok": False, "state": "failed", "message": f"检查更新失败：{e}"}
        finally:
            self._cli_update_task = None
        if state == "updated":
            # 换了新 exe，丢掉旧的 CLI 实例与版本缓存
            self._cli = None
            self._cli_key = None
            self._cache_drop("probe")
            self._cli_install_state = "ready"
            self._cli_install_error = ""
            return {
                "ok": True,
                "state": state,
                "current": current,
                "latest": latest,
                "message": f"更新完成 · 已升级到 v{latest}",
            }
        if state == "latest":
            self._cache_drop("probe")
            return {
                "ok": True,
                "state": state,
                "current": current,
                "latest": latest,
                "message": f"当前已是最新版本 v{current or latest}",
            }
        return {
            "ok": False,
            "state": "failed",
            "current": current,
            "latest": latest,
            "message": f"更新失败：{detail}",
        }

    async def api_login(self, **_: Any) -> dict:
        body = await self._body()
        action = str(body.get("action") or "status")
        cli = self._cli_singleton()
        if not cli.available:
            return {
                "ok": False,
                "error": "没找到 tencent-channel-cli，先运行 npm install -g tencent-channel-cli",
            }
        if action == "start":
            force = bool(body.get("force"))
            try:
                if not force and await cli.login_status():
                    return {
                        "ok": True,
                        "already_logged_in": True,
                        "logged_in": True,
                        "message": "已经登录过了，可以直接发帖",
                    }
            except CLIError:
                pass
            qr_dir = self.data_dir / "login"
            qr_dir.mkdir(parents=True, exist_ok=True)
            qr_path = str(qr_dir / "login-qrcode.png")
            try:
                data = await cli.login_start(qr_path, force=force)
            except CLIError as e:
                if not force and "已登录" in str(e):
                    return {"ok": True, "already_logged_in": True, "logged_in": True, "message": str(e)}
                return {"ok": False, "error": str(e)}
            uri = str(
                _pick(data, "verification_uri", "verificationUri", "login_url", default="")
            )
            path = str(_pick(data, "qrcode_path", "qrcodePath", default=qr_path))
            b64 = str(_pick(data, "qr_code", "qrCode", "qrcode_base64", "qrcode", default=""))
            if b64.startswith("data:"):
                b64 = b64.split(",", 1)[-1]
            return {
                "ok": True,
                "verification_uri": uri,
                "qrcode_path": path,
                "qrcode_base64": b64,
                "expires_in": _pick(data, "expires_in_s", "expires_in", default=0),
            }
        if action == "poll":
            try:
                data = await cli.login_poll(timeout=20)
            except CLIError:
                data = {}
            try:
                logged = await cli.login_status()
            except CLIError as e:
                return {"ok": False, "error": str(e)}
            if logged:
                # 换了账号，缓存里的频道/版块作废
                self._cache_clear(keep=("login",))
                self._cache_set("login", True)
            return {
                "ok": logged,
                "status": "authorized" if logged else str(_pick(data, "status", default="")),
                "logged_in": logged,
            }
        try:
            logged = await cli.login_status()
        except CLIError as e:
            return {"ok": False, "error": str(e)}
        self._cache_set("login", bool(logged))
        return {"ok": True, "logged_in": logged}

    async def api_guilds(self, **_: Any) -> dict:
        body = await self._body()
        self._panel_seen = time.time()
        cli = self._cli_singleton()
        if not cli.available:
            return {"ok": False, "error": "没找到 tencent-channel-cli"}
        force = bool(body.get("force"))
        st = self._settings()
        selected = str(body.get("guild_id") or st.get("guild_id") or "")
        try:
            await self._ensure_login()
            # 频道列表与版块并行拉：两个命令互不依赖，省掉一半等待
            jobs = [self._guilds_cached(force=force)]
            if selected:
                jobs.append(self._channels_cached(selected, force=force))
            results = await asyncio.gather(*jobs)
            guilds = results[0]
            channels: list = results[1] if len(results) > 1 else []
            if not selected and guilds:
                selected = str(_pick(guilds[0], "guild_id", "id", default=""))
                if selected:
                    channels = await self._channels_cached(selected, force=force)
        except CLIError as e:
            return {"ok": False, "error": str(e)}
        feed_id, feed_name = self._feed_channel(channels)
        # 顺手把失效的绑定修好：版块不在这个频道里，或还没绑频道，就直接用能发帖的版块
        st = self._settings()
        ids = [str(_pick(c, "channel_id", "channelId", "id", default="")) for c in channels]
        if selected:
            if not str(st.get("guild_id") or ""):
                guild_name = ""
                for g in guilds or []:
                    if str(_pick(g, "guild_id", "id", default="")) == selected:
                        guild_name = str(_pick(g, "name", "guild_name", default=""))
                        break
                if not guild_name and guilds:
                    guild_name = str(_pick(guilds[0], "name", "guild_name", default=""))
                self._set_targets(
                    [
                        {
                            "guild_id": selected,
                            "channel_id": feed_id or "",
                            "guild_name": guild_name,
                            "channel_name": (feed_name or "全部") if feed_id else "",
                        }
                    ]
                )
            elif str(st.get("guild_id") or "") == selected and feed_id and str(st.get("channel_id") or "") not in ids:
                # 只修「主位置」；多选里的其它位置交给发帖时的自动纠正
                self._apply_fix(None, str(st.get("channel_id") or ""), feed_id, feed_name or "全部")
        return {
            "ok": True,
            "guilds": [
                {
                    "id": str(_pick(g, "guild_id", "id", default="")),
                    "name": str(_pick(g, "name", "guild_name", default="")),
                    "role": str(_pick(g, "role", default="")),
                }
                for g in guilds
            ],
            "selected": selected,
            "feed_channel": {"id": feed_id, "name": feed_name},
            "targets": self._targets(),
            "channels": [
                {
                    "id": str(_pick(c, "channel_id", "channelId", "id", default="")),
                    "name": str(_pick(c, "channel_name", "name", "channelName", default="")),
                    "feed": str(_pick(c, "channel_id", "channelId", "id", default="")) == feed_id,
                }
                for c in channels
            ],
        }

    async def api_post(self, **_: Any) -> dict:
        body = await self._body()
        title = str(body.get("title") or "").strip()
        content = str(body.get("content") or "").strip()
        if not content:
            return {"ok": False, "error": "正文不能为空"}
        guild_id = str(body.get("guild_id") or "").strip()
        channel_id = str(body.get("channel_id") or "").strip()
        try:
            await self._ensure_login()
            if guild_id or channel_id:
                result = await self._publish(
                    title, content, guild_id=guild_id, channel_id=channel_id
                )
                results = [
                    {
                        "ok": True,
                        "label": "",
                        "guild_id": guild_id,
                        "channel_id": channel_id,
                        "share_url": extract_share_url(result),
                        "note": self._publish_note,
                    }
                ]
            else:
                results = await self._publish_many(title, content)
        except CLIError as e:
            self._last_error = str(e)
            msg = self._cli_error_text(e)
            self._record("发帖", title or content[:20], False, msg)
            return {"ok": False, "error": msg}
        ok_rows = [r for r in results if r.get("ok")]
        bad_rows = [r for r in results if not r.get("ok")]
        first_ok = ok_rows[0] if ok_rows else {}
        detail = "；".join(
            f"{r.get('label') or '默认位置'}：{r.get('share_url') or ('已发布' if r.get('ok') else r.get('error'))}"
            for r in results
        )
        self._record("发帖", title or content[:20], bool(ok_rows), _truncate(detail, 200))
        payload = {
            "ok": bool(ok_rows),
            "title": title,
            "share_url": first_ok.get("share_url") or "",
            "note": first_ok.get("note") or "",
            "results": results,
            "targets": [self._target_label(t) for t in self._targets()],
        }
        if not ok_rows:
            payload["error"] = "；".join(
                f"{r.get('label') or '默认位置'}：{r.get('error') or '发帖失败'}" for r in bad_rows
            ) or "发帖失败"
        return payload

    async def api_ai(self, **_: Any) -> dict:
        body = await self._body()
        if body.get("comment") and body.get("feed_id"):
            feed_id = str(body.get("feed_id"))
            try:
                await self._ensure_login()
                content = await self._ai_comment(feed_id, str(body.get("prompt") or ""))
                meta = await self._feed_meta(feed_id)
                create_time = str(meta.get("create_time") or "")
                if not create_time:
                    return {"ok": False, "error": "拿不到帖子发布时间，暂时不能评论"}
                await self._cli_singleton().comment(feed_id, create_time, content)
            except (CLIError, RuntimeError) as e:
                return {"ok": False, "error": str(e)}
            self._record("AI评论", f"{feed_id}：{content}", True)
            return {"ok": True, "comment": content}
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            return {"ok": False, "error": "先写点要求，比如「周末活动预告」"}
        if body.get("style"):
            self._settings()["ai_style"] = str(body["style"]).strip()
            self._save()
        try:
            if body.get("interactive"):
                title, content = await self._ai_interactive(prompt)
            else:
                title, content = await self._ai_post(prompt)
        except RuntimeError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            logger.error(f"[qq_channel] AI 生成失败：{e}")
            return {"ok": False, "error": f"AI 生成失败：{e}"}
        if not body.get("publish"):
            return {"ok": True, "title": title, "content": content, "published": False}
        guild_id = str(body.get("guild_id") or "").strip()
        channel_id = str(body.get("channel_id") or "").strip()
        try:
            await self._ensure_login()
            if guild_id or channel_id:
                result = await self._publish(
                    title, content, guild_id=guild_id, channel_id=channel_id
                )
                results = [
                    {
                        "ok": True,
                        "label": "",
                        "guild_id": guild_id,
                        "channel_id": channel_id,
                        "share_url": extract_share_url(result),
                        "note": self._publish_note,
                    }
                ]
            else:
                results = await self._publish_many(title, content)
        except CLIError as e:
            self._last_error = str(e)
            return {"ok": False, "error": self._cli_error_text(e), "title": title, "content": content}
        ok_rows = [r for r in results if r.get("ok")]
        bad_rows = [r for r in results if not r.get("ok")]
        first_ok = ok_rows[0] if ok_rows else {}
        detail = "；".join(
            f"{r.get('label') or '默认位置'}：{r.get('share_url') or ('已发布' if r.get('ok') else r.get('error'))}"
            for r in results
        )
        self._record("AI", title, bool(ok_rows), _truncate(detail, 200))
        payload = {
            "ok": bool(ok_rows),
            "title": title,
            "content": content,
            "published": bool(ok_rows),
            "share_url": first_ok.get("share_url") or "",
            "note": first_ok.get("note") or "",
            "results": results,
        }
        if not ok_rows:
            payload["error"] = "；".join(
                f"{r.get('label') or '默认位置'}：{r.get('error') or '发帖失败'}" for r in bad_rows
            ) or "发帖失败"
        return payload

    async def api_feeds(self, **_: Any) -> dict:
        body = await self._body()
        self._panel_seen = time.time()
        try:
            await self._ensure_login()
            guild_id, channel_id = self._target()
            count = int(body.get("count") or 10)
            page = int(body.get("page") or 1)
            data = await self._feeds_page(
                guild_id, channel_id, page, count, force=bool(body.get("force"))
            )
        except CLIError as e:
            return {"ok": False, "error": self._cli_error_text(e)}
        key = f"feeds:{guild_id}:{channel_id}:{count}:{data.get('page') or 1}"
        return {
            "ok": True,
            "feeds": data.get("items") or [],
            "page": data.get("page") or 1,
            "has_more": bool(data.get("has_more")),
            "cached": bool(data.get("cached")),
            "age": self._cache_age(key),
        }

    async def api_task(self, **_: Any) -> dict:
        body = await self._body()
        action = str(body.get("action") or "add")
        task_id = str(body.get("id") or "").strip()
        self._tasks_sync()
        tasks = self.data.setdefault("tasks", [])
        if action == "delete":
            for index, task in enumerate(tasks):
                if str(task.get("id")) == task_id:
                    tasks.pop(index)
                    self._save_tasks()
                    self._save()
                    return {"ok": True}
            return {"ok": False, "error": f"没找到任务 #{task_id}"}
        if action == "toggle":
            for task in tasks:
                if str(task.get("id")) != task_id:
                    continue
                task["enabled"] = not bool(task.get("enabled", True))
                if task["enabled"]:
                    task["next_run"] = _next_run(task.get("sched") or {})
                self._save_tasks()
                self._save()
                return {"ok": True, "enabled": task["enabled"]}
            return {"ok": False, "error": f"没找到任务 #{task_id}"}
        sched_text, sched = _parse_schedule(str(body.get("schedule") or "").strip())
        if not sched:
            return {"ok": False, "error": "时间规则错误，写法：「每天 09:00」"}
        ai = bool(body.get("ai"))
        title = _truncate(str(body.get("title") or "").strip(), 40)
        content = str(body.get("content") or "").strip()
        if ai:
            if not str(body.get("prompt") or "").strip():
                return {"ok": False, "error": "AI 模式要填主题要求"}
            title = _truncate(str(body.get("prompt") or ""), 40)
        else:
            if not content:
                return {"ok": False, "error": "固定文案模式要填正文"}
            if not title:
                title = split_post(content)[0]
        new_id = self._new_task_id()
        if isinstance(body.get("targets"), list):
            task_targets = self._clean_targets(body["targets"])
        else:
            task_targets = self._targets()
        if not task_targets:
            return {"ok": False, "error": "先到「频道与版块」选择发帖位置（可多选），再建定时任务"}
        task = {
            "id": new_id,
            "sched": sched,
            "label": sched.get("label") or sched_text,
            "guild_id": task_targets[0]["guild_id"],
            "targets": task_targets,
            "enabled": True,
            "runs": 0,
            "last_run": 0,
            "next_run": _next_run(sched),
            "created": time.time(),
            "ai": ai,
            "title": title,
        }
        if ai:
            task["prompt"] = str(body.get("prompt") or "").strip()
        else:
            task["content"] = content
        tasks.append(task)
        self._save_tasks()
        self._save()
        return {
            "ok": True,
            "id": new_id,
            "next_run": _fmt_ts(task["next_run"]),
            "targets": [self._target_label(t) for t in task_targets],
        }

    async def api_record(self, **_: Any) -> dict:
        body = await self._body()
        if str(body.get("action") or "") == "clear":
            self.data["records"] = []
            self._save()
            return {"ok": True}
        return {"ok": True, "records": (self.data.get("records") or [])[:30]}

    async def api_settings(self, **_: Any) -> dict:
        body = await self._body()
        st = self._settings()
        if isinstance(body.get("targets"), list):
            self._set_targets(body["targets"], save=False)
        else:
            for key in ("guild_id", "channel_id", "guild_name", "channel_name"):
                if key in body:
                    st[key] = str(body.get(key) or "").strip()
            if any(k in body for k in ("guild_id", "channel_id")):
                # 旧式单目标写入：把多选列表收敛回这一条，保持主字段与列表一致
                self._set_targets(
                    [
                        {
                            "guild_id": st.get("guild_id") or "",
                            "channel_id": st.get("channel_id") or "",
                            "guild_name": st.get("guild_name") or "",
                            "channel_name": st.get("channel_name") or "",
                        }
                    ],
                    save=False,
                )
        for key in ("ai_style", "cli_path"):
            if key in body:
                st[key] = str(body.get(key) or "").strip()
        if "timeout" in body:
            try:
                st["timeout"] = max(10, int(body["timeout"]))
            except (TypeError, ValueError):
                pass
        auto = self._auto_settings()
        incoming = body.get("auto")
        if isinstance(incoming, dict):
            if "post_on" in incoming:
                auto["post_on"] = bool(incoming["post_on"])
            if "comment_on" in incoming:
                auto["comment_on"] = bool(incoming["comment_on"])
            if "post_chance" in incoming:
                auto["post_chance"] = _clamp_int(incoming["post_chance"], 0, 100, 30)
            if "comment_chance" in incoming:
                auto["comment_chance"] = _clamp_int(incoming["comment_chance"], 0, 100, 30)
            if "interval" in incoming:
                auto["interval"] = _clamp_int(incoming["interval"], 5, 1440, 60)
            if "prompt" in incoming:
                auto["prompt"] = _truncate(str(incoming["prompt"] or ""), 200)
            live = bool(auto.get("post_on") or auto.get("comment_on"))
            # 改完设置重新排期：下一次判定从「现在 + 间隔」开始，避免保存后立刻触发
            self.data["auto_next"] = time.time() + int(auto["interval"]) * 60 if live else 0
        self._save()
        return {"ok": True, "settings": self._public_settings(), "auto": self._auto_payload()}

    async def api_like(self, **_: Any) -> dict:
        body = await self._body()
        feed_id = str(body.get("feed_id") or "").strip()
        if not feed_id:
            return {"ok": False, "error": "缺少帖子 ID"}
        like = str(body.get("action") or "like") != "unlike"
        try:
            await self._ensure_login()
            st = self._settings()
            await self._cli_singleton().like_feed(
                feed_id,
                str(st.get("guild_id") or ""),
                str(st.get("channel_id") or ""),
                action=1 if like else 3,
            )
        except CLIError as e:
            return {"ok": False, "error": str(e)}
        self._record("点赞" if like else "取消赞", feed_id, True)
        return {"ok": True}

