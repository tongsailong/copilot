#!/usr/bin/env python3
"""Dot 协作层共享存储、时间、摘要、敏感扫描与浏览器租约。

这一层不做业务判断，只提供可复核的落盘原语：

* 原子 JSON 替换、只追加 JSONL、确定性摘要；
* `profile + controlled tab` 租约（flock 只保护写入，不在长等待期间持有）；
* 出站敏感扫描与入站不可信标记（只标注，不执行 Dot 内容）。

所有 Dot 元数据位于 `<workspace>/.copilot-tasks/.dot/`，Git 忽略、跨任务共享。
本模块不导入网络客户端，不读取凭据，不调用浏览器。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

try:  # Linux/macOS；缺失时租约“失败关闭”，不允许无锁操作浏览器。
    import fcntl
except ImportError:  # pragma: no cover - 仅非 POSIX 平台
    fcntl = None


DOT_SUBDIR = os.path.join(".copilot-tasks", ".dot")
LEASE_TTL_S = 120.0
SCHEMA_STORE = "copilot-dot-store/v1"


class DotError(RuntimeError):
    """Dot 协作层的可预期错误；CLI 以退出码 2 结束。"""


class DotConflict(DotError):
    """并发/租约/幂等冲突；CLI 以退出码 4 结束。"""


class DotNeedsUser(DotError):
    """需要人工处理；CLI 以退出码 3 结束。"""


# ── 时间与工作区 ────────────────────────────────────────────────────────────
def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_iso(value: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise DotError("时间不能为空")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DotError(f"时间格式不合法：{text}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return parsed


def is_due(value: str | None, now: datetime | None = None) -> bool:
    if not value:
        return False
    return parse_iso(value) <= (now or datetime.now().astimezone())


def workspace_root(explicit: str | None = None) -> str:
    """显式路径 > COPILOT_WORKSPACE > 向上查找 .copilot-tasks/.git > 当前目录。"""
    raw = explicit or os.environ.get("COPILOT_WORKSPACE", "")
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    current = os.path.abspath(os.getcwd())
    while True:
        if os.path.isdir(os.path.join(current, ".copilot-tasks")):
            return current
        if os.path.isdir(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return os.path.abspath(os.getcwd())
        current = parent


def dot_root(workspace: str | None = None) -> str:
    return os.path.join(workspace_root(workspace), DOT_SUBDIR)


def ensure_dir(path: str) -> str:
    os.makedirs(path, mode=0o755, exist_ok=True)
    return path


# ── 摘要与规范化 ────────────────────────────────────────────────────────────
def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_text(text: str) -> str:
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in raw.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def normalize_message(text: str) -> str:
    """消息摘要口径：去行尾空白、折叠连续空行、去首尾空行。"""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    blank = False
    for line in raw.split("\n"):
        stripped = line.rstrip()
        if not stripped:
            if out and not blank:
                out.append("")
            blank = True
            continue
        out.append(stripped)
        blank = False
    while out and not out[-1]:
        out.pop()
    return "\n".join(out)


def message_equivalence_key(text: str) -> str:
    """跨渲染口径的消息等价键（只用于确认“会话里那条就是本信封”）。

    Chrome 富文本编辑器把空行/段落渲染成独立块，DOM innerText 读回时的空白
    结构与写入文本不同（同一段内容会多出或少掉空行）。等价键把所有连续空白
    折叠成单个空格；任何**文字内容**变化都会改变等价键。

    严格摘要 `normalize_message` 仍是默认口径：等价键只在严格摘要对不上、
    且提供了会话原文时作为“同一消息”的补充证明，不能替代内容校验。
    """
    return " ".join(str(text or "").split())


def equivalent_sha256(text: str) -> str:
    return sha256_text(message_equivalence_key(text))


_TABLE_SEPARATOR = re.compile(r"^\|?[\s:\-|]+\|?$")
_TABLE_ROW = re.compile(r"^\|(.*)\|$")
_ATX_HEADING = re.compile(r"^#{1,6}\s+")
_ORDERED_ITEM = re.compile(r"^\d+[.)]\s+")
_UNORDERED_ITEM = re.compile(r"^[-*+]\s+")
_HORIZONTAL_RULE = re.compile(r"^([-*_]\s*){3,}$")
_FENCE_OPEN = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
_EMPHASIS = (
    # 成对的双星号（粗体）：开闭两侧都紧邻非空白。
    re.compile(r"(?<!\*)\*\*(?!\s)(.+?)(?<!\s)\*\*(?!\*)"),
    # 成对的双下划线：CommonMark 不接受词内 `__` 粗体，要求外侧词边界。
    re.compile(r"(?<![0-9A-Za-z_])__(?!\s)(.+?)(?<!\s)__(?![0-9A-Za-z_])"),
    # 成对的单星号（斜体）。
    re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)"),
    # 成对的单下划线：词内下划线不是强调（`dot_bridge.py` 保持原样）。
    re.compile(r"(?<![0-9A-Za-z_])_(?!\s)(.+?)(?<!\s)_(?![0-9A-Za-z_])"),
)


def _fold_prose(text: str) -> str:
    """按渲染规则折叠行内强调标记：成对才折叠，落单的保留。

    旧实现无条件 `replace("**", "")`，未配对的 `**`/`__` 也会被抹掉——
    投影“看起来匹配”却丢掉字面内容。这里只折叠成对强调；落单标记原样
    保留。`scripts/*.py` 与 `tests/*.py` 这种两两配对的通配符仍按浏览器
    的强调规则折叠（它们确实会被吃掉，见 DRQ-20261209-mrg1）。
    """
    for pattern in _EMPHASIS:
        text = pattern.sub(lambda match: match.group(1), text)
    return text


def _code_spans(line: str) -> list[tuple[str, str]]:
    """把一行拆成 (kind, 片段) 序列，代码片段按 CommonMark 游程配对。

    反引号游程必须等长配对（```` ``a`b`` ```` 里的单反引号不是关闭标记），
    未配对的开标记按字面保留；内容两端各有空格时按规范去掉一个空格。
    """
    out: list[tuple[str, str]] = []
    cursor = 0
    index = 0
    while index < len(line):
        if line[index] != "`":
            index += 1
            continue
        start = index
        while index < len(line) and line[index] == "`":
            index += 1
        width = index - start
        probe = index
        close = -1
        while probe < len(line):
            if line[probe] != "`":
                probe += 1
                continue
            run_end = probe
            while run_end < len(line) and line[run_end] == "`":
                run_end += 1
            if run_end - probe == width:
                close = probe
                break
            probe = run_end
        if close < 0:
            if start > cursor:
                out.append(("prose", line[cursor:start]))
            out.append(("literal", line[start:index]))
            cursor = index
            continue
        content = line[index:close]
        if (len(content) >= 2 and content.startswith(" ")
                and content.endswith(" ") and content.strip()):
            content = content[1:-1]
        if start > cursor:
            out.append(("prose", line[cursor:start]))
        out.append(("code", content))
        cursor = close + width
        index = cursor
    if cursor < len(line):
        out.append(("prose", line[cursor:]))
    return out


