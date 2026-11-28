"""合肥“青天大模型”技术标（施工组织设计）五维量化雷达、跨章数理勾稽、六维防雷同联动与全要素防篡改准入证引擎。

法规与技术依据：
1. 合肥市公管局《合肥公共资源交易大模型开发建设与应用管理暂行办法》（合公信〔2025〕82号及2026修订版）；
2. 国家发改委等八部门《关于加快招标投标领域人工智能推广应用的实施意见》（发改法规〔2026〕195号）；
3. 《中华人民共和国招标投标法实施条例》第四十条（异常一致与围串标防范）；
4. 工程建设全文强制性通用规范体系（GB 55001~55038）、住建部令第37号、建办质〔2018〕31号。

AI“类人”评审双层体系：
- 顶层：招标文件《详细评审评分细则》法定采分点（`R-01 ~ R-N`）逐项核销 + “评定分离”优缺点定性模拟评语；
- 底层：五大核心维度量化校准（满分 100：完整性 30 + 针对性 25 + 合规性 20 + 可落地性 15 + 规范性 10），
  叠加单维 ≥75% 木桶底线约束与六维防雷同查重雷达一票否决。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from .docx_auditor import DURATION_DAYS_RE, IMAGE_LINK_RE, audit_markdown_drafts
from .similarity_radar import run_similarity_radar

# 万能空洞套话词库：青天评标针对性审查重点扣分对象
CLICHE_PHRASES = (
    "高度重视",
    "精心组织",
    "科学管理",
    "统筹安排",
    "全力以赴",
    "确保万无一失",
    "做到万无一失",
    "保质保量",
    "狠抓落实",
    "周密部署",
    "真抓实干",
    "常抓不懈",
    "警钟长鸣",
    "精益求精",
    "齐抓共管",
)
CLICHE_RE = re.compile("|".join(re.escape(w) for w in CLICHE_PHRASES))

# “按规范/达标即可”模糊逃避词：若所在句既无具体标准编号也无量化数值，则判定为糊弄性表述
VAGUE_COPOUT_RE = re.compile(
    r"(?:压实度按规范|温度达标|按配合比控制|低于规定值不得|不低于规范要求|按规范频次检测|"
    r"降至规范允许值|符合相关规范要求|满足相关规范规定|按有关规定执行|按规范要求执行|"
    r"配备充足的?(?:机械|人员|设备)|合理安排(?:施工|工期|机械|人员))"
)

# 国家/行业/安徽及合肥地方现行技术标准与法规识别正则（含 GB 55XXX 全文强制通用规范）
STANDARD_CODE_RE = re.compile(
    r"(?:GB(?:/T)?|CJJ(?:/T)?|JGJ(?:/T)?|JTG(?:/T)?|DB34(?:/T)?|CJ/T|NY/T|SL|DL/T|HJ)\s*[\d\-—\.]+|"
    r"(?:住建部|建设部)令第\s*\d+\s*号|建办?质〔\d{4}〕\d+号|合治欠发〔\d{4}〕\d+号|合公信〔\d{4}〕\d+号|"
    r"发改法规〔\d{4}〕\d+号"
)

# 已废止/作废的旧版工程标准与法规黑名单（检出即触发合规红线阻断，防止专业失分与“同错串标预警”）
DEPRECATED_STANDARDS_BLACKLIST: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"\bJGJ\s*46\s*[-—]\s*2005\b", re.IGNORECASE),
        "JGJ 46-2005",
        "已于2025-01-01正式废止，请替换为现行《施工现场临时用电安全技术标准》`JGJ/T 46-2024` 及通用强条 `GB 55034-2022`",
    ),
    (
        re.compile(r"\bGB\s*50202\s*[-—]\s*2002\b", re.IGNORECASE),
        "GB 50202-2002",
        "已废止，请替换为现行 `GB 50202-2018` 及全文强制通用规范 `GB 55003-2021`",
    ),
    (
        re.compile(r"\bGB\s*50204\s*[-—]\s*2002\b", re.IGNORECASE),
        "GB 50204-2002",
        "已废止，请替换为现行 `GB 50204-2015（2024年版）` 及全文强制通用规范 `GB 55008-2021`",
    ),
    (
        re.compile(r"\bGB\s*50300\s*[-—]\s*2001\b", re.IGNORECASE),
        "GB 50300-2001",
        "已废止，请替换为现行《建筑工程施工质量验收统一标准》`GB 50300-2013`",
    ),
    (
        re.compile(r"\bJGJ\s*120\s*[-—]\s*(?:99|1999)\b", re.IGNORECASE),
        "JGJ 120-99",
        "已废止，请替换为现行《建筑基坑支护技术规程》`JGJ 120-2012` 及 `GB 55003-2021`",
    ),
    (
        re.compile(r"\bJTJ\s*034\s*[-—]\s*2000\b", re.IGNORECASE),
        "JTJ 034-2000",
        "已废止，路面基层标准请替换为 `JTG/T F20-2015` 或 `CJJ 1-2008`",
    ),
    (
        re.compile(r"\bGB\s*50268\s*[-—]\s*(?:97|1997)\b", re.IGNORECASE),
        "GB 50268-97",
        "已废止，给水排水管道标准请替换为现行 `GB 50268-2008` 及 `GB 55026`/`GB 55027`",
    ),
    (
        re.compile(r"建质\s*[〔\[（(]2009[〕\]）)]\s*87\s*号"),
        "建质〔2009〕87号",
        "已废止，危大工程管理依据必须更新为 `住建部令第37号` 与 `建办质〔2018〕31号`",
    ),
)

# 技术暗标正文附加红线：拦截企业自称词与特殊暗号装饰符
BLIND_DRAFT_EXTRA_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?:我公司|我司|本公司|本集团|我集团|我局|本院)"),
        "暗标严禁出现“我司/我公司/本集团/我局”等企业自称，请统一使用“投标人”或“项目部”",
    ),
    (
        re.compile(r"[★☆◆◇▲△※㊣⊕]"),
        "暗标严禁在正文或表格中使用 ★/◆/▲/※ 等特殊符号标记（易被判作暗号废标），请改为纯文字方括号如 `【危大】`",
    ),
)

# 定量工程技术参数识别（百分比、强度、温度、尺寸偏差、仪器精度、机械吨位/功率、工期节点）
QUANT_PARAM_RE = re.compile(
    r"(?:≥|≤|±|>|<)\s*\d+(?:\.\d+)?\s*(?:%|‰|MPa|kPa|mm|cm|m|℃|dB|h|min|d|t|kW)?|"
    r"\d+(?:\.\d+)?\s*(?:～|~|-)\s*\d+(?:\.\d+)?\s*(?:%|MPa|kPa|mm|cm|m|℃|遍|min|h|L/m²)|"
    r"\d+(?:\.\d+)?\s*(?:MPa|kPa|℃|dB\(A\)|L/m²|t|kW|m³/d|m²/d|m/d|车次/d)|"
    r"\bD\d{1,3}\s*(?:—|-|~|～)\s*D\d{1,3}\b"
)

# 关键工序“工程量÷工期→日均强度→机械台班产能”可落地性验算特征识别
CAPACITY_CALC_RE = re.compile(
    r"(?:日均(?:出土|开挖|摊铺|安装|完成|施工|外运|产能|强度)|"
    r"台班(?:产能|效率|产量|定额)|单机(?:日产|台班|产能)|"
    r"\d+(?:\.\d+)?\s*(?:m³/d|m²/d|m/d|t/d|m³/台班|m²/台班|m/台班|车/d|车次/d)|"
    r"产能(?:验算|校核|匹配|复核)|工效(?:验算|校核|匹配))"
)

DAY_SPAN_RE = re.compile(r"\bD(\d{1,4})\s*(?:—|--|-|~|～)\s*D(\d{1,4})\b")
CAPACITY_DEFICIT_RE = re.compile(
    r"日均[^\n。；;]{0,22}?(\d+(?:\.\d+)?)\s*(m³/d|m²/d|m/d|t/d)[^\n。；;]{0,48}?"
    r"(?:合计|总产能|总工效|联铺产能|配置产能)[^\n。；;]{0,14}?(\d+(?:\.\d+)?)\s*\2"
)

HEADING_LINE_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
H1_NUM_RE = re.compile(r"^第\s*(\d+)\s*章\b")
SEC_NUM_RE = re.compile(r"^(\d+(?:\.\d+)+)\b")
TABLE_CAPTION_LINE_RE = re.compile(r"^(\*{0,2})表\s*(\d+)[-.](\d+)\s+(.+?)(\*{0,2})$")
FIG_CAPTION_LINE_RE = re.compile(r"^(\*{0,2})图\s*(\d+)[-.](\d+)\s+(.+?)(\*{0,2})$")

DIMENSION_CAPS = {
    "completeness": 30.0,
    "specificity": 25.0,
    "compliance": 20.0,
    "feasibility": 15.0,
    "normativity": 10.0,
}


def compute_drafts_sha256(draft_files: list[Path], workspace_dir: Path | None = None) -> str:
    """计算全部章节草稿文件名与正文的确定性 SHA-256 摘要。"""
    hasher = hashlib.sha256()
    sorted_files = sorted(draft_files, key=lambda p: p.name)
    for fp in sorted_files:
        rel = (
            fp.resolve().relative_to(workspace_dir.resolve()).as_posix()
            if workspace_dir and fp.resolve().is_relative_to(workspace_dir.resolve())
            else fp.name
        )
        content = fp.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(content.encode("utf-8"))
        hasher.update(b"\x00")
    return hasher.hexdigest()


def compute_release_bundle_sha256(
    draft_files: list[Path],
    workspace_dir: Path | None = None,
    blind_mode: bool = False,
) -> str:
    """
    计算交付全要素联合 SHA-256 摘要：
    同时锁死 `drafts/*.md` 正文 + `assets/*.png` 配图二进制内容 + `00-facts.md`/`01-requirements.md` 基线 + `blind_mode` 模式。
    防止签发准入证后私自替换彩色图片、修改事实基线或切换明暗标模式绕检导出。
    """
    hasher = hashlib.sha256()
    hasher.update(f"drafts:{compute_drafts_sha256(draft_files, workspace_dir)}|blind:{int(bool(blind_mode))}".encode("utf-8"))
    hasher.update(b"\x00")

    if workspace_dir is not None:
        ws = workspace_dir.resolve()
        for base_doc in ("00-facts.md", "01-requirements.md"):
            bfp = ws / base_doc
            if bfp.is_file():
                txt = bfp.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip()
                hasher.update(base_doc.encode("utf-8"))
                hasher.update(b"\x00")
                hasher.update(txt.encode("utf-8"))
                hasher.update(b"\x00")

        assets_dir = ws / "assets"
        if assets_dir.is_dir():
            for png in sorted(assets_dir.glob("*.png"), key=lambda p: p.name):
                if png.name.startswith("_"):
                    continue
                img_digest = hashlib.sha256(png.read_bytes()).hexdigest()
                hasher.update(f"asset:{png.name}:{img_digest}".encode("utf-8"))
                hasher.update(b"\x00")

    return hasher.hexdigest()


def _extract_project_anchors(workspace_dir: Path | None) -> list[str]:
    """从 00-facts.md 或 01-requirements.md 提取项目专属地名、编号与精确工程量特征词，用于评估方案针对性。"""
    if workspace_dir is None:
        return []
    anchors: set[str] = set()
    for fname in ("00-facts.md", "01-requirements.md"):
        fp = workspace_dir / fname
        if not fp.is_file():
            continue
        txt = fp.read_text(encoding="utf-8", errors="replace")
        for code in re.findall(r"\b20\d{2}[A-Z]{3,8}\d{3,8}\b", txt):
            anchors.add(code)
        for qty in re.findall(r"\b\d{2,6}\.\d{2,3}\b", txt):
            if not qty.endswith(".00") and not qty.endswith(".000"):
                anchors.add(qty.rstrip("0").rstrip("."))
            anchors.add(qty)
        for road in re.findall(r"[\u4e00-\u9fff]{2,5}(?:路|街|大道|地块|交口|支路)", txt):
            if road not in {"规划支路", "城市支路", "市政道路", "既有道路", "施工道路", "临时道路"}:
                anchors.add(road)
    return sorted(a for a in anchors if len(a) >= 3)[:40]


def extract_tender_rubric_codes(workspace_dir: Path | None) -> list[str]:
    """从 `01-requirements.md` 提取声明的招标法定细分评分点编号（如 `R-01`、`R-02`），用于校验逐点核销完整性。"""
    if workspace_dir is None:
        return []
    req_fp = workspace_dir / "01-requirements.md"
    if not req_fp.is_file():
        return []
    txt = req_fp.read_text(encoding="utf-8", errors="replace")
    return sorted(set(re.findall(r"\bR-\d{2,3}\b", txt)))


def _extract_expected_duration_days(workspace_dir: Path | None) -> int | None:
    """从 `01-requirements.md` 或 `00-facts.md` 自动识别招标上限总工期日历天。"""
    if workspace_dir is None:
        return None
    for fname in ("01-requirements.md", "00-facts.md"):
        fp = workspace_dir / fname
        if fp.is_file():
            txt = fp.read_text(encoding="utf-8", errors="replace")
            found = {int(m) for m in DURATION_DAYS_RE.findall(txt)}
            if len(found) == 1:
                return next(iter(found))
    return None


def _audit_cross_chapter_consistency(
    draft_files: list[Path],
    workspace_dir: Path | None,
    expected_duration_days: int | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    执行跨章节数理与进度勾稽核查：
    1. 检查正文中所有 `D_start—D_end` 节点区间是否出现 `start > end` 倒挂，或 `end > 总工期上限` 越界；
    2. 检查制图规格文件（`.workspace/charts_spec.json` 或 `charts.json`）中的甘特图 `total_days` 与任务结束日是否与招标总工期矛盾；
    3. 检查产能验算式中是否出现“合计机械台班总产能 < 日均施工强度”的算账赤字硬伤。
    """
    errors: list[dict[str, Any]] = []
    warns: list[dict[str, Any]] = []

    for fp in sorted(draft_files, key=lambda p: p.name):
        rel = (
            fp.resolve().relative_to(workspace_dir.resolve()).as_posix()
            if workspace_dir and fp.resolve().is_relative_to(workspace_dir.resolve())
            else fp.name
        )
        raw = fp.read_text(encoding="utf-8", errors="replace")
        for ln, line in enumerate(raw.splitlines(), start=1):
            for s_str, e_str in DAY_SPAN_RE.findall(line):
                s_day, e_day = int(s_str), int(e_str)
                if s_day > e_day:
                    errors.append({
                        "file": rel,
                        "line": ln,
                        "severity": "error",
                        "message": f"[青天跨章工期倒挂] 工期节点 `D{s_day}—D{e_day}` 起始日大于结束日！",
                    })
                elif expected_duration_days is not None and e_day > expected_duration_days:
                    errors.append({
                        "file": rel,
                        "line": ln,
                        "severity": "error",
                        "message": (
                            f"[青天跨章工期越界] 节点 `D{s_day}—D{e_day}` 超出本项目招标总工期上限 `{expected_duration_days} 日历天`！"
                        ),
                    })

            for req_str, unit, cap_str in CAPACITY_DEFICIT_RE.findall(line):
                req_val, cap_val = float(req_str), float(cap_str)
                if cap_val < req_val:
                    errors.append({
                        "file": rel,
                        "line": ln,
                        "severity": "error",
                        "message": (
                            f"[青天产能验算赤字] 第 {ln} 行日均施工强度 `{req_val} {unit}` 大于拟投入机械合计产能 `{cap_val} {unit}`，"
                            "资源配置无法支撑计划工期，请增配机械台数或调整作业天数！"
                        ),
                    })

    if workspace_dir is not None and expected_duration_days is not None:
        for spec_rel in (".workspace/charts_spec.json", "charts.json"):
            spec_fp = workspace_dir / spec_rel
            if not spec_fp.is_file():
                continue
            try:
                spec_data = json.loads(spec_fp.read_text(encoding="utf-8"))
                charts = spec_data.get("charts") if isinstance(spec_data, dict) and "charts" in spec_data else [spec_data]
                for ch_item in charts:
                    if not isinstance(ch_item, dict) or str(ch_item.get("type", "")).lower() != "gantt":
                        continue
                    tasks = ch_item.get("tasks") or []
                    max_task_end = max((int(t.get("end") or 0) for t in tasks if isinstance(t, dict)), default=0)
                    if max_task_end > expected_duration_days:
                        errors.append({
                            "file": spec_rel,
                            "severity": "error",
                            "message": (
                                f"[青天图文口径打架] 横道图配置 `{spec_rel}` 中最晚工序结束于 `D{max_task_end}`，"
                                f"超出招标总工期上限 `{expected_duration_days} 日历天`！"
                            ),
                        })
            except (OSError, ValueError, TypeError):
                pass

    return errors, warns


