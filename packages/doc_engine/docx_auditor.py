"""文档草稿与成品 Word 确定性质量体检器（M6+ 青天深化版）：覆盖大纲对齐、工期口径、暗标全要素（正文/表格/彩图/OOXML属性）零痕迹审计与防弹窗死锁测页。"""
from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from PIL import Image

PLACEHOLDER_PATTERNS = [
    (re.compile(r"\b(?:TODO|TBD|FIXME)\b", re.IGNORECASE), "残留英文待办占位符 (TODO/TBD/FIXME)"),
    (re.compile(r"(?:待补充|待完善|待填写|此处略|内容略|后续补充|\[请填写.*?\]|【待.*?】)"), "残留中文未完成占位词"),
    (re.compile(r"(?<![A-Za-z0-9])X{3,}(?![A-Za-z0-9])"), "残留连续 XXX 模糊占位符"),
]

BLIND_BID_FORBIDDEN_PATTERNS = [
    (re.compile(r"(?:我司名称|投标人名称|编制单位)\s*[:：]\s*\S+"), "暗标疑似泄露投标单位署名信息"),
    (re.compile(r"(?:我公司|我司|本公司|本集团|我集团|我局|本院)"), "暗标严禁出现“我司/我公司/本集团”等自称词，请统一改为“投标人”或“项目部”"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "暗标正文疑似出现真实手机号码"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "暗标正文疑似出现电子邮箱地址"),
    (re.compile(r"[★☆◆◇▲△※㊣⊕]"), "暗标严禁出现 ★/◆/▲/※ 等特殊暗号装饰符号"),
]

IMAGE_LINK_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
PLANNED_DRAFT_RE = re.compile(r"drafts/[A-Za-z0-9_\-\u4e00-\u9fff]+\.md")
DURATION_DAYS_RE = re.compile(r"(?:总工期|计划工期|施工工期)[^\n。；;]{0,18}?(\d{2,4})\s*日历天")