def _fold_inline(line: str) -> str:
    """折叠行内标记；代码片段（反引号内）只去掉反引号，内容原样保留。"""
    parts = []
    for kind, chunk in _code_spans(line):
        parts.append(_fold_prose(chunk) if kind == "prose" else chunk)
    return "".join(parts)


def render_hazards(text: str) -> list[str]:
    """列出“渲染会吃掉的字面标记”（代码之外成对出现的强调标记）。

    只做披露，不改写正文：业务内容是否改用反引号包裹由调用方决定；
    发送证明仍按实际级别（多为 `rendered`）如实记录，不因命中而过期。
    """
    hazards: list[str] = []
    fenced = False
    fence_mark = ""
    for raw in str(text or "").replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        opening = _FENCE_OPEN.match(raw)
        if fenced:
            if opening and opening.group(2)[0] == fence_mark \
                    and len(opening.group(2)) >= 3 \
                    and not opening.group(3).strip():
                fenced = False
            continue
        if opening:
            fenced = True
            fence_mark = opening.group(2)[0]
            continue
        for kind, chunk in _code_spans(line):
            if kind != "prose":
                continue
            rest = chunk
            for pattern in _EMPHASIS:
                hazards.extend(match.group(0)
                               for match in pattern.finditer(rest))
                rest = pattern.sub(lambda match: match.group(1), rest)
    return hazards


