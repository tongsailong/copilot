#!/usr/bin/env python3
"""Copilot copilot_visual module (V13.0.0 refactor)."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
from lib_common import image_dimensions_bytes as _image_dimensions_bytes
from copilot_policy import CognitionUsageError, IMAGE_MAX_BYTES, IMAGE_MAX_COUNT, IMAGE_MAX_TOTAL_BYTES, IMAGE_MIMES

def probe_image_bytes(data: bytes) -> tuple[str, int | None, int | None]:
    """按魔数识别 PNG / JPEG / WebP，并尽量读出显示尺寸；不解码像素。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return "image/png", width or None, height or None
    if data.startswith(b"\xff\xd8\xff"):
        index = 2
        while index + 9 < len(data):
            if data[index] != 0xFF:
                index += 1
                continue
            marker = data[index + 1]
            if marker in (0xD8, 0xD9):
                index += 2
                continue
            if index + 4 > len(data):
                break
            length = int.from_bytes(data[index + 2:index + 4], "big")
            if length < 2 or index + 2 + length > len(data):
                break
            # SOF0..SOF15（跳过 DHT/JPG/DAC 等非 SOF 标记）
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height = int.from_bytes(data[index + 5:index + 7], "big")
                width = int.from_bytes(data[index + 7:index + 9], "big")
                return "image/jpeg", width or None, height or None
            index += 2 + length
        return "image/jpeg", None, None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        fourcc = data[12:16]
        if fourcc == b"VP8X":
            width = int.from_bytes(data[24:27], "little") + 1
            height = int.from_bytes(data[27:30], "little") + 1
            return "image/webp", width, height
        if fourcc == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            width = int.from_bytes(data[26:28], "little") & 0x3FFF
            height = int.from_bytes(data[28:30], "little") & 0x3FFF
            return "image/webp", width or None, height or None
        if fourcc == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return "image/webp", width, height
        return "image/webp", None, None
    raise CognitionUsageError(
        "cognition_image_format_unsupported",
        "只接受真实 PNG / JPEG / WebP 文件；不按扩展名猜测，也不用 OCR 或文字描述代替像素。")
def load_images(paths: list[str], *, labels: list[str] | None = None,
                integrity_check=None) -> list[dict]:
    """读取本地图片为 Responses API 的 input_image 内容块。

    返回项含 `data_url`（仅用于请求体，绝不写审计）与可公开的元数据。
    任何一张不可读、超限或格式不符都整体失败，不静默跳过。
    """
    if not paths:
        return []
    if len(paths) > IMAGE_MAX_COUNT:
        raise CognitionUsageError(
            "cognition_image_count_exceeded",
            f"一次最多 {IMAGE_MAX_COUNT} 张图片，收到 {len(paths)} 张；"
            "请只给代表性页面/状态，不整包上传。")
    if labels is not None and len(labels) != len(paths):
        raise CognitionUsageError(
            "cognition_image_label_mismatch",
            f"--image 有 {len(paths)} 个，--image-note 有 {len(labels)} 个；"
            "两者必须一一对应。")
    images = []
    total = 0
    for index, path in enumerate(paths, start=1):
        resolved = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(resolved):
            raise CognitionUsageError(
                "cognition_image_missing",
                f"第 {index} 张图片不存在：{resolved}")
        # 只读一次：之后的体积上限、摘要、完整性校验与出站载荷都用这同一份字节，
        # 避免“校验的是重新打开的文件、发送的是先读到的内容”。
        with open(resolved, "rb") as fh:
            data = fh.read(IMAGE_MAX_BYTES + 1)
        size = len(data)
        if size <= 0:
            raise CognitionUsageError(
                "cognition_image_empty", f"第 {index} 张图片为空文件：{resolved}")
        if size > IMAGE_MAX_BYTES:
            raise CognitionUsageError(
                "cognition_image_too_large",
                f"第 {index} 张图片超过单张上限 {IMAGE_MAX_BYTES} 字节"
                f"（读到 {size} 字节即截断）；请先导出适合评审的尺寸，不静默压缩。")
        total += size
        if total > IMAGE_MAX_TOTAL_BYTES:
            raise CognitionUsageError(
                "cognition_image_total_too_large",
                f"图片总量 {total} 字节超过上限 {IMAGE_MAX_TOTAL_BYTES}；"
                "请减少数量或尺寸。")
        mime, width, height = probe_image_bytes(data)
        if mime not in IMAGE_MIMES:
            raise CognitionUsageError(
                "cognition_image_format_unsupported",
                f"第 {index} 张图片格式 {mime!r} 不在允许范围 {IMAGE_MIMES}。")
        # 魔术字节只能证明“开头像图片”；截断或结构损坏要靠解码器读遍整份文件才能发现，
        # 否则坏图会被当成有效像素发给模型。Pillow 缺失时这里失败关闭，不放行未校验像素。
        _, _, image_error = (integrity_check or _image_dimensions_bytes)(data)
        if image_error:
            raise CognitionUsageError(
                "cognition_image_integrity_failed",
                f"第 {index} 张图片未通过完整性校验（{resolved}）：{image_error}")
        import base64
        images.append({
            "path": resolved,
            "name": os.path.basename(resolved),
            "mime": mime,
            "bytes": size,
            "sha256": hashlib.sha256(data).hexdigest(),
            "width": width,
            "height": height,
            "label": (labels[index - 1] if labels else "").strip(),
            "data_url": "data:%s;base64,%s" % (
                mime, base64.b64encode(data).decode("ascii")),
        })
    return images