def audit_markdown_drafts(
    draft_files: list[Path],
    workspace_dir: Path | None = None,
    min_chapter_chars: int = 200,
    blind_mode: bool = False,
    expected_duration_days: int | None = None,
) -> dict[str, Any]:
    """
    对所有章节 Markdown 草稿执行多维确定性硬检：
    1. 占位符、最低字数、一级标题规范与图片断链检查；
    2. 对照 `02-plan.md`（若存在）核查规划的 `drafts/*.md` 是否全部落盘无缺漏；
    3. 跨章节总工期（`XX 日历天`）口径前后一致性核查；
    4. 暗标模式（`blind_mode=True`）下的署名/自称/手机号/邮箱/特殊暗号符号红线扫描。
    """
    issues: list[dict[str, Any]] = []
    chapter_stats: list[dict[str, Any]] = []

    if not draft_files:
        return {
            "passed": False,
            "error_count": 1,
            "warning_count": 0,
            "issue_count": 1,
            "issues": [{"file": "<none>", "severity": "error", "message": "未找到任何章节草稿文件"}],
            "chapters": [],
        }

    if workspace_dir is not None:
        plan_file = workspace_dir / "02-plan.md"
        if plan_file.is_file():
            plan_txt = plan_file.read_text(encoding="utf-8", errors="replace")
            planned_rels = sorted(set(PLANNED_DRAFT_RE.findall(plan_txt)))
            existing_rels = {
                p.resolve().relative_to(workspace_dir.resolve()).as_posix()
                for p in draft_files
                if p.resolve().is_relative_to(workspace_dir.resolve())
            }
            for req_rel in planned_rels:
                if req_rel not in existing_rels:
                    issues.append({
                        "file": req_rel,
                        "severity": "error",
                        "message": f"`02-plan.md` 中规划的章节文件尚未生成落盘：{req_rel}",
                    })

        if expected_duration_days is None:
            req_file = workspace_dir / "01-requirements.md"
            if req_file.is_file():
                req_txt = req_file.read_text(encoding="utf-8", errors="replace")
                found_days = {int(m) for m in DURATION_DAYS_RE.findall(req_txt)}
                if len(found_days) == 1:
                    expected_duration_days = next(iter(found_days))

    observed_durations: dict[int, list[str]] = {}

    for path in draft_files:
        rel_name = (
            path.resolve().relative_to(workspace_dir.resolve()).as_posix()
            if workspace_dir and path.resolve().is_relative_to(workspace_dir.resolve())
            else path.name
        )
        text = path.read_text(encoding="utf-8").strip()
        clean_chars = len(re.sub(r"\s+", "", text))
        headings = re.findall(r"^(#{1,4})\s+(.+)$", text, flags=re.MULTILINE)
        tables_found = len(re.findall(r"^\|.+\|\s*$", text, flags=re.MULTILINE))
        images_found = len(IMAGE_LINK_RE.findall(text))

        chapter_stats.append({
            "file": rel_name,
            "characters": clean_chars,
            "heading_count": len(headings),
            "table_lines": tables_found,
            "image_count": images_found,
        })

        if clean_chars < min_chapter_chars:
            issues.append({
                "file": rel_name,
                "severity": "error",
                "message": f"章节有效正文字数过少（仅 {clean_chars} 字，低于下限 {min_chapter_chars} 字）",
            })

        if not headings or len(headings[0][0]) != 1:
            issues.append({
                "file": rel_name,
                "severity": "warning",
                "message": "章节文件首级标题建议使用一级标题 `# 第X章 ...` 以确保 Word 目录层级统一",
            })

        for day_str in DURATION_DAYS_RE.findall(text):
            d_val = int(day_str)
            observed_durations.setdefault(d_val, []).append(rel_name)
            if expected_duration_days is not None and d_val > expected_duration_days:
                issues.append({
                    "file": rel_name,
                    "severity": "error",
                    "message": f"工期超限矛盾：文中出现 `{d_val} 日历天`，超出招标要求上限 `{expected_duration_days} 日历天`",
                })

        for line_no, line in enumerate(text.splitlines(), start=1):
            for pattern, reason in PLACEHOLDER_PATTERNS:
                if pattern.search(line):
                    issues.append({
                        "file": rel_name,
                        "line": line_no,
                        "severity": "error",
                        "message": f"{reason}：{line.strip()[:80]}",
                    })

            if blind_mode and not line.strip().startswith("<!--"):
                for b_pat, b_reason in BLIND_BID_FORBIDDEN_PATTERNS:
                    if b_pat.search(line):
                        issues.append({
                            "file": rel_name,
                            "line": line_no,
                            "severity": "error",
                            "message": f"[暗标红线拦截] {b_reason}：{line.strip()[:80]}",
                        })

            if workspace_dir is not None:
                for _alt, img_src in IMAGE_LINK_RE.findall(line):
                    img_path = (workspace_dir / img_src.strip()).resolve()
                    if not img_path.is_file():
                        issues.append({
                            "file": rel_name,
                            "line": line_no,
                            "severity": "error",
                            "message": f"引用的配图文件不存在：{img_src}",
                        })

    if expected_duration_days is None and len(observed_durations) > 1:
        issues.append({
            "file": "<cross_chapter>",
            "severity": "warning",
            "message": f"跨章节检测到多个不同的总工期表述 { {k: v for k, v in observed_durations.items()} }，请核对前后口径是否统一",
        })

    error_count = sum(1 for item in issues if item["severity"] == "error")
    return {
        "passed": error_count == 0,
        "error_count": error_count,
        "warning_count": len(issues) - error_count,
        "issue_count": len(issues),
        "expected_duration_days": expected_duration_days,
        "issues": issues,
        "chapters": chapter_stats,
        "total_characters": sum(c["characters"] for c in chapter_stats),
    }


def _kill_process_tree_win32(pid: int) -> None:
    """在 Windows 下强制回收超时阻塞的 COM 宿主子进程树，防止首次激活弹窗锁死文件。"""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=5,
            check=False,
        )