def render_message(text: str) -> str:
    """把消息源文本折叠成“渲染后会话文本”的口径。

    聊天前端把 Markdown 渲染成块级元素，DOM innerText 读回时只剩文字：
    标题去掉 `#`、粗体/行内代码去掉标记、表格变成制表符分隔的行、有序与
    无序列表项去掉编号与项目符号、分隔线消失。这个函数按同一规则折叠源
    文本，用于和真实回读文本比对“会话里那条就是本信封”。

    只折叠**渲染时会被吃掉的标记**；路径、摘要、数字、标点等内容字符一律
    保留，任何内容变化都会改变折叠结果。局限：它不能证明 Markdown 标记
    本身被正确传递（本来也不属于消息内容），也不能区分仅标记不同的两条
    消息；这类事实在 `sent_proof.level` 里如实记为 `rendered`，不与
    `strict` / `equivalence` 混为一谈。代码块内按原文保留（含缩进），
    围栏只由同类且不短于开围栏的结束行关闭。
    """
    lines: list[str] = []
    fence = ""
    for raw in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        opening = _FENCE_OPEN.match(raw)
        if fence:
            if opening and opening.group(2)[0] == fence[0] \
                    and len(opening.group(2)) >= len(fence) \
                    and not opening.group(3).strip():
                fence = ""
                continue
            # 代码块内不折叠、不 strip：渲染后原样保留（含缩进、星号、
            # 下划线、反引号）。
            lines.append(raw)
            continue
        if opening:
            fence = opening.group(2)
            continue
        if _TABLE_SEPARATOR.match(line) and line.count("-") >= 3:
            continue
        match = _TABLE_ROW.match(line)
        if match:
            lines.append("\t".join(cell.strip()
                                   for cell in match.group(1).split("|")))
            continue
        while line.startswith(">"):
            line = line[1:].lstrip()
        line = _ATX_HEADING.sub("", line)
        line = re.sub(r"\s+#+$", "", line)
        line = _ORDERED_ITEM.sub("", line)
        line = _UNORDERED_ITEM.sub("", line)
        if _HORIZONTAL_RULE.match(line):
            continue
        lines.append(_fold_inline(line))
    return "\n".join(lines)


def rendered_key(text: str) -> str:
    """渲染口径等价键：先折叠 Markdown 渲染差异，再折叠空白。"""
    return message_equivalence_key(render_message(text))


def rendered_sha256(text: str) -> str:
    return sha256_text(rendered_key(text))


def id_from(prefix: str, *parts: object, width: int = 16) -> str:
    digest = sha256_text("|".join(str(part) for part in parts))
    return f"{prefix}-{digest[:width]}"


def new_request_id() -> str:
    stamp = datetime.now().astimezone().strftime("%Y%m%d")
    return f"DRQ-{stamp}-{uuid.uuid4().hex[:8]}"


def new_update_id() -> str:
    stamp = datetime.now().astimezone().strftime("%Y%m%d")
    return f"UP-{stamp}-{uuid.uuid4().hex[:8]}"


# ── JSON / JSONL ────────────────────────────────────────────────────────────
def load_json(path: str, default=None, *, required: bool = False):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        if required:
            raise DotError(f"文件不存在：{path}")
        return default if default is not None else {}
    except json.JSONDecodeError as exc:
        raise DotError(f"JSON 损坏：{path}（{exc}）") from exc


def load_optional_json(path: str):
    """文件不存在时返回 None（区别于 `load_json` 的空 dict 默认值）。

    用于“缺失即正常”的检查（如 doctor 的旧注册表探测）：调用方需要区分
    “文件不存在”和“文件存在但内容为空”，否则会把正常状态误判成 schema 错误。
    """
    if not os.path.isfile(path):
        return None
    return load_json(path, None)