def validate_images(images: object) -> list[dict]:
    """请求构造前的图像校验：结构、数量与内容块形状。"""
    if images in (None, []):
        return []
    if not isinstance(images, list):
        raise CognitionUsageError("cognition_image_invalid", "images 必须是列表。")
    if len(images) > IMAGE_MAX_COUNT:
        raise CognitionUsageError(
            "cognition_image_count_exceeded",
            f"一次最多 {IMAGE_MAX_COUNT} 张图片，收到 {len(images)} 张。")
    checked = []
    for index, item in enumerate(images, start=1):
        if not isinstance(item, dict):
            raise CognitionUsageError(
                "cognition_image_invalid", f"第 {index} 张图片元数据不是对象。")
        data_url = item.get("data_url")
        mime = str(item.get("mime") or "")
        if not isinstance(data_url, str) or not data_url.startswith("data:"):
            raise CognitionUsageError(
                "cognition_image_invalid", f"第 {index} 张图片缺少 data_url。")
        if mime not in IMAGE_MIMES:
            raise CognitionUsageError(
                "cognition_image_format_unsupported",
                f"第 {index} 张图片格式 {mime!r} 不在允许范围。")
        checked.append(item)
    return checked
def image_public_metadata(images: list[dict] | None) -> list[dict]:
    """可写入状态/审计的图片元数据；不含 path 与 base64。"""
    public = []
    for item in images or []:
        public.append({
            "name": item.get("name") or "",
            "mime": item.get("mime") or "",
            "bytes": int(item.get("bytes") or 0),
            "sha256": item.get("sha256") or "",
            "width": item.get("width"),
            "height": item.get("height"),
            "label": item.get("label") or "",
        })
    return public
def images_digest(images: list[dict] | None) -> str:
    """图片集合摘要：用于判断“同一问题是否换了图”，不含像素本体。"""
    payload = [
        {"sha256": item.get("sha256") or "", "label": item.get("label") or ""}
        for item in images or []
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
_VISUAL_NOUNS = ("ui", "ux", "icon", "screenshot", "layout", "render",
                 "css", "color", "contrast", "figma", "mockup", "prototype",
                 "visual", "界面", "图标", "截图", "布局", "渲染", "视觉",
                 "配色", "字体", "间距", "对比度", "原型", "样式", "像素",
                 "组件", "页面", "动效", "设计稿", "视觉资产")
_VISUAL_ACTIONS = ("评审", "评估", "检查", "判断", "质量", "效果", "优化",
                   "对比", "差异", "是否", "问题", "验收", "打分", "review",
                   "evaluate", "assess", "compare", "critique", "audit")
_IMAGE_PATH_RE = re.compile(
    r"[^\s\"'<>()\[\]{}，。；：、,;]+?\.(?:png|jpe?g|webp)", re.IGNORECASE)
def _visual_token_hit(blob: str, token: str) -> bool:
    if token.isascii():
        return re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])",
                         blob) is not None
    return token in blob
