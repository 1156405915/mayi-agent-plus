"""多模态施工蓝图与盖章扫描件精读引擎（`qwen3-vl-plus` 主力识图 + 清单交叉防幻觉核验 + 本地 RapidOCR 离线兜底）。

核心能力：
1. 高倍蓝图渲染：在 `_PDFIUM_LOCK` 保护下将 `@A3.pdf` 施工蓝图或盖章扫描页按长边 2048~2400px 清晰光栅化，看清细小引出线与尺寸标注；
2. 局部大样裁剪与入标复用：支持按归一化坐标 `[x0, y0, x1, y1]` 放大识别局部节点，并支持将裁剪大样净化元数据后存入 `assets/*.png`（技术暗标模式下自动转为纯黑白灰阶）；
3. `qwen3-vl-plus` 结构化识图与内容寻址缓存：提取图签、空间结构层厚、坡度包角或还原盖章扫描表格，命中本地哈希缓存零重复计费，并原地写回 `.workspace/parsed/*/full.md`；
4. 工程量清单自动交叉核验：将蓝图识读出的沥青型号、管径、水稳配比、混凝土标号与工作区已解析的 Excel 清单交叉比对，拦截视觉读数幻觉；
5. 无感离线保底：当未配置视觉 API Key 或上游网络不可达时，自动降级至本地单实例 RapidOCR，确保主流程永不中断。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable

import httpx
from PIL import Image, ImageOps, PngImagePlugin

from .parser import (
    _PDFIUM_LOCK,
    _ocr_pil_image,
    _safe_cache_slug,
    _sha256_bytes,
    parse_single_file,
)

DEFAULT_VLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_VLM_MODEL = "qwen3-vl-plus"
MAX_VLM_LONG_SIDE = 2400
MAX_VLM_PIXELS = 4_500_000

BLUEPRINT_SYSTEM_PROMPT = (
    "你是资深市政与房建总工程师及施工图识读专家。请严谨、客观地精读输入的工程施工蓝图（CAD图）或盖章扫描文件，"
    "严禁猜测或编造看不清的数字（若局部字迹模糊必须如实标注`[字迹模糊待核]`）。\n"
    "请按以下结构输出高密度 Markdown：\n"
    "1. **图签与文件元信息**：图名、图号（如`路施-02`）、比例尺、设计阶段或发文字号；\n"
    "2. **核心构造层次与空间尺寸参数**：按空间顺序（如机动车道/非机动车道/人行道自上而下各结构层、沟槽/基坑支护断面、交口转弯半径与横坡度、管道直径/壁厚/基础包角）逐一列出精确厚度（cm/mm）、材料配比与技术要求；\n"
    "3. **表格与变更批注完整还原**：若页面含工程数量表、材料表、设计说明或盖红章补疑条款，还原为标准 GFM 管道表格，并标明盖章或手写修改处；\n"
    "4. **施组编制直接可用锚点小结**：提炼 3~6 条可直接写入施工组织设计第3章工艺方案的定量参数。"
)

# 用于蓝图识读结果与 Excel 工程量清单自动交叉比对的关键规格特征正则（注意中文属 \w，须用 ASCII 边界而非 \b）
_SPEC_PATTERNS: dict[str, re.Pattern[str]] = {
    "asphalt_grade": re.compile(r"(?<![A-Za-z0-9])(?:AC|SMA|SUP|OGFC)-\d{1,2}[A-Z]?(?![A-Za-z0-9])", re.IGNORECASE),
    "pipe_dn": re.compile(r"(?<![A-Za-z0-9])(?:DN|De|d)\s*\d{2,4}(?![A-Za-z0-9])"),
    "concrete_grade": re.compile(r"(?<![A-Za-z0-9])C(?:15|20|25|30|35|40|45|50|55|60)(?![A-Za-z0-9])"),
    "csm_dosage": re.compile(r"(?<![0-9.])\d(?:\.\d)?%\s*水泥稳定碎石"),
}


def _is_blind_workspace(workspace_dir: Path | None) -> bool:
    """检查当前工作区 `01-requirements.md` 或 `02-plan.md` 是否已声明属于技术暗标项目。"""
    if workspace_dir is None:
        return False
    for fname in ("01-requirements.md", "02-plan.md"):
        fp = workspace_dir / fname
        if fp.is_file():
            txt = fp.read_text(encoding="utf-8", errors="replace")
            if "技术暗标" in txt or "blind_bidding" in txt:
                return True
    return False


def render_source_page_high_res(
    source_file: Path,
    page_number: int = 1,
    max_long_side: int = MAX_VLM_LONG_SIDE,
) -> tuple[Image.Image, int]:
    """
    将 PDF 指定物理页（1-based）或单张图片加载渲染为适合 `qwen3-vl-plus` 精读的高分辨率 RGB `PIL.Image`。
    返回 `(pil_image, total_pages)`。
    """
    resolved = source_file.resolve()
    ext = resolved.suffix.lower()

    if ext in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}:
        with Image.open(resolved) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            if max(w, h) > max_long_side:
                scale = max_long_side / float(max(w, h))
                rgb = rgb.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
            return rgb, 1

    if ext != ".pdf":
        raise ValueError(f"`inspect_blueprint_vlm` 仅支持 PDF 或图片格式（.pdf/.png/.jpg），当前为: {resolved.name}")

    import pypdfium2 as pdfium

    data = resolved.read_bytes()
    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(data)
        try:
            total_pages = len(doc)
            if page_number < 1 or page_number > total_pages:
                raise ValueError(f"页码 `page_number={page_number}` 超出文档总页数范围 `[1, {total_pages}]`")
            page = doc[page_number - 1]
            try:
                w_pt, h_pt = page.get_size()
                scale = min(
                    3.2,
                    max_long_side / max(1.0, max(w_pt, h_pt)),
                    math.sqrt(MAX_VLM_PIXELS / max(1.0, w_pt * h_pt)),
                )
                bm = page.render(scale=max(1.0, scale))
                try:
                    pil_img = bm.to_pil().convert("RGB")
                finally:
                    bm.close()
            finally:
                page.close()
        finally:
            doc.close()

    return pil_img, total_pages


def apply_normalized_crop(
    img: Image.Image,
    crop_region: list[float] | tuple[float, float, float, float] | None,
) -> Image.Image:
    """按归一化矩形坐标 `[x0, y0, x1, y1]`（取值 0.0~1.0）裁剪局部节点大样并适度锐化对比度。"""
    if crop_region is None:
        return img
    if len(crop_region) != 4:
        raise ValueError("`crop_region` 必须为包含 4 个归一化浮点数的数组 `[x0, y0, x1, y1]`（区间 0.0~1.0）")
    x0, y0, x1, y1 = (float(v) for v in crop_region)
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise ValueError(f"`crop_region={crop_region}` 非法：需满足 `0.0 <= x0 < x1 <= 1.0` 且 `0.0 <= y0 < y1 <= 1.0`")
    w, h = img.size
    box = (
        max(0, int(round(x0 * w))),
        max(0, int(round(y0 * h))),
        min(w, max(1, int(round(x1 * w)))),
        min(h, max(1, int(round(y1 * h)))),
    )
    return img.crop(box)


def save_cropped_blueprint_asset(
    img: Image.Image,
    workspace_dir: Path,
    save_asset_as: str,
    blind_monochrome: bool = False,
) -> dict[str, Any]:
    """
    将蓝图或局部裁剪节点大样净化保存至工作区 `assets/` 目录供章节插图引用：
    - 强制剥离全部 PNG 文本元数据；
    - 若处于技术暗标模式（`blind_monochrome=True`），自动转换为高对比度纯灰阶/黑白图（严格满足 `R=G=B`），杜绝彩图废标。
    """
    ws = workspace_dir.resolve()
    norm_rel = save_asset_as.strip().replace("\\", "/").lstrip("/")
    if not norm_rel.startswith("assets/"):
        norm_rel = f"assets/{Path(norm_rel).name}"
    if not norm_rel.lower().endswith(".png"):
        norm_rel += ".png"

    out_path = (ws / norm_rel).resolve()
    if not out_path.is_relative_to(ws / "assets"):
        raise PermissionError(f"裁剪资产输出路径必须位于 `assets/` 目录内: {save_asset_as}")

    out_img = img
    if blind_monochrome:
        gray = ImageOps.autocontrast(img.convert("L"), cutoff=1)
        out_img = Image.merge("RGB", (gray, gray, gray))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_img.info.clear()
    out_img.save(str(out_path), format="PNG", pnginfo=PngImagePlugin.PngInfo())
    return {
        "asset_path": norm_rel,
        "width": out_img.width,
        "height": out_img.height,
        "monochrome_converted": blind_monochrome,
    }


def call_openai_compatible_vlm(
    pil_img: Image.Image,
    prompt_text: str,
    base_url: str,
    api_key: str,
    model_name: str = DEFAULT_VLM_MODEL,
    timeout_sec: float = 120.0,
) -> str:
    """
    通过标准 OpenAI 兼容 `/chat/completions` 接口调用 `qwen3-vl-plus` 等多模态视觉大模型。
    内置最多 3 次瞬态限流（429）/ 网关抖动（5xx）退避重试。
    """
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    b64_str = base64.b64encode(buf.getvalue()).decode("ascii")
    endpoint = base_url.rstrip("/") + "/chat/completions"

    payload = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": BLUEPRINT_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64_str}"},
                    },
                    {"type": "text", "text": prompt_text},
                ],
            },
        ],
        "max_tokens": 4096,
        "temperature": 0.1,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    last_err: Exception | None = None
    with httpx.Client(timeout=timeout_sec, follow_redirects=True) as client:
        for attempt in range(1, 4):
            try:
                resp = client.post(endpoint, headers=headers, json=payload)
                if resp.status_code in (408, 429) or 500 <= resp.status_code < 600:
                    raise httpx.HTTPStatusError(
                        f"VLM transient HTTP {resp.status_code}: {resp.text[:240]}",
                        request=resp.request,
                        response=resp,
                    )
                resp.raise_for_status()
                body = resp.json()
                choices = body.get("choices") or []
                if not choices:
                    raise ValueError("视觉模型响应中未包含有效 choices")
                content = choices[0].get("message", {}).get("content", "")
                if isinstance(content, list):
                    content = "\n".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
                text_out = str(content or "").strip()
                if not text_out:
                    raise ValueError("视觉模型返回空文本内容")
                return text_out
            except (httpx.TransportError, httpx.HTTPStatusError, TimeoutError) as exc:
                last_err = exc
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                is_retryable = isinstance(exc, (httpx.TransportError, TimeoutError)) or (
                    isinstance(status_code, int) and (status_code in (408, 429) or 500 <= status_code < 600)
                )
                if not is_retryable or attempt == 3:
                    raise
                time.sleep(min(6.0, float(2 ** (attempt - 1))))

    raise RuntimeError(f"视觉识图调用失败: {last_err}")


def cross_verify_blueprint_against_boq(vlm_markdown: str, workspace_dir: Path | None) -> dict[str, Any]:
    """
    工程量清单交叉防幻觉核验器：
    将 `qwen3-vl-plus` 从蓝图中读取的沥青型号（如 `AC-13C`）、管径（如 `DN800`）、混凝土等级（`C30`）、水稳水泥剂量（`4.5%`）
    与工作区已解析的 Excel 清单 / `00-facts.md` 原生电子文本做集合比对，标出“已获清单印证规格”与“疑似读数偏差预警”。
    """
    if workspace_dir is None or not vlm_markdown.strip():
        return {"checked": False, "confirmed_specs": [], "unmatched_warnings": []}

    boq_corpus_parts: list[str] = []
    facts_fp = workspace_dir / "00-facts.md"
    if facts_fp.is_file():
        boq_corpus_parts.append(facts_fp.read_text(encoding="utf-8", errors="replace"))

    manifest_fp = workspace_dir / ".workspace" / "parsed" / "manifest.json"
    if manifest_fp.is_file():
        try:
            manifest = json.loads(manifest_fp.read_text(encoding="utf-8"))
            for doc_item in manifest.get("documents") or []:
                src_p = str(doc_item.get("source_path") or "").lower()
                if src_p.endswith((".xlsx", ".xls", ".csv", ".18zhzb", ".hfzf")) or "清单" in src_p or "控制价" in src_p:
                    rel_md = doc_item.get("parsed_markdown")
                    if rel_md and (workspace_dir / rel_md).is_file():
                        boq_corpus_parts.append(
                            (workspace_dir / rel_md).read_text(encoding="utf-8", errors="replace")[:80_000]
                        )
        except (OSError, ValueError, TypeError):
            pass

    if not boq_corpus_parts:
        return {"checked": False, "confirmed_specs": [], "unmatched_warnings": []}

    corpus = "\n".join(boq_corpus_parts)
    confirmed: list[str] = []
    unmatched_warnings: list[str] = []

    for cat_name, pat in _SPEC_PATTERNS.items():
        vlm_hits = {re.sub(r"\s+", "", m).upper() for m in pat.findall(vlm_markdown)}
        if not vlm_hits:
            continue
        boq_hits = {re.sub(r"\s+", "", m).upper() for m in pat.findall(corpus)}
        if not boq_hits:
            # 清单中未涉及该分项类别时不误报冲突
            continue
        for item in sorted(vlm_hits):
            if item in boq_hits:
                confirmed.append(item)
            else:
                unmatched_warnings.append(
                    f"[蓝图-清单交叉核验提示] 蓝图识读出规格 `{item}`（类别:{cat_name}），"
                    f"但工程量清单中同类别仅见 `{', '.join(sorted(boq_hits)[:6])}`，请结合设计说明或补疑核实是否存在图纸旧版或字迹误读！"
                )

    return {
        "checked": True,
        "confirmed_specs": confirmed,
        "unmatched_warnings": unmatched_warnings,
    }


def _update_parsed_full_md_page(
    source_file: Path,
    workspace_dir: Path,
    source_base: Path | None,
    page_number: int,
    engine_label: str,
    markdown_content: str,
) -> str | None:
    """当对整页 PDF 执行精读后，将高密度结构化结果原地回写至 `.workspace/parsed/*/full.md` 对应物理页槽位。"""
    if source_file.suffix.lower() != ".pdf":
        return None
    resolved = source_file.resolve()
    data = resolved.read_bytes()
    file_hash = _sha256_bytes(data)
    rel_source = (
        resolved.relative_to(source_base.resolve()).as_posix()
        if source_base and resolved.is_relative_to(source_base.resolve())
        else resolved.name
    )
    parsed_root = workspace_dir / ".workspace" / "parsed"
    cache_dir_name = _safe_cache_slug(rel_source, file_hash)
    doc_cache_dir = parsed_root / cache_dir_name
    md_path = doc_cache_dir / "full.md"
    if not md_path.is_file():
        parse_single_file(resolved, parsed_root, source_base=source_base, enable_ocr=False)
    if not md_path.is_file():
        return None

    md_text = md_path.read_text(encoding="utf-8", errors="replace")
    pattern = re.compile(
        rf"(<!-- page: {page_number} -->\n).*?(?=\n\n<!-- page: \d+ -->|\Z)",
        flags=re.DOTALL,
    )
    replacement = f"<!-- page: {page_number} -->\n> [{engine_label} 精读页：第 {page_number} 页]\n{markdown_content.strip()}"
    if pattern.search(md_text):
        updated = pattern.sub(lambda _m, rep=replacement: rep, md_text, count=1)
        md_path.write_text(updated, encoding="utf-8")
    return f".workspace/parsed/{cache_dir_name}/full.md"


def inspect_blueprint_page(
    source_file: Path,
    workspace_dir: Path,
    source_base: Path | None = None,
    page_number: int = 1,
    focus_prompt: str = "",
    crop_region: list[float] | None = None,
    save_asset_as: str | None = None,
    blind_mode: bool | None = None,
    vision_config: dict[str, Any] | None = None,
    vlm_caller: Callable[[Image.Image, str, dict[str, Any]], str] | None = None,
) -> dict[str, Any]:
    """
    施工蓝图（`@A3.pdf`）与盖章扫描页深度识读总入口：
    1. 2400px 超清渲染目标页并按可选 `crop_region` 裁剪局部节点；
    2. 若传入 `save_asset_as`，将裁剪大样净化保存至 `assets/*.png`（暗标项目自动转纯黑白灰阶）；
    3. 优先命中内容寻址 VLM 缓存；未命中时调用 `qwen3-vl-plus`（无 Key 或断网时自动降级本地 RapidOCR）；
    4. 对整页 PDF 识读结果原地更新 `.workspace/parsed/*/full.md`，并执行与 Excel 清单的规格交叉核验。
    """
    resolved = source_file.resolve()
    ws = workspace_dir.resolve()
    rel_source = (
        resolved.relative_to(source_base.resolve()).as_posix()
        if source_base and resolved.is_relative_to(source_base.resolve())
        else resolved.name
    )

    vcfg = dict(vision_config or {})
    v_model = str(vcfg.get("model") or DEFAULT_VLM_MODEL).strip()
    v_base_url = str(vcfg.get("base_url") or DEFAULT_VLM_BASE_URL).strip()
    v_api_key = str(vcfg.get("api_key") or "").strip()

    effective_blind = _is_blind_workspace(ws) if blind_mode is None else bool(blind_mode)

    full_img, total_pages = render_source_page_high_res(resolved, page_number=page_number)
    target_img = apply_normalized_crop(full_img, crop_region)

    saved_asset_info: dict[str, Any] | None = None
    if save_asset_as and save_asset_as.strip():
        saved_asset_info = save_cropped_blueprint_asset(
            target_img,
            workspace_dir=ws,
            save_asset_as=save_asset_as,
            blind_monochrome=effective_blind,
        )

    user_focus = focus_prompt.strip() or (
        f"请精读图纸/扫描件 `{rel_source}` 第 {page_number} 页的全部图签、各结构层厚度与材料配比、关键尺寸引线及表格数据。"
    )

    # 计算内容寻址 VLM 缓存键（源文件 SHA256 + 页码 + 裁剪框 + 提示词 + 视觉模型名）
    file_hash = _sha256_bytes(resolved.read_bytes())
    cache_slug = _safe_cache_slug(rel_source, file_hash)
    cache_dir = ws / ".workspace" / "parsed" / cache_slug / "vlm_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    req_sig = hashlib.sha256(
        json.dumps(
            {"p": page_number, "crop": crop_region, "prompt": user_focus, "model": v_model},
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()[:12]
    cache_file = cache_dir / f"p{page_number:04d}_{req_sig}.json"

    engine_used = v_model
    fallback_reason: str | None = None
    cache_hit = False

    if cache_file.is_file() and (v_api_key or vlm_caller is not None):
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("markdown"):
                extracted_md = str(cached["markdown"])
                engine_used = str(cached.get("engine_used") or v_model)
                cache_hit = True
            else:
                extracted_md = ""
        except (OSError, ValueError, TypeError):
            extracted_md = ""
    else:
        extracted_md = ""

    if not cache_hit:
        if vlm_caller is not None:
            extracted_md = vlm_caller(target_img, user_focus, {"model": v_model, "base_url": v_base_url, "api_key": v_api_key})
            engine_used = v_model
            cache_file.write_text(
                json.dumps({"engine_used": engine_used, "markdown": extracted_md}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        elif v_api_key:
            try:
                extracted_md = call_openai_compatible_vlm(
                    pil_img=target_img,
                    prompt_text=user_focus,
                    base_url=v_base_url,
                    api_key=v_api_key,
                    model_name=v_model,
                )
                engine_used = v_model
                cache_file.write_text(
                    json.dumps({"engine_used": engine_used, "markdown": extracted_md}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception as exc:
                fallback_reason = f"视觉模型 `{v_model}` 调用异常（{type(exc).__name__}: {exc}），已自动降级使用本地 RapidOCR 保底"
                ocr_lines = _ocr_pil_image(target_img)
                extracted_md = "\n".join(ocr_lines).strip() or "[未识别出有效文字]"
                engine_used = "rapidocr_fallback"
        else:
            fallback_reason = "未配置多模态视觉模型 API Key（可在左下角“设置 -> 多模态蓝图识图模型”中填写 `qwen3-vl-plus` 密钥），已自动使用本地 RapidOCR 离线兜底"
            ocr_lines = _ocr_pil_image(target_img)
            extracted_md = "\n".join(ocr_lines).strip() or "[未识别出有效文字]"
            engine_used = "rapidocr_fallback"

    updated_parsed_md: str | None = None
    if crop_region is None and extracted_md and extracted_md != "[未识别出有效文字]":
        updated_parsed_md = _update_parsed_full_md_page(
            source_file=resolved,
            workspace_dir=ws,
            source_base=source_base,
            page_number=page_number,
            engine_label=f"VLM({engine_used})" if engine_used != "rapidocr_fallback" else "RapidOCR",
            markdown_content=extracted_md,
        )

    boq_check = cross_verify_blueprint_against_boq(extracted_md, workspace_dir=ws)

    return {
        "status": "succeeded",
        "source_path": rel_source,
        "page_number": page_number,
        "total_pages": total_pages,
        "image_size": [target_img.width, target_img.height],
        "engine_used": engine_used,
        "cache_hit": cache_hit,
        **({"fallback_reason": fallback_reason} if fallback_reason else {}),
        **({"saved_asset": saved_asset_info} if saved_asset_info else {}),
        **({"updated_parsed_markdown": updated_parsed_md} if updated_parsed_md else {}),
        "boq_cross_check": boq_check,
        "extracted_markdown": extracted_md,
    }