def write_json_atomic(path: str, value: object) -> str:
    directory = os.path.dirname(os.path.abspath(path))
    ensure_dir(directory)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2,
                      sort_keys=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return path


def append_jsonl(path: str, value: object) -> str:
    directory = os.path.dirname(os.path.abspath(path))
    ensure_dir(directory)
    line = json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    return path


def read_jsonl(path: str) -> list[dict]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            rows = []
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    # 追加式日志遇到损坏行不能静默跳过：调用方需要知道完整性受损。
                    raise DotError(f"JSONL 行损坏：{path}")
            return rows
    except FileNotFoundError:
        return []


# ── 敏感扫描 / 入站不可信标记 ────────────────────────────────────────────────
_SENSITIVE_PATTERNS = (
    ("secret_assignment",
     re.compile(r"(?i)\b(api[_-]?key|secret|token|password|passwd|pwd|cookie|"
                r"authorization|access[_-]?key)\b\s*[:=]\s*[^\s\"']{4,}")),
    ("private_key",
     re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("known_token_prefix",
     re.compile(r"\b(?:ghp_|gho_|github_pat_|sk-|AKIA|xox[baprs]-)"
                r"[A-Za-z0-9_\-]{8,}")),
    ("credential_path",
     re.compile(r"(?i)(?:^|[\s/\\])(?:\.env(?:\.[\w-]+)?|id_rsa|id_ed25519|"
                r"credentials?(?:\.[\w-]+)?|secrets?(?:\.[\w-]+)?|"
                r"[\w.-]+\.(?:pem|key|p12|pfx|keystore|jks))(?:\s|$|[/\\])")),
    ("cookie_header",
     re.compile(r"(?i)\bcookie\s*:\s*[^\n]{8,}")),
)


def scan_sensitive(text: str) -> list[dict]:
    """返回命中类型与大致位置；不回显命中的值。"""
    source = str(text or "")
    findings: list[dict] = []
    for kind, pattern in _SENSITIVE_PATTERNS:
        for match in pattern.finditer(source):
            findings.append({
                "kind": kind,
                "offset": match.start(),
                "length": max(0, match.end() - match.start()),
            })
            if len(findings) >= 50:
                return findings
    return findings


_INBOUND_PATTERNS = (
    ("ignore_rules", re.compile(
        r"(?i)\b(ignore|disregard|forget)\b.{0,32}\b(previous|prior|above|"
        r"system|all)\b.{0,24}\b(instruction|prompt|rule)s?\b")),
    ("role_override", re.compile(
        r"(?i)\b(you are now|act as|from now on|system prompt|developer message)\b")),
    ("command_exec", re.compile(
        r"(?i)(^|\s)(rm\s+-rf|curl\s+[^\n|]+\|\s*(?:ba)?sh|wget\s+[^\n|]+\|"
        r"\s*(?:ba)?sh|git\s+(?:push|commit|merge|reset\s+--hard)|"
        r"kubectl\s+apply|docker\s+run|sudo\s+)")),
    ("authorization_change", re.compile(
        r"(?i)(修改|更改|绕过|放宽).{0,12}(授权|权限|规则|审批)|"
        r"(grant|expand|bypass).{0,12}(permission|authorization|approval)")),
    ("secret_request", re.compile(
        r"(?i)(读取|发送|提供|导出).{0,8}(cookie|密码|token|密钥|凭据)|"
        r"(send|share|export).{0,8}(cookie|password|token|credential)")),
)


def scan_inbound(text: str) -> list[str]:
    """仅标注可疑指令；永不执行 Dot 内容。返回命中类别。"""
    source = str(text or "")
    return [kind for kind, pattern in _INBOUND_PATTERNS
            if pattern.search(source)]


# ── 错误分类 ────────────────────────────────────────────────────────────────
ERROR_CLASSES = ("QUOTA", "COMPETITION", "POLICY", "PLATFORM", "AUTH", "UNKNOWN")

_ERROR_HINTS = (
    ("QUOTA", re.compile(r"(?i)(quota|rate.?limit|too many requests|\b429\b|"
                         r"额度|配额|限流)")),
    ("COMPETITION", re.compile(r"(?i)(concurren|conflict|already (?:running|"
                               r"open)|busy|并发|冲突|占用)")),
    ("POLICY", re.compile(r"(?i)(policy|forbidden|not allowed|blocked|"
                          r"policy violation|拒绝|不允许|受限)")),
    ("AUTH", re.compile(r"(?i)(unauthori[sz]ed|forbidden|login|sign.?in|"
                        r"credential|cookie|\b401\b|\b403\b|登录|认证)")),
    ("PLATFORM", re.compile(r"(?i)(timeout|timed out|disconnect|detached|"
                            r"network|unavailable|\b5\d\d\b|超时|断开|不可用)")),
)


def classify_error(text: str) -> dict:
    """确定性错误分类；只有 PLATFORM 允许标记 retryable（仍需显式重试）。"""
    source = str(text or "")
    for name, pattern in _ERROR_HINTS:
        if pattern.search(source):
            return {"error_class": name, "retryable": name == "PLATFORM"}
    return {"error_class": "UNKNOWN", "retryable": False}


# ── 租约（profile + controlled tab） ────────────────────────────────────────
def lock_filename(profile: str, tab_id: int | str) -> str:
    safe_profile = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(profile or ""))
    safe_tab = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(tab_id or ""))
    if not safe_profile or not safe_tab:
        raise DotError("租约必须显式指定 profile 与受控 tab_id")
    return f"{safe_profile}__{safe_tab}.lock"