def run_qingtian_radar(
    draft_files: list[Path],
    workspace_dir: Path | None = None,
    blind_mode: bool = False,
    wall_of_text_limit: int = 330,
    vault_dir: Path | None = None,
) -> dict[str, Any]:
    """
    执行合肥“青天大模型”确定性五维质量雷达 + 跨章数理勾稽 + 六维防雷同查重联合扫描。
    """
    expected_days = _extract_expected_duration_days(workspace_dir)
    base_audit = audit_markdown_drafts(
        draft_files,
        workspace_dir=workspace_dir,
        blind_mode=blind_mode,
        expected_duration_days=expected_days,
    )
    blocking_issues: list[dict[str, Any]] = [
        item for item in base_audit["issues"] if item.get("severity") == "error"
    ]
    warnings: list[dict[str, Any]] = [
        item for item in base_audit["issues"] if item.get("severity") != "error"
    ]

    if not draft_files:
        return {
            "passed_radar": False,
            "radar_score": 0.0,
            "dimension_scores": {k: 0.0 for k in DIMENSION_CAPS},
            "blocking_issues": blocking_issues,
            "warnings": warnings,
            "chapter_metrics": [],
        }

    project_anchors = _extract_project_anchors(workspace_dir)
    referenced_images: set[str] = set()
    chapter_metrics: list[dict[str, Any]] = []

    total_cliches = 0
    total_vague_copouts = 0
    total_deprecated_stds = 0
    total_wall_paragraphs = 0
    total_severe_walls = 0
    total_tables = 0
    total_standard_codes: set[str] = set()
    total_quant_params = 0
    total_capacity_calcs = 0
    heading_chain_breaks = 0
    duplicate_fig_captions = 0
    table_caption_format_errors = 0

    expected_chapter_idx = 1

    for path in sorted(draft_files, key=lambda p: p.name):
        rel_name = (
            path.resolve().relative_to(workspace_dir.resolve()).as_posix()
            if workspace_dir and path.resolve().is_relative_to(workspace_dir.resolve())
            else path.name
        )
        raw_text = path.read_text(encoding="utf-8", errors="replace")
        lines = raw_text.splitlines()
        clean_chars = len(re.sub(r"\s+", "", raw_text))

        ch_num: int | None = None
        expected_h2 = 0
        expected_h3_by_h2: dict[int, int] = {}

        ch_cliches: list[str] = []
        ch_copouts: list[dict[str, Any]] = []
        ch_walls: list[dict[str, Any]] = []
        ch_deprecated: list[str] = []
        ch_standards = set(STANDARD_CODE_RE.findall(raw_text))
        total_standard_codes.update(ch_standards)

        ch_quant_count = len(QUANT_PARAM_RE.findall(raw_text))
        ch_capacity_count = len(CAPACITY_CALC_RE.findall(raw_text))
        total_quant_params += ch_quant_count
        total_capacity_calcs += ch_capacity_count

        ch_anchor_hits = [a for a in project_anchors if a in raw_text]

        in_table = False
        in_code = False
        ch_table_count = 0
        para_buf: list[tuple[int, str]] = []
        prev_non_empty_img: tuple[int, str] | None = None
        seen_table_nums: list[int] = []

        def _flush_paragraph() -> None:
            nonlocal total_wall_paragraphs, total_severe_walls
            if not para_buf:
                return
            start_ln = para_buf[0][0]
            joined = "".join(seg for _, seg in para_buf)
            if joined.startswith("![") or joined.startswith("<!--"):
                para_buf.clear()
                return
            char_len = len(re.sub(r"\s+", "", joined))
            if char_len > wall_of_text_limit:
                total_wall_paragraphs += 1
                is_severe = char_len > 420
                if is_severe:
                    total_severe_walls += 1
                ch_walls.append({"line": start_ln, "chars": char_len, "preview": joined[:55] + "..."})
            para_buf.clear()

        for ln, raw_line in enumerate(lines, start=1):
            stripped = raw_line.strip()

            if stripped.startswith("```"):
                _flush_paragraph()
                in_code = not in_code
                continue
            if in_code:
                continue

            # 0. 检查已废止/作废的旧工程规范标准与暗标特殊标记红线
            for dep_pat, dep_code, dep_fix in DEPRECATED_STANDARDS_BLACKLIST:
                if dep_pat.search(stripped):
                    total_deprecated_stds += 1
                    ch_deprecated.append(f"L{ln}:{dep_code}")
                    blocking_issues.append({
                        "file": rel_name,
                        "line": ln,
                        "severity": "error",
                        "message": f"[青天合规红线·引用已废止标准] 检出作废标准 `{dep_code}`：{dep_fix}",
                    })

            if blind_mode and not stripped.startswith("<!--"):
                for b_pat, b_msg in BLIND_DRAFT_EXTRA_PATTERNS:
                    if b_pat.search(stripped):
                        blocking_issues.append({
                            "file": rel_name,
                            "line": ln,
                            "severity": "error",
                            "message": f"[暗标红线拦截] {b_msg}（原文：`{stripped[:65]}`）",
                        })

            if stripped.startswith("|") and stripped.endswith("|"):
                _flush_paragraph()
                if not in_table:
                    in_table = True
                    ch_table_count += 1
            else:
                in_table = False

            if not stripped:
                _flush_paragraph()
                continue

            # 1. 检查标题层级与编号断链
            hm = HEADING_LINE_RE.match(stripped)
            if hm:
                _flush_paragraph()
                prev_non_empty_img = None
                level = len(hm.group(1))
                title_txt = hm.group(2).strip()
                if level == 1:
                    m1 = H1_NUM_RE.match(title_txt)
                    if m1:
                        ch_num = int(m1.group(1))
                        if ch_num != expected_chapter_idx:
                            heading_chain_breaks += 1
                            blocking_issues.append({
                                "file": rel_name,
                                "line": ln,
                                "severity": "error",
                                "message": f"[青天结构断链] 一级章号跳号：期望 `第{expected_chapter_idx}章`，实际为 `{title_txt}`",
                            })
                        expected_chapter_idx = ch_num + 1
                    else:
                        expected_chapter_idx += 1
                elif level == 2:
                    sm = SEC_NUM_RE.match(title_txt)
                    if sm:
                        parts = [int(x) for x in sm.group(1).split(".")]
                        if len(parts) == 2:
                            if ch_num is not None and parts[0] != ch_num:
                                heading_chain_breaks += 1
                                blocking_issues.append({
                                    "file": rel_name,
                                    "line": ln,
                                    "severity": "error",
                                    "message": f"[青天结构断链] 二级节号 `{sm.group(1)}` 与所属第 {ch_num} 章不匹配",
                                })
                            expected_h2 += 1
                            if parts[1] != expected_h2:
                                heading_chain_breaks += 1
                                blocking_issues.append({
                                    "file": rel_name,
                                    "line": ln,
                                    "severity": "error",
                                    "message": f"[青天结构断链] 二级节号跳号或重号：期望 `{ch_num or parts[0]}.{expected_h2}`，实际为 `{title_txt}`",
                                })
                                expected_h2 = parts[1]
                elif level == 3:
                    sm = SEC_NUM_RE.match(title_txt)
                    if sm:
                        parts = [int(x) for x in sm.group(1).split(".")]
                        if len(parts) == 3:
                            h2_idx = parts[1]
                            expected_h3 = expected_h3_by_h2.get(h2_idx, 0) + 1
                            expected_h3_by_h2[h2_idx] = expected_h3
                            if parts[2] != expected_h3:
                                heading_chain_breaks += 1
                                warnings.append({
                                    "file": rel_name,
                                    "line": ln,
                                    "severity": "warning",
                                    "message": f"三级小节编号不连续：期望 `{parts[0]}.{h2_idx}.{expected_h3}`，实际为 `{title_txt}`",
                                })
                                expected_h3_by_h2[h2_idx] = parts[2]
                continue

            # 2. 检查图片引用与双重题注缺陷
            img_matches = IMAGE_LINK_RE.findall(stripped)
            if img_matches:
                _flush_paragraph()
                for alt_txt, img_src in img_matches:
                    referenced_images.add(img_src.strip().replace("\\", "/"))
                    if alt_txt.strip():
                        prev_non_empty_img = (ln, alt_txt.strip())
                    else:
                        prev_non_empty_img = None
                continue

            fig_cap_m = FIG_CAPTION_LINE_RE.match(stripped)
            if fig_cap_m:
                _flush_paragraph()
                if prev_non_empty_img is not None:
                    duplicate_fig_captions += 1
                    blocking_issues.append({
                        "file": rel_name,
                        "line": ln,
                        "severity": "error",
                        "message": (
                            f"[双重图题冲突] 第 {prev_non_empty_img[0]} 行图片 `![{prev_non_empty_img[1]}]` 已由编译器自动生成居中图题，"
                            f"第 {ln} 行又重复手写 `{stripped}`，会导致 Word 出现两行重复图题。请仅保留 `![图 X-Y 名称](assets/xxx.png)` 单行写法并删去下方手写行。"
                        ),
                    })
                prev_non_empty_img = None
                continue

            prev_non_empty_img = None

            # 3. 检查表题注规范与连续性
            tbl_cap_m = TABLE_CAPTION_LINE_RE.match(stripped)
            if tbl_cap_m:
                _flush_paragraph()
                lead_star, tbl_ch, tbl_seq, _tbl_title, tail_star = tbl_cap_m.groups()
                if lead_star or tail_star:
                    table_caption_format_errors += 1
                    warnings.append({
                        "file": rel_name,
                        "line": ln,
                        "severity": "warning",
                        "message": f"表题注请使用纯文本 `表 {tbl_ch}-{tbl_seq} ...`，勿加粗体星号包裹：`{stripped}`",
                    })
                seq_i = int(tbl_seq)
                expected_tbl_seq = len(seen_table_nums) + 1
                if seq_i != expected_tbl_seq:
                    table_caption_format_errors += 1
                    warnings.append({
                        "file": rel_name,
                        "line": ln,
                        "severity": "warning",
                        "message": f"表编号不连续：期望 `表 {tbl_ch}-{expected_tbl_seq}`，实际为 `{stripped}`",
                    })
                seen_table_nums.append(seq_i)
                continue

            # 4. 扫描套话口号
            for cm in CLICHE_RE.findall(stripped):
                ch_cliches.append(f"L{ln}:{cm}")
                total_cliches += 1

            # 5. 扫描无具体国标或无具体数值支撑的“按规范/达标即可”模糊逃避词
            if VAGUE_COPOUT_RE.search(stripped):
                if stripped.startswith("|"):
                    cells = [c.strip() for c in stripped.strip("|").split("|")]
                    bad_cells = [
                        c for c in cells
                        if VAGUE_COPOUT_RE.search(c)
                        and not STANDARD_CODE_RE.search(c)
                        and not re.search(r"(?:≥|≤|±)\s*\d|\d+\s*(?:%|MPa|℃|mm|cm|dB)", c)
                    ]
                    if bad_cells:
                        total_vague_copouts += len(bad_cells)
                        ch_copouts.append({"line": ln, "snippet": " | ".join(bad_cells)[:80]})
                else:
                    for clause in re.split(r"[。；;！!\n]", stripped):
                        hits_in_clause = VAGUE_COPOUT_RE.findall(clause)
                        if not hits_in_clause:
                            continue
                        has_std = bool(STANDARD_CODE_RE.search(clause))
                        has_num = bool(re.search(r"(?:≥|≤|±)\s*\d|\d+\s*(?:%|MPa|℃|mm|cm|dB)", clause))
                        if not (has_std and has_num):
                            total_vague_copouts += len(hits_in_clause)
                            ch_copouts.append({"line": ln, "snippet": clause.strip()[:85]})

            if stripped.startswith(("- ", "* ", "> ")) or re.match(r"^\d+\.\s+", stripped):
                _flush_paragraph()
                if len(re.sub(r"\s+", "", stripped)) > wall_of_text_limit + 40:
                    total_wall_paragraphs += 1
                    ch_walls.append({"line": ln, "chars": len(stripped), "preview": stripped[:55] + "..."})
            else:
                para_buf.append((ln, stripped))

        _flush_paragraph()
        total_tables += ch_table_count

        for cop in ch_copouts:
            warnings.append({
                "file": rel_name,
                "line": cop["line"],
                "severity": "warning",
                "message": f"[模糊逃避词] 出现无量化指标或无标准编号的空泛表述：`{cop['snippet']}`，请替换为现行规范号+精确数值阈值",
            })

        for wall in ch_walls:
            warnings.append({
                "file": rel_name,
                "line": wall["line"],
                "severity": "warning",
                "message": f"[大段散文墙] 单段连续堆砌 {wall['chars']} 字（`{wall['preview']}`），请拆分为“痛点→定量工艺条目→控制参数表”",
            })

        chapter_metrics.append({
            "file": rel_name,
            "characters": clean_chars,
            "tables": ch_table_count,
            "standards_cited": sorted(ch_standards),
            "standard_count": len(ch_standards),
            "deprecated_standards": ch_deprecated,
            "quant_param_hits": ch_quant_count,
            "capacity_calc_hits": ch_capacity_count,
            "project_anchor_hits": len(ch_anchor_hits),
            "cliche_count": len(ch_cliches),
            "cliche_samples": ch_cliches[:6],
            "vague_copout_count": len(ch_copouts),
            "wall_of_text_count": len(ch_walls),
        })

    # 跨章节数理与进度勾稽核查
    consistency_errors, consistency_warns = _audit_cross_chapter_consistency(
        draft_files, workspace_dir=workspace_dir, expected_duration_days=expected_days
    )
    blocking_issues.extend(consistency_errors)
    warnings.extend(consistency_warns)

    # 联动六维防雷同查重与异常一致雷达（含无历史库冷启动保护）
    sim_report = run_similarity_radar(draft_files, workspace_dir=workspace_dir, vault_dir=vault_dir)
    blocking_issues.extend(sim_report["blocking_issues"])
    warnings.extend(sim_report["warnings"])

    # 检查 assets/*.png 是否全部在正文中被引用，以及暗标下配图是否为纯黑白/纯灰度像素
    unused_assets: list[str] = []
    if workspace_dir is not None and (workspace_dir / "assets").is_dir():
        from PIL import Image

        for png in sorted((workspace_dir / "assets").glob("*.png")):
            if png.name.startswith("_"):
                continue
            rel_png = png.relative_to(workspace_dir).as_posix()
            if rel_png not in referenced_images:
                unused_assets.append(rel_png)
                warnings.append({
                    "file": rel_png,
                    "severity": "warning",
                    "message": f"`assets/` 下的配图未被任何章节草稿引用：{rel_png}",
                })
            elif blind_mode:
                try:
                    with Image.open(png) as im:
                        rgb_im = im.convert("RGB")
                        extrema = rgb_im.getextrema()
                        # 快速采样检查是否存在非灰阶彩色像素 (R != G or G != B)
                        thumb = rgb_im.resize((min(240, rgb_im.width), min(240, rgb_im.height)))
                        px_iter = thumb.get_flattened_data() if hasattr(thumb, "get_flattened_data") else thumb.getdata()
                        colored_px = sum(1 for r, g, b in px_iter if max(r, g, b) - min(r, g, b) > 6)
                        if colored_px > 0 and extrema:
                            blocking_issues.append({
                                "file": rel_png,
                                "severity": "error",
                                "message": (
                                    f"[暗标彩图废标拦截] 配图 `{rel_png}` 检出彩色像素！技术暗标模式下所有插图必须加 `--blind` 渲染为纯黑白线条与斜线填充。"
                                ),
                            })
                except Exception:
                    pass

    if total_vague_copouts >= 3:
        blocking_issues.append({
            "file": "<global_compliance>",
            "severity": "error",
            "message": (
                f"[青天合规红线] 全文检出 {total_vague_copouts} 处“按规范要求/温度达标/低于规定值”等模糊糊弄表述（上限允许 2 处），"
                "必须逐处改为具体国标/行标编号与量化控制数值（如 ≥98%、≥160℃、±20mm）！"
            ),
        })

    if total_wall_paragraphs >= 4 or total_severe_walls >= 2:
        blocking_issues.append({
            "file": "<global_readability>",
            "severity": "error",
            "message": (
                f"[青天版面红线] 全文检出 {total_wall_paragraphs} 处超长不分段“散文墙”（其中 >420 字严重散文墙 {total_severe_walls} 处），"
                "呈现明显普通大模型堆字特征！请按各章行号定位拆解为结构化分项条目与技术参数控制表。"
            ),
        })

    if len(draft_files) >= 4 and total_capacity_calcs == 0:
        blocking_issues.append({
            "file": "<global_feasibility>",
            "severity": "error",
            "message": (
                "[青天可落地性红线] 多章节施组全文未检出任何“工程量÷工期→日均施工强度→投入机械台班产能匹配”定量验算！"
                "请至少在主要施工方案或进度计划章节补充核心工序（如土方开挖外运、管道安装、水稳/沥青摊铺）的日均产能与机械配置闭合验算。"
            ),
        })

    # 计算五维确定性雷达分（满分 100 分）
    n_ch = max(1, len(draft_files))
    # 1. 完整性 (30分)
    s_completeness = 30.0
    s_completeness -= min(18.0, len(base_audit["issues"]) * 4.5)
    s_completeness -= min(12.0, heading_chain_breaks * 4.0)
    s_completeness -= min(6.0, len(unused_assets) * 2.0)
    s_completeness = max(0.0, round(s_completeness, 1))

    # 2. 针对性 (25分) —— 联动冷启动套话率与跨项目雷同惩罚
    anchored_chapters = sum(1 for c in chapter_metrics if c["project_anchor_hits"] >= 2)
    anchor_ratio = anchored_chapters / n_ch if project_anchors else 1.0
    s_specificity = 25.0 * (0.55 + 0.45 * min(1.0, anchor_ratio / 0.8))
    s_specificity -= min(10.0, max(0, total_cliches - 2) * 1.2)
    s_specificity -= min(8.0, sim_report["cold_start_boilerplate_hits"] * 1.5)
    s_specificity -= min(12.0, sim_report["max_global_containment"] * 30.0)
    s_specificity = max(0.0, round(min(25.0, s_specificity), 1))

    # 3. 合规性 (20分) —— 严惩废止标准与模糊词
    valid_std_count = max(0, len(total_standard_codes) - total_deprecated_stds)
    std_bonus_ratio = min(1.0, valid_std_count / max(3, n_ch + 2))
    s_compliance = 12.0 + 8.0 * std_bonus_ratio
    s_compliance -= min(14.0, total_vague_copouts * 2.5 + total_deprecated_stds * 5.0)
    s_compliance = max(0.0, round(min(20.0, s_compliance), 1))

    # 4. 可落地性 (15分) —— 叠加跨章节工期与产能闭合核验
    quant_per_ch = total_quant_params / n_ch
    quant_ratio = min(1.0, quant_per_ch / 14.0)
    cap_ratio = min(1.0, total_capacity_calcs / 3.0) if n_ch >= 4 else min(1.0, (total_capacity_calcs + 1) / 2.0)
    s_feasibility = 9.0 * quant_ratio + 6.0 * cap_ratio - min(8.0, len(consistency_errors) * 4.0)
    s_feasibility = max(0.0, round(min(15.0, s_feasibility), 1))

    # 5. 规范性 (10分)
    tbl_ratio = min(1.0, total_tables / max(2, int(n_ch * 1.8)))
    s_normativity = 6.0 + 4.0 * tbl_ratio
    s_normativity -= min(7.0, total_wall_paragraphs * 1.2 + total_severe_walls * 1.0)
    s_normativity -= min(4.0, duplicate_fig_captions * 2.0 + table_caption_format_errors * 0.5)
    s_normativity = max(0.0, round(min(10.0, s_normativity), 1))

    radar_score = round(
        s_completeness + s_specificity + s_compliance + s_feasibility + s_normativity,
        1,
    )

    return {
        "passed_radar": len(blocking_issues) == 0 and radar_score >= 85.0,
        "radar_score": radar_score,
        "dimension_scores": {
            "completeness": s_completeness,
            "specificity": s_specificity,
            "compliance": s_compliance,
            "feasibility": s_feasibility,
            "normativity": s_normativity,
        },
        "summary": {
            "chapter_count": len(draft_files),
            "total_characters": base_audit["total_characters"],
            "total_tables": total_tables,
            "unique_standards_count": len(total_standard_codes),
            "unique_standards": sorted(total_standard_codes)[:30],
            "deprecated_standards_hits": total_deprecated_stds,
            "total_quant_params": total_quant_params,
            "total_capacity_calcs": total_capacity_calcs,
            "total_cliches": total_cliches,
            "total_vague_copouts": total_vague_copouts,
            "total_wall_paragraphs": total_wall_paragraphs,
            "duplicate_fig_captions": duplicate_fig_captions,
            "unused_assets": unused_assets,
        },
        "similarity_radar": {
            "passed_similarity": sim_report["passed_similarity"],
            "cold_start_mode": sim_report["cold_start_mode"],
            "project_key": sim_report["project_key"],
            "style_variant_seed": sim_report["style_variant_seed"],
            "vault_compared_projects": sim_report["vault_compared_projects"],
            "max_global_containment": sim_report["max_global_containment"],
            "max_global_skeleton_cosine": sim_report["max_global_skeleton_cosine"],
            "total_cross_dup_sentences": sim_report["total_cross_dup_sentences"],
            "cold_start_boilerplate_hits": sim_report["cold_start_boilerplate_hits"],
            "intra_doc_dup_sentences": sim_report["intra_doc_dup_sentences"],
            "image_collisions": sim_report["image_collisions"],
        },
        "blocking_issues": blocking_issues,
        "warnings": warnings[:50],
        "chapter_metrics": chapter_metrics,
        "drafts_sha256": compute_drafts_sha256(draft_files, workspace_dir=workspace_dir),
        "bundle_sha256": compute_release_bundle_sha256(
            draft_files, workspace_dir=workspace_dir, blind_mode=blind_mode
        ),
    }