def measure_real_page_count(docx_path: Path, timeout_sec: int = 35) -> dict[str, Any]:
    """
    调用本机真实排版引擎测量 .docx 实际页数（临时副本隔离 + 短超时进程树强杀 + COM 引用显式释放）。

    关键架构保护：
    - 绝不让 Word/WPS 直接打开 `deliverables/` 下的正式交付文件，而是先拷入隔离临时目录测页；
      即便任务中途被用户取消或 Office 异常崩溃，正式 `.docx` 也绝不会被锁死，更不会在交付目录残留 `~$` 锁文件。
    优先级：Windows Word/WPS COM → LibreOffice 转 PDF 计页 → 不可用。
    """
    docx_path = Path(docx_path).resolve()
    if not docx_path.is_file():
        return {"pages": None, "engine": "unavailable", "error": f"待测页文件不存在: {docx_path}"}

    errors: list[str] = []
    probe_dir = Path(tempfile.mkdtemp(prefix="mayi_page_probe_"))
    probe_docx = probe_dir / "measure_probe.docx"
    try:
        shutil.copy2(docx_path, probe_docx)

        if sys.platform == "win32":
            ps_path = str(probe_docx).replace("'", "''")
            ps = (
                "$ErrorActionPreference='Stop';"
                "$w=New-Object -ComObject Word.Application;$w.Visible=$false;$w.DisplayAlerts=0;"
                "$d=$null;"
                f"try{{$d=$w.Documents.Open('{ps_path}',$false,$true);$d.Repaginate();"
                "Write-Output ('PAGES=' + $d.ComputeStatistics(2))}"
                "finally{"
                "if($d -ne $null){try{$d.Close(0)}catch{};try{[void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($d)}catch{}};"
                "if($w -ne $null){try{$w.Quit(0)}catch{};try{[void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($w)}catch{}};"
                "[GC]::Collect();[GC]::WaitForPendingFinalizers()"
                "}"
            )
            proc: subprocess.Popen[str] | None = None
            try:
                proc = subprocess.Popen(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                stdout, stderr = proc.communicate(timeout=timeout_sec)
                m = re.search(r"PAGES=(\d+)", stdout or "")
                if m:
                    return {"pages": int(m.group(1)), "engine": "word_com", "error": None}
                errors.append(f"word_com: {(stderr or stdout or '').strip()[:200]}")
            except subprocess.TimeoutExpired:
                if proc is not None:
                    _kill_process_tree_win32(proc.pid)
                errors.append(f"word_com: 排版测页超时（>{timeout_sec}s，疑似 Office/WPS 激活弹窗阻塞，已安全强杀回收）")
            except Exception as exc:
                if proc is not None and proc.poll() is None:
                    _kill_process_tree_win32(proc.pid)
                errors.append(f"word_com: {exc}")

        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if soffice:
            proc_lo: subprocess.Popen[bytes] | None = None
            try:
                lo_out = probe_dir / "lo_pdf"
                lo_out.mkdir(parents=True, exist_ok=True)
                proc_lo = subprocess.Popen(
                    [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(lo_out), str(probe_docx)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                proc_lo.communicate(timeout=timeout_sec)
                pdfs = list(lo_out.glob("*.pdf"))
                if pdfs:
                    import pypdfium2 as pdfium

                    pdf = pdfium.PdfDocument(str(pdfs[0]))
                    try:
                        return {"pages": len(pdf), "engine": "libreoffice", "error": None}
                    finally:
                        pdf.close()
                errors.append("libreoffice: 未生成 PDF")
            except subprocess.TimeoutExpired:
                if proc_lo is not None:
                    _kill_process_tree_win32(proc_lo.pid)
                errors.append(f"libreoffice: 转 PDF 超时（>{timeout_sec}s）")
            except Exception as exc:
                if proc_lo is not None and proc_lo.poll() is None:
                    _kill_process_tree_win32(proc_lo.pid)
                errors.append(f"libreoffice: {exc}")

        return {"pages": None, "engine": "unavailable", "error": "; ".join(errors) or "无可用排版引擎"}
    finally:
        # ignore_errors=True 防止 COM 进程退出瞬间短暂延迟释放句柄导致主流程抛异常；系统后续可安全回收临时目录。
        shutil.rmtree(probe_dir, ignore_errors=True)


def _audit_docx_blind_forensics(docx_path: Path, doc: Document) -> list[str]:
    """
    执行技术暗标（`blind_mode=True`）OOXML 底层数字取证与视觉纯黑白全要素审计：
    1. 检查 `core_properties` 与 `docProps/app.xml` 是否残留作者、单位或 `python-docx` 生成器签名；
    2. 检查文档内是否存在批注或修订痕迹（`w:ins` / `w:del` / `w:commentRangeStart`）；
    3. 检查全部表格文字色彩、单元格底纹填充（`w:shd`）与特殊标记；
    4. 逐张解包 `word/media/*` 内嵌图像，验证 100% 纯黑白/灰度像素（零彩色噪点）且无软件签名文本块。
    """
    forensic_issues: list[str] = []

    cp = doc.core_properties
    if (cp.author or "").strip() or (cp.last_modified_by or "").strip():
        forensic_issues.append(
            f"暗标文档属性残留作者/修改人标识（author='{cp.author}', last_modified_by='{cp.last_modified_by}'）"
        )

    # 核查表格内部文字颜色、底纹填充及暗标禁用词/特殊符号
    for t_idx, tbl in enumerate(doc.tables, start=1):
        for row in tbl.rows:
            for cell in row.cells:
                shd_nodes = cell._tc.findall(".//" + qn("w:shd"))
                for shd in shd_nodes:
                    fill_val = (shd.get(qn("w:fill")) or "").strip().upper()
                    if fill_val and fill_val not in ("AUTO", "FFFFFF"):
                        forensic_issues.append(f"暗标模式第 {t_idx} 张表格检测到彩色/灰底填充 (#{fill_val})，暗标表头须为无底纹白底")
                        break
                c_txt = cell.text.strip()
                for b_pat, b_reason in BLIND_BID_FORBIDDEN_PATTERNS:
                    if b_pat.search(c_txt):
                        forensic_issues.append(f"暗标模式第 {t_idx} 张表格发现违规内容（{b_reason}）：{c_txt[:40]}")
                        break
                for cp_para in cell.paragraphs:
                    for run in cp_para.runs:
                        rgb = run.font.color.rgb if run.font and run.font.color else None
                        if rgb is not None and str(rgb) != "000000":
                            forensic_issues.append(f"暗标模式第 {t_idx} 张表格检测到非纯黑文字颜色 (#{rgb})")
                            break

    # 解包检查 OOXML app.xml、修订痕迹与 word/media/* 图像像素纯黑白性
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            names = set(zf.namelist())
            if "docProps/app.xml" in names:
                app_xml = zf.read("docProps/app.xml").decode("utf-8", errors="replace")
                if "python-docx" in app_xml.lower():
                    forensic_issues.append("暗标文件 `docProps/app.xml` 残留 `python-docx` 第三方工具特征码")
            if "word/document.xml" in names:
                doc_xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
                if "<w:ins " in doc_xml or "<w:del " in doc_xml or "<w:commentRangeStart" in doc_xml:
                    forensic_issues.append("暗标文档内部残留修订痕迹或批注标记（w:ins / w:del / comment）")

            for name in sorted(names):
                if not name.startswith("word/media/"):
                    continue
                img_bytes = zf.read(name)
                with Image.open(io.BytesIO(img_bytes)) as im:
                    for meta_k in ("Software", "Author", "Comment", "Description", "Source"):
                        if im.info.get(meta_k):
                            forensic_issues.append(f"暗标内嵌图片 `{name}` 残留 `{meta_k}` 元数据标签")
                    rgb_im = im.convert("RGB")
                    thumb = rgb_im.resize((min(240, rgb_im.width), min(240, rgb_im.height)))
                    px_iter = thumb.get_flattened_data() if hasattr(thumb, "get_flattened_data") else thumb.getdata()
                    colored = sum(1 for r, g, b in px_iter if max(r, g, b) - min(r, g, b) > 6)
                    if colored > 0:
                        forensic_issues.append(f"暗标内嵌图片 `{name}` 检出彩色像素（非纯黑白/灰度图），触发暗标废标红线")
    except Exception as exc:
        forensic_issues.append(f"暗标底层 OOXML 结构核验异常: {exc}")

    # 去重保持简洁可读
    return list(dict.fromkeys(forensic_issues))


def audit_docx_file(
    docx_path: Path,
    blind_mode: bool = False,
    max_pages: int | None = None,
) -> dict[str, Any]:
    """
    打开编译后的 .docx 成品文件，核验原生章节、表格、分节版式以及暗标纯黑白与零元数据痕迹合规性。
    """
    docx_path = Path(docx_path)
    if not docx_path.is_file() or docx_path.stat().st_size == 0:
        return {
            "passed": False,
            "issues": ["目标 DOCX 文件不存在或大小为 0 字节"],
        }

    doc = Document(str(docx_path))
    issues: list[str] = []
    h1_titles: list[str] = []
    total_text_chars = 0

    for p in doc.paragraphs:
        txt = p.text.strip()
        total_text_chars += len(txt)
        if p.style and p.style.name == "Heading 1" and txt:
            h1_titles.append(txt)
        for pattern, reason in PLACEHOLDER_PATTERNS:
            if pattern.search(txt):
                issues.append(f"成品段落发现{reason}：{txt[:60]}")
        if blind_mode:
            for b_pat, b_reason in BLIND_BID_FORBIDDEN_PATTERNS:
                if b_pat.search(txt):
                    issues.append(f"暗标成品段落发现违规内容（{b_reason}）：{txt[:50]}")
                    break
            for run in p.runs:
                rgb = run.font.color.rgb if run.font and run.font.color else None
                if rgb is not None and str(rgb) != "000000":
                    issues.append(f"暗标模式检测到非纯黑字体颜色 (#{rgb})：{txt[:40]}")
                    break

    if blind_mode:
        for sec in doc.sections:
            hdr_txt = "".join(hp.text.strip() for hp in sec.header.paragraphs)
            if hdr_txt:
                issues.append(f"暗标模式页眉不允许出现文字标识：{hdr_txt[:40]}")
                break
        issues.extend(_audit_docx_blind_forensics(docx_path, doc))

    empty_tables = 0
    for tbl in doc.tables:
        cell_texts = [cell.text.strip() for row in tbl.rows for cell in row.cells]
        total_text_chars += sum(len(t) for t in cell_texts)
        if len(tbl.rows) < 2 or not any(cell_texts):
            empty_tables += 1

    if empty_tables > 0:
        issues.append(f"发现 {empty_tables} 个空表或仅有表头无数据行的残缺表格")

    if not h1_titles:
        issues.append("成品文档未检测到任何 Heading 1 一级章节标题")

    landscape_sections = sum(1 for s in doc.sections if s.page_width > s.page_height)
    estimated_pages = max(1, round((total_text_chars / 750.0) + len(doc.tables) * 0.4))

    real_pages: dict[str, Any] | None = None
    if max_pages:
        real_pages = measure_real_page_count(docx_path)
        measured = real_pages["pages"]
        if measured is not None and measured > max_pages:
            issues.append(
                f"真实排版页数 {measured} 页超过招标上限 {max_pages} 页（引擎：{real_pages['engine']}），"
                f"需精简约 {measured - max_pages} 页内容后重新编译"
            )
        elif measured is None and estimated_pages > max_pages:
            issues.append(
                f"无可用排版引擎测页，字符估算 {estimated_pages} 页超过上限 {max_pages} 页，请精简或人工复核"
            )

    return {
        "passed": len(issues) == 0,
        "docx_path": str(docx_path),
        "bytes": docx_path.stat().st_size,
        "section_count": len(doc.sections),
        "landscape_section_count": landscape_sections,
        "heading_1_count": len(h1_titles),
        "heading_1_titles": h1_titles,
        "table_count": len(doc.tables),
        "total_characters": total_text_chars,
        "estimated_pages": estimated_pages,
        "max_pages": max_pages,
        "real_pages": real_pages["pages"] if real_pages else None,
        "page_engine": real_pages["engine"] if real_pages else None,
        "issues": issues,
    }