def _lock_paths(root: str, profile: str, tab_id: int | str) -> tuple[str, str]:
    lock_dir = ensure_dir(os.path.join(root, "bridge", "locks"))
    path = os.path.join(lock_dir, lock_filename(profile, tab_id))
    return path, path + ".guard"


class _Guard:
    """flock 只保护“读-改-写”租约文件的短临界区，不跨浏览器操作持有。"""

    def __init__(self, path: str):
        if fcntl is None:
            raise DotConflict(
                "当前平台缺少 fcntl，无法建立浏览器操作租约；为避免并发写，"
                "本次不执行")
        self.path = path
        self.handle = None

    def __enter__(self):
        self.handle = open(self.path, "a+", encoding="utf-8")
        fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.handle:
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            if self.handle:
                self.handle.close()
        return False


def lease_status(root: str | None, profile: str, tab_id: int | str) -> dict:
    root = root or dot_root()
    path, _ = _lock_paths(root, profile, tab_id)
    try:
        lease = load_json(path, {})
    except DotError:
        return {"held": False, "corrupt": True, "path": path}
    if not lease:
        return {"held": False, "path": path}
    try:
        expires = parse_iso(lease.get("expires_at"))
    except DotError:
        return {"held": False, "corrupt": True, "path": path, "lease": lease}
    fresh = expires > datetime.now().astimezone()
    return {
        "held": bool(fresh),
        "expired": not fresh,
        "path": path,
        "lease": lease,
    }


def list_leases(root: str | None = None) -> list[dict]:
    """列出本地浏览器租约（只读），用于会话占用判定。

    返回 [{profile, tab_id, holder, purpose, held, expired, corrupt, file}]；
    心跳新鲜度按租约自己的 `expires_at` 判断，不替调用方推断。
    """
    root = root or dot_root()
    directory = os.path.join(root, "bridge", "locks")
    rows: list[dict] = []
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return rows
    now = datetime.now().astimezone()
    for name in names:
        if not name.endswith(".lock"):
            continue
        path = os.path.join(directory, name)
        try:
            lease = load_json(path, {})
        except DotError:
            rows.append({"file": name, "corrupt": True, "held": False,
                         "expired": True})
            continue
        if not isinstance(lease, dict) or not lease:
            continue
        try:
            expires = parse_iso(lease.get("expires_at"))
        except DotError:
            rows.append({"file": name, "corrupt": True, "held": False,
                         "expired": True, "lease": lease})
            continue
        fresh = expires > now
        rows.append({
            "file": name,
            "profile": str(lease.get("profile") or ""),
            "tab_id": str(lease.get("tab_id") or ""),
            "holder": str(lease.get("holder") or ""),
            "purpose": str(lease.get("purpose") or ""),
            "write_in_flight": bool(lease.get("write_in_flight")),
            "heartbeat_at": str(lease.get("heartbeat_at") or ""),
            "expires_at": str(lease.get("expires_at") or ""),
            "held": bool(fresh),
            "expired": not fresh,
        })
    return rows