def parse_inspector_scorecard(
    review_md_path: Path,
    expected_rubric_codes: list[str] | None = None,
) -> dict[str, Any]:
    """
    从青天质检子代理输出的 `03-qingtian-review.md` 中解析并校验结构化评分卡 JSON：
    1. 重新求和校验五维分项得分与上限（30/25/20/15/10）；
    2. 核查招标法定细分采分点（`rubric_items`，若 `01-requirements.md` 定义了 `R-01~Rn`）是否逐项核销且单项得分率 ≥75%；
    3. 提取“评定分离”定性优缺点模拟评语（`qualitative_review`）。
    """
    if not review_md_path.is_file():
        raise FileNotFoundError(f"未找到青天评标质检报告文件: {review_md_path.name}，请先派发 inspector 子代理完成评审。")

    content = review_md_path.read_text(encoding="utf-8", errors="replace")
    json_blocks = re.findall(r"```json\s*(\{.*?\})\s*```", content, flags=re.DOTALL)
    if not json_blocks:
        raise ValueError(
            f"`{review_md_path.name}` 中未包含符合规范的 ```json ... ``` 量化评分卡代码块，"
            "请确保青天质检员在报告末尾按规程输出五维 JSON 评分卡。"
        )

    raw_card = json.loads(json_blocks[-1])
    scores = raw_card.get("scores") or {}
    normalized_scores: dict[str, float] = {}
    for key, max_val in DIMENSION_CAPS.items():
        if key not in scores:
            raise ValueError(f"青天评分卡缺少必选维度字段: `scores.{key}`")
        val = float(scores[key])
        if val < 0.0 or val > max_val:
            raise ValueError(f"维度 `{key}` 得分 {val} 超出合法区间 [0, {max_val}]")
        normalized_scores[key] = round(val, 1)

    recomputed_total = round(sum(normalized_scores.values()), 1)
    blocking_defects = [str(x).strip() for x in (raw_card.get("blocking_defects") or []) if str(x).strip()]
    chapter_rework = list(raw_card.get("chapter_rework") or [])

    # 核查招标文件法定细分采分点核销台账（若存在）
    rubric_items = list(raw_card.get("rubric_items") or [])
    seen_codes: set[str] = set()
    for r_item in rubric_items:
        if not isinstance(r_item, dict):
            continue
        rid = str(r_item.get("id") or "").strip()
        if rid:
            seen_codes.add(rid)
        max_s = float(r_item.get("max_score") or 0.0)
        got_s = float(r_item.get("awarded_score") or 0.0)
        if max_s > 0 and (got_s / max_s) < 0.75:
            blocking_defects.append(
                f"[招标法定评分项失分阻断] 评分项 `{rid} {r_item.get('title', '')}` 仅得 {got_s}/{max_s} 分（低于75%底线），请补强实质性响应内容"
            )

    if expected_rubric_codes and rubric_items:
        missing_codes = [c for c in expected_rubric_codes if c not in seen_codes]
        if missing_codes:
            blocking_defects.append(
                f"[招标评分表核销缺漏] `01-requirements.md` 中声明的法定评分项未在评分卡中逐项核销：{', '.join(missing_codes)}"
            )

    qual_raw = raw_card.get("qualitative_review") or {}
    qualitative_review = {
        "strengths": [str(s).strip() for s in (qual_raw.get("strengths") or []) if str(s).strip()],
        "weaknesses": [str(w).strip() for w in (qual_raw.get("weaknesses") or []) if str(w).strip()],
        "separation_verdict": str(qual_raw.get("separation_verdict") or "RECOMMENDED"),
    }
    if qualitative_review["separation_verdict"].upper() == "RISKY":
        blocking_defects.append("[评定分离定性风险阻断] 质检官定性评估存在明显竞争短板（separation_verdict=RISKY），需消除缺点项后再签发")

    return {
        "inspector": str(raw_card.get("inspector") or "hefei-qingtian-inspector"),
        "scores": normalized_scores,
        "ai_total_score": recomputed_total,
        "verdict": str(raw_card.get("verdict") or ("PASS" if recomputed_total >= 90.0 and not blocking_defects else "REWORK")),
        "blocking_defects": blocking_defects,
        "chapter_rework": chapter_rework,
        "rubric_items": rubric_items,
        "qualitative_review": qualitative_review,
    }