def visual_intent(question: str, context: str = "") -> dict:
    """判定本次咨询是否属于视觉判断（true → 必须有真实图片）。

    纯文字材料不能冒充“已看画面”：视觉判断缺像素证据时拒绝调用，除非调用方
    显式降级并给出理由（该次记录 `satisfied=false`，不算视觉评审）。
    """
    blob = " ".join([str(context or ""), str(question or "")]).lower()
    nouns = [token for token in _VISUAL_NOUNS if _visual_token_hit(blob, token)]
    actions = [token for token in _VISUAL_ACTIONS
               if _visual_token_hit(blob, token)]
    required = bool(nouns and actions)
    signals = ([f"noun:{token}" for token in nouns]
               + [f"action:{token}" for token in actions])
    return {"schema": "copilot-visual-review/v1", "required": required,
            "images_required": required, "signals": signals,
            "image_count": 0, "satisfied": False, "downgrade": {}}
def _match_line_context(materials: str, start: int, end: int,
                        *, limit: int = 160) -> str:
    """取图片路径所在行作为场景线索；去掉路径本身，保留调用方写下的页面/状态说明。"""
    begin = materials.rfind("\n", 0, start) + 1
    finish = materials.find("\n", end)
    if finish < 0:
        finish = len(materials)
    line = " ".join(materials[begin:finish].split()).strip()
    raw = materials[start:end]
    label = line.replace(raw, "").strip(" `*#>:-—,，;；")
    if not label:
        label = os.path.basename(raw)
    return label[:limit]
def auto_image_paths(materials: str, bases: list[str],
                     *, limit: int = 6) -> tuple[list[str], list[str], list[str]]:
    """从材料解析真实存在的图片路径（出现顺序，最多 limit 张）与场景线索。

    只接受真实存在的 PNG/JPEG/WebP；相对路径按给定基准目录依次解析。未命中
    的写法记入 skipped，供调用记录说明为什么没有自动附加。第三项 labels 与
    paths 一一对应，取自材料中该路径所在行的说明文字：自动发现的图片同样要有
    场景说明，否则模型无法区分页面与状态。
    """
    seen: set[str] = set()
    found: list[tuple[str, str]] = []
    skipped: list[str] = []
    for match in _IMAGE_PATH_RE.finditer(materials or ""):
        raw = match.group(0).strip().strip("`\"'<>()[]{}*")
        if not raw:
            continue
        candidates = ([raw] if os.path.isabs(raw) else
                      [os.path.join(base, raw) for base in bases if base])
        resolved = ""
        for candidate in candidates:
            if os.path.isfile(candidate):
                resolved = os.path.realpath(candidate)
                break
        if not resolved:
            skipped.append(raw)
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if len(found) >= limit:
            skipped.append(raw)
            continue
        found.append((resolved, _match_line_context(
            materials or "", match.start(), match.end())))
    return ([path for path, _ in found],
            skipped,
            [label for _, label in found])
VISUAL_BOUNDARIES_SCHEMA = "copilot-visual-boundaries/v1"
def visual_evidence_boundaries(images: list[dict] | None, *,
                               delivery: dict | None = None) -> dict:
    """O9：把视觉证据的四个层次分开记录，禁止互相冒充。

    1. image_integrity：文件字节读取与 SHA-256 登记；
    2. image_delivery：实际请求附着与上游接受（不等于模型理解）；
    3. visual_understanding：模型是否真正据像素判断，工具不能证实，恒 NOT VERIFIED；
    4. product_acceptance：实际产品/业务验收，由用户/产品验收决定，本工具不评价。
    """
    public = image_public_metadata(images)
    integrity_ok = bool(public) and all(
        bool(item.get("sha256")) for item in public)
    received = {}
    attached = {}
    if isinstance(delivery, dict):
        received = delivery.get("received_by_model") or {}
        attached = delivery.get("payload_attached") or {}
    if received.get("confirmed"):
        delivery_status = "upstream_accepted"
    elif attached.get("verified"):
        delivery_status = "payload_attached_not_accepted"
    elif delivery is not None:
        delivery_status = "not_delivered"
    else:
        delivery_status = "not_observed"
    return {
        "schema": VISUAL_BOUNDARIES_SCHEMA,
        "image_integrity": {
            "status": "verified" if integrity_ok else "not_verified",
            "basis": ("图片文件已读取并登记数量/顺序/SHA-256"
                      if integrity_ok else "未登记可核验的图片字节摘要"),
        },
        "image_delivery": {
            "status": delivery_status,
            "basis": (str(received.get("basis") or "")
                      if received.get("confirmed")
                      else ("请求体带图但未确认上游接受" if attached.get("verified")
                            else "未观察到成功的带图交付")),
        },
        "visual_understanding": {
            "status": "NOT VERIFIED",
            "verified": False,
            "basis": ("带图请求被接受、收到回复或图片 SHA 一致，都不证明模型理解了像素；"
                      "具体视觉结论须由 ZCode 对照原图/实际渲染/用户验收核实。"),
        },
        "product_acceptance": {
            "status": "NOT EVALUATED",
            "basis": ("视觉判断本身不是产品/业务验收；产品 PASS 由用户或产品验收流程"
                      "依据实际产品结果决定。"),
        },
    }