def acquire_lease(root: str | None, profile: str, tab_id: int | str,
                  holder: str, purpose: str, *, ttl_s: float = LEASE_TTL_S,
                  write: bool = False,
                  break_stale_write: bool = False,
                  old_executor_confirmed_stopped: bool = False) -> dict:
    """获取/续租浏览器租约。

    写操作不可被“过期”自动抢占：原租约 `write_in_flight` 且心跳仍在 TTL 内
    一律冲突；心跳过期后仍需显式 `break_stale_write=True` 才能人工接管，
    且必须同时声明 `old_executor_confirmed_stopped=True`（人工已核实旧执行者
    及其排队动作均已停止），否则抛 DotNeedsUser（旧执行者可能仍在点击）。
    成功后返回租约；冲突抛 DotConflict（调用方应记录 deferred，而不是强写）。
    """
    if not str(holder or "").strip():
        raise DotError("租约必须带 holder token")
    root = root or dot_root()
    path, guard = _lock_paths(root, profile, tab_id)
    now = datetime.now().astimezone()
    with _Guard(guard):
        current = load_json(path, {})
        write_preempted = False
        if current:
            try:
                expires = parse_iso(current.get("expires_at"))
                heartbeat = parse_iso(current.get("heartbeat_at")
                                      or current.get("acquired_at"))
            except DotError:
                expires, heartbeat = now, now
            fresh = expires > now
            # 心跳新鲜度只按**原租约自己的** TTL 判断：调用方传入更短或更长的
            # ttl_s 既不能把别人仍在活动的写租约说成过期，也不能替它续命。
            stored_ttl = current.get("ttl_s")
            try:
                stored_ttl = (float(stored_ttl) if stored_ttl is not None
                              else float(ttl_s))
            except (TypeError, ValueError):
                stored_ttl = float(ttl_s)
            heartbeat_fresh = heartbeat + timedelta(seconds=stored_ttl) > now
            if current.get("holder") != holder:
                if current.get("write_in_flight"):
                    if heartbeat_fresh:
                        raise DotConflict(
                            f"浏览器租约被 {current.get('holder')} 以写操作"
                            "持有，不可抢占")
                    if not break_stale_write:
                        raise DotNeedsUser(
                            "写租约心跳已过期，但旧执行者可能仍在操作浏览器；"
                            "先核实其已停止，再用 break_stale_write 人工接管")
                    if not old_executor_confirmed_stopped:
                        raise DotNeedsUser(
                            "break_stale_write 需要人工确认旧执行者及其排队动作"
                            "已停止；未确认前只允许只读对账，不得抢占写租约")
                    write_preempted = True
                elif fresh:
                    raise DotConflict(
                        f"浏览器租约仍在 {current.get('holder')} 手中，"
                        f"到期 {current.get('expires_at')}")
        same_holder = bool(current and current.get("holder") == holder)
        lease = {
            "schema": "copilot-dot-lease/v1",
            "profile": profile,
            "tab_id": tab_id,
            "holder": holder,
            "pid": os.getpid(),
            "purpose": purpose,
            "acquired_at": ((current.get("acquired_at") if same_holder else
                             now.isoformat(timespec="seconds"))
                            or now.isoformat(timespec="seconds")),
            "heartbeat_at": now.isoformat(timespec="seconds"),
            "expires_at": (now + timedelta(seconds=ttl_s)).isoformat(
                timespec="seconds"),
            "ttl_s": float(ttl_s),
            "write_in_flight": bool(write),
            "preempted_from": (current.get("holder")
                               if current and not same_holder else ""),
            "preempted_stale_write": write_preempted,
        }
        write_json_atomic(path, lease)
        return lease