def certify_qingtian_quality(
    workspace_dir: Path,
    draft_files: list[Path],
    review_rel_path: str = "03-qingtian-review.md",
    min_score: float = 90.0,
    blind_mode: bool = False,
    vault_dir: Path | None = None,
) -> dict[str, Any]:
    """
    综合确定性青天五维雷达、六维防雷同查重与独立 AI 类人评标专家评分卡执行终审裁决：
    - 逐维度执行木桶防虚高校准（$S_d = \\min(S_{\\text{AI},d}, 0.65 S_{\\text{AI},d} + 0.35 S_{\\text{radar},d})$），且单维得分率必须 ≥75%；
    - 确定性雷达 `0` 硬伤、防雷同雷达 `0` 撞车、AI 质检官 `0` 阻断缺陷、且校准总分 >= `min_score`（默认 90 分）；
    - 达标后签发与全要素 `bundle_sha256` 强绑定的 `.workspace/qingtian_certificate.json` 准入证。
    """
    workspace_dir = workspace_dir.resolve()
    ws_meta = workspace_dir / ".workspace"
    ws_meta.mkdir(parents=True, exist_ok=True)
    cert_path = ws_meta / "qingtian_certificate.json"
    radar_path = ws_meta / "qingtian_radar.json"

    radar = run_qingtian_radar(
        draft_files,
        workspace_dir=workspace_dir,
        blind_mode=blind_mode,
        vault_dir=vault_dir,
    )
    radar_path.write_text(json.dumps(radar, ensure_ascii=False, indent=2), encoding="utf-8")

    review_path = (workspace_dir / review_rel_path).resolve()
    expected_codes = extract_tender_rubric_codes(workspace_dir)
    try:
        ai_card = parse_inspector_scorecard(review_path, expected_rubric_codes=expected_codes)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        if cert_path.exists():
            cert_path.unlink()
        return {
            "passed": False,
            "min_score": min_score,
            "error": str(exc),
            "radar_score": radar["radar_score"],
            "radar_blocking_issues": radar["blocking_issues"],
        }

    # 分维度木桶防虚高校准 + 单维 ≥75% 底线约束
    calibrated_dimensions: dict[str, float] = {}
    dimension_floor_violations: list[str] = []
    for dim, cap in DIMENSION_CAPS.items():
        ai_d = ai_card["scores"][dim]
        rad_d = radar["dimension_scores"][dim]
        cal_d = round(min(ai_d, ai_d * 0.65 + rad_d * 0.35), 2)
        calibrated_dimensions[dim] = cal_d
        floor_val = round(cap * 0.75, 2)
        if cal_d < floor_val:
            dimension_floor_violations.append(
                f"维度 `{dim}` 校准得分 {cal_d}/{cap} 低于单项75%木桶底线（{floor_val}分）"
            )

    ai_score = ai_card["ai_total_score"]
    radar_score = radar["radar_score"]
    calibrated_score = round(sum(calibrated_dimensions.values()), 1)

    all_ai_defects = list(ai_card["blocking_defects"]) + dimension_floor_violations
    passed = (
        len(radar["blocking_issues"]) == 0
        and len(all_ai_defects) == 0
        and calibrated_score >= min_score
    )

    payload = {
        "passed": passed,
        "min_score": min_score,
        "final_score": calibrated_score,
        "ai_score": ai_score,
        "radar_score": radar_score,
        "calibrated_dimension_scores": calibrated_dimensions,
        "ai_dimension_scores": ai_card["scores"],
        "radar_dimension_scores": radar["dimension_scores"],
        "similarity_radar": radar["similarity_radar"],
        "qualitative_review": ai_card["qualitative_review"],
        "rubric_items_count": len(ai_card["rubric_items"]),
        "radar_blocking_issues": radar["blocking_issues"],
        "ai_blocking_defects": all_ai_defects,
        "chapter_rework": ai_card["chapter_rework"],
        "radar_warnings": radar["warnings"][:25],
        "drafts_sha256": radar["drafts_sha256"],
        "bundle_sha256": radar["bundle_sha256"],
        "review_file": review_rel_path,
        "blind_mode": blind_mode,
        "certified_at": int(time.time()),
    }

    if passed:
        cert_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    elif cert_path.exists():
        cert_path.unlink()

    return payload