def visual_review_facts(intent: dict, images: list[dict] | None,
                        *, downgrade_reason: str = "") -> dict:
    """把视觉准入结论与真实附加的图片合成落盘事实。

    `satisfied` 只在“判定需要视觉 + 确实带图”时为 true；文字降级必须带理由，
    并显式留下 `downgrade`，不能悄悄把文字结论记成视觉评审。
    """
    facts = dict(intent or {})
    facts["schema"] = "copilot-visual-review/v1"
    facts["image_count"] = len(images or [])
    facts["images"] = image_public_metadata(images)
    facts["images_attached"] = bool(images)
    facts["images_sha256"] = images_digest(images) if images else ""
    scene = [str(item.get("label") or "").strip() for item in images or []]
    facts["labels_complete"] = bool(images) and all(scene)
    facts["scene_descriptions"] = [
        {"index": index, "name": item.get("name") or "",
         "label": str(item.get("label") or "")}
        for index, item in enumerate(images or [], start=1)]
    # 工具只能证明“像素已附着并收到回复”；不能据此宣称模型理解了画面。
    facts["understanding"] = {
        "verified": False,
        "basis": ("带图请求成功不等于模型解析了像素；需调用方对照原图独立核实"
                  "回复中的具体画面特征。"),
    }
    if facts.get("required") and images:
        facts["satisfied"] = True
    else:
        facts["satisfied"] = False
    if downgrade_reason:
        facts["downgrade"] = {"allowed": True, "reason": downgrade_reason}
    facts["boundaries"] = visual_evidence_boundaries(images)
    return facts
IMAGE_MANIFEST_NOTE = (
    "视觉输出要求：①引用图片必须写明图号（图1、图2…），多图/多页时对应到具体"
    "页面；②指出可观察到的具体视觉特征、位置与状态，不要把推断写成观察，推断需"
    "明确标注；③看不清、被裁切或压缩导致无法判断时写「无法判断」/ NOT VERIFIED，"
    "不要根据文件名或材料推断画面；④图片 SHA-256、图片清单、HTTP 成功或带图请求"
    "被接受只属于 IMAGE INTEGRITY / IMAGE DELIVERY，不等于 VISUAL UNDERSTANDING"
    "（模型已理解像素）或 PRODUCT ACCEPTANCE（实际产品/业务验收）；不得据图片存在"
    "或本回复把视觉判断升级为产品 PASS。")
def image_manifest_lines(images: list[dict] | None) -> list[str]:
    """把图片清单渲染成**进入模型输入的文本**，与 input_image 块严格同序。

    记录里的 `label` 只是审计元数据，模型看不到元数据；只有这段文本进入请求。
    场景说明、顺序、尺寸与像素摘要必须在同一份输入里说清，否则模型只能看到按
    顺序排列的图片块，却不知道每张图代表哪个页面、版本或运行状态。
    """
    public = image_public_metadata(images)
    if not public:
        return []
    lines = ["", "## 图片清单（与随后的 input_image 内容块按顺序一一对应）", ""]
    for index, item in enumerate(public, start=1):
        note = str(item.get("label") or "").strip() or "（调用方未提供场景说明）"
        width, height = item.get("width"), item.get("height")
        dims = f"{width}×{height}" if width and height else "尺寸未知"
        lines.append(
            f"- 图{index}｜文件：{item.get('name') or '(unknown)'}｜"
            f"场景：{note}｜格式：{item.get('mime') or ''} {dims}｜"
            f"sha256：{str(item.get('sha256') or '')[:16]}…")
    lines += ["", IMAGE_MANIFEST_NOTE]
    return lines
def _payload_input(materials: str, images: list[dict] | None) -> object:
    """文本时保持字符串；有图片时用 Responses API 的 content 块数组。

    图片清单与图片块一起进入同一份用户输入：清单是模型可读的场景说明，不是
    只存在于本地审计记录里的元数据。
    """
    if not images:
        return materials
    manifest = image_manifest_lines(images)
    text = str(materials).rstrip()
    if manifest:
        text = text + "\n" + "\n".join(manifest)
    content = [{"type": "input_text", "text": text}]
    for item in images:
        content.append({"type": "input_image",
                        "image_url": item["data_url"]})
    return [{"role": "user", "content": content}]