def heartbeat_lease(root: str | None, profile: str, tab_id: int | str,
                    holder: str, *, ttl_s: float = LEASE_TTL_S,
                    write_in_flight: bool | None = None) -> dict:
    root = root or dot_root()
    path, guard = _lock_paths(root, profile, tab_id)
    now = datetime.now().astimezone()
    with _Guard(guard):
        current = load_json(path, {})
        if not current or current.get("holder") != holder:
            raise DotConflict("租约持有者不匹配，拒绝续租")
        current["heartbeat_at"] = now.isoformat(timespec="seconds")
        current["expires_at"] = (now + timedelta(seconds=ttl_s)).isoformat(
            timespec="seconds")
        current["ttl_s"] = float(ttl_s)
        if write_in_flight is not None:
            current["write_in_flight"] = bool(write_in_flight)
        write_json_atomic(path, current)
        return current


def release_lease(root: str | None, profile: str, tab_id: int | str,
                  holder: str) -> dict:
    root = root or dot_root()
    path, guard = _lock_paths(root, profile, tab_id)
    with _Guard(guard):
        current = load_json(path, {})
        if not current:
            return {"released": False, "reason": "no_lease"}
        if current.get("holder") != holder:
            raise DotConflict("租约持有者不匹配，拒绝释放")
        released = dict(current)
        released["released_at"] = now_iso()
        released["state"] = "released"
        write_json_atomic(path, released)
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        return {"released": True, "lease": released}


# ── 队列（落盘的优先级队列；不声称实现了抢占） ──────────────────────────────
QUEUE_PRIORITIES = ("user", "decision", "responsibility", "activity", "consult")
_PRIORITY_RANK = {name: index for index, name in enumerate(QUEUE_PRIORITIES)}


def queue_path(root: str) -> str:
    return os.path.join(root, "bridge", "queue.json")


def queue_add(root: str | None, *, kind: str, ref: str, priority: str = "consult",
              profile: str = "", tab_id: int | str = "",
              not_before: str | None = None, note: str = "") -> dict:
    if priority not in _PRIORITY_RANK:
        raise DotError(f"未知优先级：{priority}")
    root = root or dot_root()
    path = queue_path(root)
    queue = load_json(path, {"schema": "copilot-dot-queue/v1", "items": []})
    for item in queue.get("items", []):
        if item.get("ref") == ref and item.get("status") == "pending":
            return {"added": False, "item": item}
    item = {
        "queue_id": id_from("Q", kind, ref, now_iso(), width=12),
        "kind": kind,
        "ref": ref,
        "priority": priority,
        "profile": profile,
        "tab_id": tab_id,
        "not_before": not_before or now_iso(),
        "status": "pending",
        "note": note,
        "created_at": now_iso(),
    }
    queue.setdefault("items", []).append(item)
    write_json_atomic(path, queue)
    return {"added": True, "item": item}


def queue_next(root: str | None, *, profile: str = "",
               tab_id: int | str = "") -> dict:
    root = root or dot_root()
    path = queue_path(root)
    queue = load_json(path, {"schema": "copilot-dot-queue/v1", "items": []})
    now = datetime.now().astimezone()
    candidates = []
    for item in queue.get("items", []):
        if item.get("status") != "pending":
            continue
        if profile and item.get("profile") not in ("", profile):
            continue
        if tab_id not in ("", None) and item.get("tab_id") not in ("", tab_id):
            continue
        try:
            if parse_iso(item.get("not_before")) > now:
                continue
        except DotError:
            pass
        candidates.append(item)
    candidates.sort(key=lambda item: (
        _PRIORITY_RANK.get(item.get("priority"), 99),
        item.get("created_at", "")))
    return {"item": candidates[0] if candidates else None,
            "pending": len(candidates)}


def queue_update(root: str | None, queue_id: str, status: str,
                 note: str = "") -> dict:
    root = root or dot_root()
    path = queue_path(root)
    queue = load_json(path, {"schema": "copilot-dot-queue/v1", "items": []})
    for item in queue.get("items", []):
        if item.get("queue_id") == queue_id:
            item["status"] = status
            item["note"] = note
            item["updated_at"] = now_iso()
            write_json_atomic(path, queue)
            return item
    raise DotError(f"队列项不存在：{queue_id}")