def verify_qingtian_release_gate(
    workspace_dir: Path,
    draft_files: list[Path],
    min_score: float = 90.0,
    blind_mode: bool = False,
    vault_dir: Path | None = None,
) -> dict[str, Any]:
    """
    在 `compile_word.py` 编译导出原生 `.docx` 前执行的硬性准入锁死校验：
    1. 核验 `.workspace/qingtian_certificate.json` 有效且 `final_score >= min_score`；
    2. 核验全要素 `bundle_sha256`（含草稿、配图、需求基线与明暗标开关），任何一处篡改立即拒编；
    3. 实时复跑一次五维质量雷达 + 六维防雷同查重雷达，确保零硬红线漏网。
    """
    workspace_dir = workspace_dir.resolve()
    cert_path = workspace_dir / ".workspace" / "qingtian_certificate.json"
    if not cert_path.is_file():
        return {
            "passed": False,
            "reason": (
                "【青天质检门禁拦截】未检测到高标准质检准入证 (`.workspace/qingtian_certificate.json`)！"
                "正式交付前必须先运行 `qingtian_inspect.py --mode radar`、派发 `inspector` 青天评标质检员出具 `03-qingtian-review.md`、"
                f"并通过 `qingtian_inspect.py --mode certify` 达到 ≥{min_score} 分且零红线后，方可编译 Word。"
            ),
        }

    try:
        cert = json.loads(cert_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"passed": False, "reason": f"准入证文件损坏无法读取: {exc}"}

    if not cert.get("passed") or float(cert.get("final_score") or 0.0) < min_score:
        return {
            "passed": False,
            "reason": f"【青天质检门禁拦截】当前得分 {cert.get('final_score')} 未达准入标准 {min_score} 分或存在未消除红线，禁止导出 Word。",
        }

    current_drafts_sha = compute_drafts_sha256(draft_files, workspace_dir=workspace_dir)
    current_bundle_sha = compute_release_bundle_sha256(
        draft_files, workspace_dir=workspace_dir, blind_mode=blind_mode
    )
    if cert.get("drafts_sha256") != current_drafts_sha or (
        cert.get("bundle_sha256") and cert.get("bundle_sha256") != current_bundle_sha
    ):
        return {
            "passed": False,
            "reason": (
                "【青天质检门禁拦截】检测到章节草稿、配图资产或明暗标模式在质检签发后发生了变更（SHA-256 摘要不一致）！"
                "修改草稿或配图后必须重新执行青天质检复审与 `--mode certify` 签发最新准入证，严禁改后跳检直接编译。"
            ),
        }

    live_radar = run_qingtian_radar(
        draft_files,
        workspace_dir=workspace_dir,
        blind_mode=blind_mode,
        vault_dir=vault_dir,
    )
    if live_radar["blocking_issues"]:
        return {
            "passed": False,
            "reason": f"【青天质检门禁拦截】实时复检发现 {len(live_radar['blocking_issues'])} 项硬伤或查重红线未消除",
            "blocking_issues": live_radar["blocking_issues"],
        }

    return {
        "passed": True,
        "final_score": cert["final_score"],
        "ai_score": cert.get("ai_score"),
        "radar_score": cert.get("radar_score"),
        "drafts_sha256": current_drafts_sha,
        "bundle_sha256": current_bundle_sha,
    }