IMAGE_DELIVERY_SCHEMA = "copilot-image-delivery/v1"
def _data_url_bytes(value: object) -> bytes | None:
    """从 data URL 还原图片字节；格式不合法时返回 None（不猜测）。"""
    if not isinstance(value, str) or not value.startswith("data:"):
        return None
    head, sep, data = value.partition(",")
    if not sep or ";base64" not in head:
        return None
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None
def payload_image_facts(payload: object) -> dict:
    """直接从**最终出站请求体**统计 input_image 块及其真实字节指纹。

    只校验调用前构造的 payload 不能证明“发给上游的请求带了图”：本函数对即将
    交给传输层的同一个对象逐块解码 base64、重算 SHA-256，并与登记图片按顺序
    对照。任何数量、顺序、字节不一致都判 `verified=false`，不降级为“有图即可”。
    """
    blocks: list[dict] = []
    raw_input = payload.get("input") if isinstance(payload, dict) else None
    if isinstance(raw_input, list):
        for message in raw_input:
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") != "input_image":
                    continue
                data = _data_url_bytes(block.get("image_url"))
                blocks.append({
                    "type": "input_image",
                    "decoded": data is not None,
                    "bytes": len(data or b""),
                    "sha256": (hashlib.sha256(data).hexdigest()
                               if data is not None else ""),
                })
    return {
        "count": len(blocks),
        "sha256": [block["sha256"] for block in blocks],
        "blocks_decodable": all(block["decoded"] for block in blocks),
    }
def verify_payload_images(payload: object, images: list[dict] | None) -> dict:
    """对照登记图片与最终 payload：数量、顺序、字节摘要必须完全一致。"""
    facts = payload_image_facts(payload)
    expected = [str(item.get("sha256") or "") for item in images or []]
    reasons: list[str] = []
    if not expected:
        reasons.append("no-images-registered")
    if not facts["blocks_decodable"]:
        reasons.append("image-block-undecodable")
    if facts["count"] != len(expected):
        reasons.append("image-count-mismatch")
    if facts["sha256"] != expected:
        reasons.append("image-sha-mismatch")
    verified = bool(expected) and not reasons
    return {
        "schema": IMAGE_DELIVERY_SCHEMA,
        "payload_image_count": facts["count"],
        "payload_images_sha256": facts["sha256"],
        "expected_images_sha256": expected,
        "verified": verified,
        "reason": ",".join(reasons),
    }
def image_delivery(images: list[dict] | None, payload: object | None, *,
                   received: bool = False, basis: str = "",
                   failure: dict | None = None) -> dict:
    """图片交付三态：登记路径 → 请求附着 → 上游成功响应（不是“模型看见”）。

    - `path_registered`：调用方给出的文件被读取并算出指纹；只有路径或文件名
      不算交付。
    - `payload_attached`：最终出站请求体里确有同数量、同顺序、同字节的
      `input_image` 块；未校验通过时调用不得发送。
    - `received_by_model`：仅在同一次尝试“带图请求 + 上游返回成功响应”时为真，
      basis 明确写成上游接受并响应，不宣称模型解析了像素或给出了视觉判断。
    """
    public = image_public_metadata(images)
    attached = (verify_payload_images(payload, images)
                if payload is not None else {
                    "schema": IMAGE_DELIVERY_SCHEMA,
                    "payload_image_count": 0,
                    "payload_images_sha256": [],
                    "expected_images_sha256": [item["sha256"] for item in public],
                    "verified": False,
                    "reason": "payload-not-built",
                })
    confirmed = bool(received and attached.get("verified") and public)
    return {
        "schema": IMAGE_DELIVERY_SCHEMA,
        "path_registered": {
            "count": len(public),
            "names": [item["name"] for item in public],
            "sha256": [item["sha256"] for item in public],
        },
        "payload_attached": attached,
        "received_by_model": {
            "confirmed": confirmed,
            "basis": (str(basis) if confirmed and basis else
                      ("no-image-payload" if not public else
                       "not-confirmed")),
            "note": ("仅表示上游接受了带图请求并返回成功响应；不证明模型解析了"
                     "像素，也不代替审查结论。"),
        },
        "failure": failure or None,
    }
