"""确定性专业工程/商务图表绘制脚本：基于 Pillow 原生绘制高分辨率施工进度横道图 (Gantt)、组织管理架构图 (OrgTree) 与工艺流程图 (Flow)。

青天防废标与防查重特性：
1. 暗标（`--blind`）模式强制纯黑白线条与斜线填充，自动剥离 `★/◆/▲` 等特殊符号，防止被判定为暗标暗号废标；
2. 所有输出 PNG 执行零元数据净化（不写入任何 Software / Comment 文本块）；
3. 支持基于 `project_key` 自动派生的 `variant`（0 / 1 / 2 三套合规工程拓扑变体），降低跨项目/同标段图表视觉感知哈希（dHash）重合度。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from packages.doc_engine.similarity_radar import extract_project_identity

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]

BOLD_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    *FONT_CANDIDATES,
]

_BLIND_SPECIAL_SYM_RE = re.compile(r"[★☆◆◇▲△※㊣⊕]")


def _load_font(size: int, bold: bool = False):
    """加载系统原生清晰中文字体，避免任何中文方块乱码。"""
    for fp in (BOLD_FONT_CANDIDATES if bold else FONT_CANDIDATES):
        if Path(fp).is_file():
            try:
                return ImageFont.truetype(fp, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _sanitize_chart_text(text: str, monochrome: bool) -> str:
    """暗标模式下自动清除特殊星号/菱形装饰符，且剥离图题前缀冗余图号。"""
    cleaned = str(text or "").strip()
    if monochrome:
        cleaned = _BLIND_SPECIAL_SYM_RE.sub("", cleaned)
    return cleaned


def _save_clean_png(img: Image.Image, out_path: Path) -> None:
    """以纯净无元数据方式保存 PNG（清空 EXIF 与 PNG tEXt/iTXt 块）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.info.clear()
    empty_meta = PngImagePlugin.PngInfo()
    img.save(str(out_path), format="PNG", pnginfo=empty_meta)


def _palette(monochrome: bool) -> dict[str, str]:
    """根据明标彩色主题或暗标纯黑白主题返回合规配色表（暗标所有灰阶均严格满足 R=G=B）。"""
    if monochrome:
        return {
            "bg": "#FFFFFF",
            "fg": "#000000",
            "muted": "#000000",
            "border": "#000000",
            "grid": "#888888",
            "header_bg": "#FFFFFF",
            "stripe": "#FFFFFF",
            "bar_normal": "#FFFFFF",
            "bar_critical": "#000000",
            "card_bg": "#FFFFFF",
            "badge_bg": "#FFFFFF",
        }
    return {
        "bg": "#FFFFFF",
        "fg": "#0F172A",
        "muted": "#475569",
        "border": "#334155",
        "grid": "#CBD5E1",
        "header_bg": "#EFF6FF",
        "stripe": "#F8FAFC",
        "bar_normal": "#2563EB",
        "bar_critical": "#DC2626",
        "card_bg": "#F8FAFC",
        "badge_bg": "#FEF3C7",
    }


def _draw_centered_text(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], text: str, font, fill: str) -> None:
    """在矩形框内水平垂直居中绘制单行或多行文本。"""
    x0, y0, x1, y1 = box
    bbox = draw.multiline_textbbox((0, 0), text, font=font, spacing=4, align="center")
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = x0 + max(4, (x1 - x0 - tw) // 2)
    ty = y0 + max(2, (y1 - y0 - th) // 2)
    draw.multiline_text((tx, ty), text, font=font, fill=fill, spacing=4, align="center")


def render_gantt_chart(spec: dict[str, Any], out_path: Path, monochrome: bool = False, variant: int = 0) -> dict[str, Any]:
    """
    绘制高分辨率施工总进度计划横道图（Gantt Chart）。
    输入 spec 字段：`title`、`total_days`、`tasks: [{name, start, end, critical}]`。
    """
    pal = _palette(monochrome)
    title = _sanitize_chart_text(spec.get("title") or "项目施工总进度计划横道图", monochrome)
    tasks = list(spec.get("tasks") or [])
    if not tasks:
        raise ValueError("甘特图 `tasks` 列表不能为空")

    total_days = max(
        int(spec.get("total_days") or 0),
        max(int(t.get("end") or 1) for t in tasks),
        10,
    )

    v = int(variant) % 3
    width = 2200 + v * 60
    row_h = 62 if v == 1 else (68 if v == 2 else 64)
    top_h = 148 + v * 6
    bottom_h = 82
    height = top_h + len(tasks) * row_h + bottom_h

    img = Image.new("RGB", (width, height), pal["bg"])
    draw = ImageDraw.Draw(img)

    f_title = _load_font(34, bold=True)
    f_hdr = _load_font(22, bold=True)
    f_cell = _load_font(20, bold=False)
    f_small = _load_font(18, bold=False)

    _draw_centered_text(draw, (0, 18, width, 74), title, f_title, pal["fg"])

    col_idx_x = 40
    col_name_x = 120
    col_days_x = 550 if v != 2 else 590
    chart_x0 = 680 if v != 2 else 720
    chart_x1 = width - 50
    chart_w = chart_x1 - chart_x0
    table_top = 86
    table_bottom = top_h + len(tasks) * row_h

    draw.rectangle((col_idx_x, table_top, chart_x1, top_h), fill=pal["header_bg"], outline=pal["border"], width=2)
    draw.rectangle((col_idx_x, table_top, chart_x1, table_bottom), outline=pal["border"], width=2)

    _draw_centered_text(draw, (col_idx_x, table_top, col_name_x, top_h), "序号", f_hdr, pal["fg"])
    _draw_centered_text(draw, (col_name_x, table_top, col_days_x, top_h), "分部分项工序名称", f_hdr, pal["fg"])
    _draw_centered_text(draw, (col_days_x, table_top, chart_x0, top_h), "持续天", f_hdr, pal["fg"])

    step_days = max(5, math.ceil(total_days / 10 / 5) * 5)
    ticks = list(range(0, total_days + 1, step_days))
    if ticks[-1] != total_days:
        ticks.append(total_days)

    for day in ticks:
        gx = chart_x0 + round((day / total_days) * chart_w)
        draw.line((gx, table_top, gx, table_bottom), fill=pal["grid"], width=1)
        label = f"{day}d" if day > 0 else "0"
        draw.text((gx - 12, table_top + 18), label, font=f_small, fill=pal["muted"])

    for i, task in enumerate(tasks):
        ry0 = top_h + i * row_h
        ry1 = ry0 + row_h
        if not monochrome and i % 2 == 1:
            draw.rectangle((col_idx_x + 2, ry0, chart_x1 - 2, ry1), fill=pal["stripe"])
        draw.line((col_idx_x, ry0, chart_x1, ry0), fill=pal["border"], width=1)

        s_day = max(1, int(task.get("start") or 1))
        e_day = max(s_day, min(total_days, int(task.get("end") or s_day)))
        dur = e_day - s_day + 1
        is_crit = bool(task.get("critical", False))

        _draw_centered_text(draw, (col_idx_x, ry0, col_name_x, ry1), str(i + 1), f_cell, pal["fg"])
        name_txt = _sanitize_chart_text(task.get("name") or f"工序 {i + 1}", monochrome)[:22]
        draw.text((col_name_x + 14, ry0 + 18), name_txt, font=f_cell, fill=pal["fg"])
        _draw_centered_text(draw, (col_days_x, ry0, chart_x0, ry1), str(dur), f_cell, pal["fg"])

        bx0 = chart_x0 + round(((s_day - 1) / total_days) * chart_w)
        bx1 = max(bx0 + 14, chart_x0 + round((e_day / total_days) * chart_w))
        by0, by1 = ry0 + 18, ry1 - 18

        if monochrome:
            fill_c = "#000000" if is_crit else "#FFFFFF"
            draw.rectangle((bx0, by0, bx1, by1), fill=fill_c, outline="#000000", width=2)
            if not is_crit:
                hatch_step = 10 + v * 3
                for hx in range(bx0 + 6, bx1, hatch_step):
                    draw.line((hx, by1, min(bx1, hx + 10), by0), fill="#000000", width=1)
        else:
            fill_c = pal["bar_critical"] if is_crit else pal["bar_normal"]
            draw.rounded_rectangle((bx0, by0, bx1, by1), radius=0 if v == 1 else 5, fill=fill_c)

        span_lbl = f"D{s_day}-D{e_day}"
        lbl_x = bx1 + 8 if bx1 + 110 < chart_x1 else max(chart_x0 + 4, bx0 - 105)
        draw.text((lbl_x, ry0 + 20), span_lbl, font=f_small, fill=pal["fg"])

    for vx in (col_name_x, col_days_x, chart_x0):
        draw.line((vx, table_top, vx, table_bottom), fill=pal["border"], width=2)

    leg_y = table_bottom + 24
    if monochrome:
        draw.rectangle((col_idx_x, leg_y, col_idx_x + 36, leg_y + 20), fill="#000000", outline="#000000", width=2)
        draw.text((col_idx_x + 46, leg_y - 2), "关键线路工序", font=f_small, fill="#000000")
        draw.rectangle((col_idx_x + 220, leg_y, col_idx_x + 256, leg_y + 20), fill="#FFFFFF", outline="#000000", width=2)
        draw.text((col_idx_x + 266, leg_y - 2), f"非关键工序（计划总工期：{total_days} 日历天）", font=f_small, fill="#000000")
    else:
        draw.rectangle((col_idx_x, leg_y, col_idx_x + 36, leg_y + 20), fill=pal["bar_critical"])
        draw.text((col_idx_x + 46, leg_y - 2), "关键线路工序", font=f_small, fill=pal["fg"])
        draw.rectangle((col_idx_x + 220, leg_y, col_idx_x + 256, leg_y + 20), fill=pal["bar_normal"])
        draw.text((col_idx_x + 266, leg_y - 2), f"常规工序（计划总工期：{total_days} 日历天）", font=f_small, fill=pal["fg"])

    _save_clean_png(img, out_path)
    return {"type": "gantt", "variant": v, "output": str(out_path), "width": width, "height": height, "task_count": len(tasks)}


def render_org_tree(spec: dict[str, Any], out_path: Path, monochrome: bool = False, variant: int = 0) -> dict[str, Any]:
    """
    绘制项目组织管理架构树图（OrgTree），内置 3 套合规工程拓扑变体：
    - variant 0/1：竖向三层总线式（直框 / 双线宽冠框）；
    - variant 2：左→右横向矩阵指挥树（大幅度拉开视觉感知哈希距离）。
    """
    pal = _palette(monochrome)
    title = _sanitize_chart_text(spec.get("title") or "项目管理组织机构体系图", monochrome)
    root_label = spec.get("root", "项目经理")
    if isinstance(root_label, dict):
        root_label = f"{root_label.get('name', '项目经理')}\n({root_label.get('duty', '全面负责')})"
    root_label = _sanitize_chart_text(str(root_label), monochrome)

    deputies = [_sanitize_chart_text(d, monochrome) for d in (spec.get("deputies") or ["项目技术负责人", "项目生产副经理", "专职安全总监"])]
    depts = list(spec.get("departments") or [])
    if not depts:
        depts = [
            {"name": "工程技术部", "items": ["测量放线组", "道路排水施工队"]},
            {"name": "质量安全部", "items": ["现场质检组", "文明施工督导组"]},
            {"name": "物资合约部", "items": ["材料封样组", "成本核算组"]},
        ]

    v = int(variant) % 3
    f_title = _load_font(32, bold=True)
    f_box_b = _load_font(22, bold=True)
    f_box = _load_font(19, bold=False)

    if v == 2:
        # 横向矩阵指挥树：左侧项目经理 -> 中列副职管理层 -> 右侧职能部门与横排作业组
        width = 1860
        row_h = 110
        height = max(520, 150 + len(depts) * row_h)
        img = Image.new("RGB", (width, height), pal["bg"])
        draw = ImageDraw.Draw(img)
        _draw_centered_text(draw, (0, 18, width, 74), title, f_title, pal["fg"])

        mid_y = (110 + height - 30) // 2
        r_box = (60, mid_y - 48, 300, mid_y + 48)
        draw.rectangle(r_box, fill=pal["header_bg"], outline=pal["border"], width=3)
        _draw_centered_text(draw, r_box, root_label, f_box_b, pal["fg"])

        dep_x0, dep_x1 = 390, 650
        draw.line((300, mid_y, 345, mid_y), fill=pal["border"], width=2)
        if deputies:
            d_span = max(1, len(deputies))
            d_step = (height - 160) // d_span
            d_ys = [120 + i * d_step + d_step // 2 for i in range(d_span)]
            draw.line((345, d_ys[0], 345, d_ys[-1]), fill=pal["border"], width=2)
            for dy, d_txt in zip(d_ys, deputies):
                draw.line((345, dy, dep_x0, dy), fill=pal["border"], width=2)
                db = (dep_x0, dy - 30, dep_x1, dy + 30)
                draw.rectangle(db, fill=pal["card_bg"], outline=pal["border"], width=2)
                _draw_centered_text(draw, db, d_txt, f_box_b, pal["fg"])
                draw.line((dep_x1, dy, 700, dy), fill=pal["border"], width=2)
            draw.line((700, min(d_ys), 700, max(d_ys)), fill=pal["border"], width=2)
        draw.line((700, mid_y, 750, mid_y), fill=pal["border"], width=2)

        dept_ys = [130 + i * row_h + 36 for i in range(len(depts))]
        if len(dept_ys) > 1:
            draw.line((750, dept_ys[0], 750, dept_ys[-1]), fill=pal["border"], width=2)
        for dy, dept in zip(dept_ys, depts):
            draw.line((750, dy, 800, dy), fill=pal["border"], width=2)
            d_rect = (800, dy - 32, 1060, dy + 32)
            draw.rectangle(d_rect, fill=pal["header_bg"], outline=pal["border"], width=2)
            _draw_centered_text(draw, d_rect, _sanitize_chart_text(dept.get("name") or "职能部门", monochrome), f_box_b, pal["fg"])

            sub_items = [_sanitize_chart_text(x, monochrome) for x in (dept.get("items") or [])][:3]
            prev_x = 1060
            for sx_i, s_txt in enumerate(sub_items):
                sx0 = 1110 + sx_i * 235
                sx1 = sx0 + 210
                draw.line((prev_x, dy, sx0, dy), fill=pal["border"], width=2)
                draw.rectangle((sx0, dy - 26, sx1, dy + 26), fill=pal["bg"], outline=pal["border"], width=2)
                _draw_centered_text(draw, (sx0, dy - 26, sx1, dy + 26), s_txt[:13], f_box, pal["fg"])
                prev_x = sx1

        _save_clean_png(img, out_path)
        return {"type": "org_tree", "variant": v, "output": str(out_path), "width": width, "height": height, "departments": len(depts)}

    col_count = max(2, len(depts))
    width = max(1600, col_count * 350 + 140)
    max_sub_items = max((len(d.get("items") or []) for d in depts), default=2)
    height = 550 + max_sub_items * 74

    img = Image.new("RGB", (width, height), pal["bg"])
    draw = ImageDraw.Draw(img)
    _draw_centered_text(draw, (0, 20, width, 74), title, f_title, pal["fg"])

    cx = width // 2
    r_w = 220 if v == 1 else 170
    r_box = (cx - r_w, 96, cx + r_w, 172)
    corner = 0 if v == 1 else 8
    draw.rounded_rectangle(r_box, radius=corner, fill=pal["header_bg"], outline=pal["border"], width=3)
    _draw_centered_text(draw, r_box, root_label, f_box_b, pal["fg"])

    dep_y0, dep_y1 = 224, 292
    draw.line((cx, 172, cx, 198), fill=pal["border"], width=2)
    if deputies:
        span_w = min(width - 200, len(deputies) * 330)
        start_x = cx - span_w // 2
        step_x = span_w // len(deputies)
        centers_2 = [start_x + step_x * i + step_x // 2 for i in range(len(deputies))]
        if len(centers_2) > 1:
            draw.line((centers_2[0], 198, centers_2[-1], 198), fill=pal["border"], width=2)
        for d_cx, d_txt in zip(centers_2, deputies):
            draw.line((d_cx, 198, d_cx, dep_y0), fill=pal["border"], width=2)
            b = (d_cx - 135, dep_y0, d_cx + 135, dep_y1)
            draw.rounded_rectangle(b, radius=corner, fill=pal["card_bg"], outline=pal["border"], width=2)
            _draw_centered_text(draw, b, d_txt, f_box_b, pal["fg"])
            draw.line((d_cx, dep_y1, d_cx, 326), fill=pal["border"], width=2)
        if len(centers_2) > 1:
            draw.line((centers_2[0], 326, centers_2[-1], 326), fill=pal["border"], width=2)
        draw.line((cx, 326, cx, 356), fill=pal["border"], width=2)
    else:
        draw.line((cx, 198, cx, 356), fill=pal["border"], width=2)

    dept_y0, dept_y1 = 384, 452
    margin_x = 70
    usable_w = width - 2 * margin_x
    col_w = usable_w // len(depts)
    dept_centers = [margin_x + col_w * i + col_w // 2 for i in range(len(depts))]
    if len(dept_centers) > 1:
        draw.line((dept_centers[0], 356, dept_centers[-1], 356), fill=pal["border"], width=2)

    for d_cx, dept in zip(dept_centers, depts):
        draw.line((d_cx, 356, d_cx, dept_y0), fill=pal["border"], width=2)
        db = (d_cx - 135, dept_y0, d_cx + 135, dept_y1)
        draw.rounded_rectangle(db, radius=corner, fill=pal["header_bg"], outline=pal["border"], width=2)
        _draw_centered_text(draw, db, _sanitize_chart_text(dept.get("name") or "职能部门", monochrome), f_box_b, pal["fg"])

        sub_items = [_sanitize_chart_text(x, monochrome) for x in (dept.get("items") or [])]
        prev_bottom = dept_y1
        for s_idx, s_txt in enumerate(sub_items):
            sy0 = 478 + s_idx * 70
            sy1 = sy0 + 52
            draw.line((d_cx, prev_bottom, d_cx, sy0), fill=pal["border"], width=2)
            sb = (d_cx - 125, sy0, d_cx + 125, sy1)
            draw.rectangle(sb, fill=pal["bg"], outline=pal["border"], width=2)
            _draw_centered_text(draw, sb, s_txt[:16], f_box, pal["fg"])
            prev_bottom = sy1

    _save_clean_png(img, out_path)
    return {"type": "org_tree", "variant": v, "output": str(out_path), "width": width, "height": height, "departments": len(depts)}


def render_process_flow(spec: dict[str, Any], out_path: Path, monochrome: bool = False, variant: int = 0) -> dict[str, Any]:
    """
    绘制多步施工工艺流程框图（Process Flow）：
    - 暗标模式严格使用纯文字 `[验收点：...]`，绝不渲染 `★/◆` 特殊符号；
    - 根据 `variant`（0: 4列蛇形 / 1: 3列宽卡蛇形 / 2: 2列双轨U型流）自动切换构图，防止跨项目视觉哈希撞车。
    """
    pal = _palette(monochrome)
    title = _sanitize_chart_text(spec.get("title") or "关键施工工艺与质量控制流程图", monochrome)
    steps = list(spec.get("steps") or [])
    if not steps:
        raise ValueError("流程图 `steps` 不能为空")

    v = int(variant) % 3
    target_cols = 4 if v == 0 else (3 if v == 1 else 2)
    cols = min(target_cols, len(steps))
    rows = math.ceil(len(steps) / cols)
    width = 1840 if v == 0 else (1680 if v == 1 else 1480)
    card_h = 132 if v == 1 else 128
    row_pitch = 204
    height = 145 + rows * row_pitch

    img = Image.new("RGB", (width, height), pal["bg"])
    draw = ImageDraw.Draw(img)
    f_title = _load_font(32, bold=True)
    f_step = _load_font(21, bold=True)
    f_desc = _load_font(17, bold=False)

    _draw_centered_text(draw, (0, 20, width, 78), title, f_title, pal["fg"])

    margin_x = 70
    card_w = 350 if cols == 4 else (440 if cols == 3 else 560)
    gap_x = (width - 2 * margin_x - cols * card_w) // max(1, cols - 1) if cols > 1 else 0
    max_chars_per_line = max(16, (card_w - 36) // 18)

    centers: list[tuple[int, int, int, int]] = []
    for idx, st in enumerate(steps):
        r = idx // cols
        c_in_row = idx % cols
        c = (cols - 1 - c_in_row) if (r % 2 == 1) else c_in_row
        x0 = margin_x + c * (card_w + gap_x)
        y0 = 110 + r * row_pitch
        x1, y1 = x0 + card_w, y0 + card_h
        centers.append((x0, y0, x1, y1))

        draw.rounded_rectangle((x0, y0, x1, y1), radius=0 if v == 1 else 8, fill=pal["card_bg"], outline=pal["border"], width=2)
        if v == 1:
            draw.line((x0, y0 + 44, x1, y0 + 44), fill=pal["border"], width=1)
        st_title = f"{idx + 1}. {_sanitize_chart_text(st.get('title', '工序步骤'), monochrome)}"
        draw.text((x0 + 16, y0 + 12), st_title[:max_chars_per_line], font=f_step, fill=pal["fg"])

        detail = _sanitize_chart_text(st.get("detail") or "", monochrome)
        if detail:
            wrapped = "\n".join(
                detail[i : i + max_chars_per_line]
                for i in range(0, min(len(detail), max_chars_per_line * 2), max_chars_per_line)
            )
            draw.multiline_text((x0 + 16, y0 + 50), wrapped, font=f_desc, fill=pal["muted"], spacing=3)

        chk = _sanitize_chart_text(st.get("checkpoint") or "", monochrome)
        if chk:
            badge_box = (x0 + 16, y1 - 30, x1 - 16, y1 - 6)
            draw.rectangle(badge_box, fill=pal["badge_bg"], outline=pal["border"], width=1)
            chk_prefix = "验收控制：" if monochrome else "【验收点】"
            draw.text((x0 + 22, y1 - 29), f"{chk_prefix}{chk[: max_chars_per_line - 5]}", font=f_desc, fill=pal["fg"])

    for i in range(len(centers) - 1):
        ax0, ay0, ax1, ay1 = centers[i]
        bx0, by0, bx1, by1 = centers[i + 1]
        if ay0 == by0:
            if bx0 > ax1:
                sx, sy, ex, ey = ax1, (ay0 + ay1) // 2, bx0, (by0 + by1) // 2
                draw.line((sx, sy, ex, ey), fill=pal["border"], width=3)
                draw.polygon([(ex, ey), (ex - 12, ey - 7), (ex - 12, ey + 7)], fill=pal["border"])
            else:
                sx, sy, ex, ey = ax0, (ay0 + ay1) // 2, bx1, (by0 + by1) // 2
                draw.line((sx, sy, ex, ey), fill=pal["border"], width=3)
                draw.polygon([(ex, ey), (ex + 12, ey - 7), (ex + 12, ey + 7)], fill=pal["border"])
        else:
            sx, sy = (ax0 + ax1) // 2, ay1
            ex, ey = (bx0 + bx1) // 2, by0
            draw.line((sx, sy, ex, ey), fill=pal["border"], width=3)
            draw.polygon([(ex, ey), (ex - 7, ey - 12), (ex + 7, ey - 12)], fill=pal["border"])

    _save_clean_png(img, out_path)
    return {"type": "flow", "variant": v, "output": str(out_path), "width": width, "height": height, "step_count": len(steps)}


def _draw_trade_hatch(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], pattern_idx: int) -> None:
    """在暗标纯黑白模式下为不同工种堆叠柱绘制高辨识度几何纹样（斜线/反斜线/横纹/网格/竖纹），保持 100% R=G=B。"""
    x0, y0, x1, y1 = box
    if y1 - y0 < 6 or x1 - x0 < 6:
        return
    p = pattern_idx % 5
    if p == 0:
        step = 12
        for hx in range(x0 - (y1 - y0), x1, step):
            sx0 = max(x0, hx)
            sy0 = y1 - (sx0 - hx)
            ex1 = min(x1, hx + (y1 - y0))
            ey1 = y1 - (ex1 - hx)
            if sx0 < ex1 and y0 <= ey1 <= y1 and y0 <= sy0 <= y1:
                draw.line((sx0, sy0, ex1, ey1), fill="#000000", width=1)
    elif p == 1:
        for hy in range(y0 + 6, y1, 10):
            draw.line((x0, hy, x1, hy), fill="#000000", width=1)
    elif p == 2:
        for hx in range(x0 + 8, x1, 11):
            draw.line((hx, y0, hx, y1), fill="#000000", width=1)
    elif p == 3:
        for hy in range(y0 + 7, y1, 12):
            draw.line((x0, hy, x1, hy), fill="#000000", width=1)
        for hx in range(x0 + 9, x1, 12):
            draw.line((hx, y0, hx, y1), fill="#000000", width=1)
    else:
        for cy in range(y0 + 6, y1 - 2, 10):
            for cx in range(x0 + 6, x1 - 2, 10):
                draw.rectangle((cx, cy, cx + 2, cy + 2), fill="#000000")


def render_labor_curve(spec: dict[str, Any], out_path: Path, monochrome: bool = False, variant: int = 0) -> dict[str, Any]:
    """
    绘制劳动力动态投入柱状-折线包络图与均衡系数 K 分析图（Labor Curve）。
    输入 spec 字段：
    - `title`: 纯图名（不加“图 X-Y”前缀）；
    - `periods`: `[{label: "路基排水期\\n(D21-D95)", trades: {"道路工": 24, "管道工": 28, ...}}]`（亦支持直接传 `total: 65`）。
    自动计算峰值人数 N_max、平均人数 N_avg 与劳动力均衡系数 K = N_max / N_avg，直接支撑资源均衡性得分点。
    """
    pal = _palette(monochrome)
    title = _sanitize_chart_text(spec.get("title") or "施工期劳动力动态投入柱状与峰值包络图", monochrome)
    periods = list(spec.get("periods") or [])
    if not periods:
        raise ValueError("劳动力动态图 `periods` 阶段列表不能为空")

    trade_names: list[str] = []
    for p in periods:
        trades = p.get("trades")
        if isinstance(trades, dict):
            for k in trades:
                ck = _sanitize_chart_text(k, monochrome)
                if ck and ck not in trade_names:
                    trade_names.append(ck)
    if not trade_names:
        trade_names = ["综合施工作业人员"]

    period_totals: list[int] = []
    normalized_periods: list[tuple[str, dict[str, int], int]] = []
    for idx, p in enumerate(periods):
        lbl = _sanitize_chart_text(p.get("label") or f"阶段{idx + 1}", monochrome)
        raw_trades = p.get("trades")
        if isinstance(raw_trades, dict) and raw_trades:
            t_map = {_sanitize_chart_text(k, monochrome): max(0, int(v or 0)) for k, v in raw_trades.items()}
            tot = sum(t_map.values())
        else:
            tot = max(0, int(p.get("total") or 0))
            t_map = {trade_names[0]: tot}
        period_totals.append(tot)
        normalized_periods.append((lbl, t_map, tot))

    peak_n = max(period_totals) if period_totals else 1
    avg_n = round(sum(period_totals) / max(1, len(period_totals)), 1)
    k_factor = round(peak_n / max(1.0, avg_n), 2)
    y_max = max(10, int(math.ceil(peak_n * 1.22 / 10.0) * 10))

    v = int(variant) % 3
    width = max(1720, 380 + len(normalized_periods) * 210)
    height = 880 if v != 2 else 920

    img = Image.new("RGB", (width, height), pal["bg"])
    draw = ImageDraw.Draw(img)
    f_title = _load_font(32, bold=True)
    f_axis = _load_font(20, bold=True)
    f_lbl = _load_font(18, bold=False)
    f_small = _load_font(17, bold=False)

    _draw_centered_text(draw, (0, 18, width, 74), title, f_title, pal["fg"])

    plot_x0, plot_y0 = 130, 110
    plot_x1, plot_y1 = width - 80, height - 185
    plot_w = plot_x1 - plot_x0
    plot_h = plot_y1 - plot_y0

    # Y 轴网格与人数刻度
    for step_i in range(6):
        val = round(y_max * step_i / 5)
        gy = plot_y1 - round((val / y_max) * plot_h)
        draw.line((plot_x0, gy, plot_x1, gy), fill=pal["grid"], width=1)
        draw.text((plot_x0 - 58, gy - 11), f"{val}人", font=f_small, fill=pal["fg"])

    draw.line((plot_x0, plot_y0, plot_x0, plot_y1), fill=pal["border"], width=3)
    draw.line((plot_x0, plot_y1, plot_x1, plot_y1), fill=pal["border"], width=3)
    draw.text((plot_x0 - 80, plot_y0 - 34), "投入人数(人)", font=f_axis, fill=pal["fg"])

    color_series = ("#2563EB", "#0D9488", "#D97706", "#7C3AED", "#DC2626", "#475569")
    slot_w = plot_w / len(normalized_periods)
    bar_w = min(116 if v == 0 else 102, int(slot_w * 0.56))
    envelope_pts: list[tuple[int, int]] = []

    for i, (lbl, t_map, tot) in enumerate(normalized_periods):
        cx = int(round(plot_x0 + slot_w * (i + 0.5)))
        bx0 = cx - bar_w // 2
        bx1 = cx + bar_w // 2
        curr_bottom = plot_y1

        for t_idx, t_name in enumerate(trade_names):
            cnt = t_map.get(t_name, 0)
            if cnt <= 0:
                continue
            seg_h = max(4, round((cnt / y_max) * plot_h))
            seg_top = max(plot_y0, curr_bottom - seg_h)
            if monochrome:
                draw.rectangle((bx0, seg_top, bx1, curr_bottom), fill="#FFFFFF", outline="#000000", width=2)
                _draw_trade_hatch(draw, (bx0, seg_top, bx1, curr_bottom), t_idx)
            else:
                c_hex = color_series[t_idx % len(color_series)]
                draw.rectangle((bx0, seg_top, bx1, curr_bottom), fill=c_hex, outline="#FFFFFF", width=1)
            curr_bottom = seg_top

        draw.rectangle((bx0, curr_bottom, bx1, plot_y1), fill=None, outline=pal["border"], width=2)
        envelope_pts.append((cx, curr_bottom))
        # 柱顶总人数标签
        _draw_centered_text(draw, (bx0 - 20, curr_bottom - 34, bx1 + 20, curr_bottom - 4), f"{tot}人", f_axis, pal["fg"])
        # X 轴阶段与节点工期标签
        _draw_centered_text(draw, (cx - int(slot_w * 0.46), plot_y1 + 10, cx + int(slot_w * 0.46), plot_y1 + 68), lbl, f_lbl, pal["fg"])

    # 绘制均值基准虚线（N_avg）
    avg_y = plot_y1 - round((avg_n / y_max) * plot_h)
    dash_c = "#000000" if monochrome else "#DC2626"
    for dx in range(plot_x0, plot_x1 - 12, 22):
        draw.line((dx, avg_y, min(plot_x1, dx + 13), avg_y), fill=dash_c, width=2)
    draw.rectangle((plot_x1 - 230, avg_y - 30, plot_x1 - 6, avg_y - 4), fill="#FFFFFF", outline=dash_c, width=1)
    draw.text((plot_x1 - 222, avg_y - 28), f"均值基准 N_avg={avg_n}人", font=f_small, fill=dash_c)

    # 绘制动态峰值包络折线与节点圆点
    env_c = "#000000" if monochrome else "#0F172A"
    if len(envelope_pts) >= 2:
        draw.line(envelope_pts, fill=env_c, width=3)
    for px, py in envelope_pts:
        draw.ellipse((px - 6, py - 6, px + 6, py + 6), fill="#FFFFFF", outline=env_c, width=3)

    # 底部工种图例与劳动力均衡系数 K 指标栏
    leg_y = height - 86
    cur_x = plot_x0
    for t_idx, t_name in enumerate(trade_names[:6]):
        lbox = (cur_x, leg_y, cur_x + 36, leg_y + 22)
        if monochrome:
            draw.rectangle(lbox, fill="#FFFFFF", outline="#000000", width=2)
            _draw_trade_hatch(draw, lbox, t_idx)
        else:
            draw.rectangle(lbox, fill=color_series[t_idx % len(color_series)], outline=pal["border"], width=1)
        draw.text((cur_x + 44, leg_y - 1), t_name[:10], font=f_small, fill=pal["fg"])
        cur_x += 44 + len(t_name[:10]) * 20 + 24

    summary_txt = f"高峰投入 N_max = {peak_n} 人  |  平均投入 N_avg = {avg_n} 人  |  劳动力均衡系数 K = {k_factor}"
    draw.text((plot_x0, leg_y + 36), summary_txt, font=f_axis, fill=pal["fg"])

    _save_clean_png(img, out_path)
    return {
        "type": "labor_curve",
        "variant": v,
        "output": str(out_path),
        "width": width,
        "height": height,
        "peak_labor": peak_n,
        "average_labor": avg_n,
        "balance_coefficient_k": k_factor,
    }


def main() -> int:
    """解析 JSON 图表规格文件并在工作区生成高分辨率无元数据 PNG 配图。"""
    ap = argparse.ArgumentParser(description="Render high-DPI engineering/business charts to PNG")
    ap.add_argument("--spec-file", help="图表规格 JSON 文件路径（支持单个图表对象或 `charts: [...]` 数组）")
    ap.add_argument("--spec-json", help="直接传入内联 JSON 字符串")
    ap.add_argument("--blind", action="store_true", help="启用技术暗标纯黑白无特殊符号模式")
    ap.add_argument("--variant", type=int, default=None, help="可选布局拓扑变体编号（0 | 1 | 2；默认按 project_key 自动派生）")
    args = ap.parse_args()

    workspace_dir = Path(os.environ.get("MAYI_WORKSPACE_DIR") or Path.cwd()).resolve()
    if args.spec_file:
        sp = Path(args.spec_file)
        sp = sp.resolve() if sp.is_absolute() else (workspace_dir / sp).resolve()
        payload = json.loads(sp.read_text(encoding="utf-8"))
    elif args.spec_json:
        payload = json.loads(args.spec_json)
    else:
        raise ValueError("必须传入 `--spec-file` 或 `--spec-json`")

    auto_seed = extract_project_identity(workspace_dir)["style_variant_seed"]
    chart_list = payload.get("charts") if isinstance(payload, dict) and "charts" in payload else [payload]
    generated = []

    for item in chart_list:
        kind = str(item.get("type") or "flow").lower()
        rel_out = str(item.get("output") or f"assets/{kind}.png").replace("\\", "/").lstrip("/")
        out_path = (workspace_dir / rel_out).resolve()
        if not out_path.is_relative_to(workspace_dir):
            raise PermissionError(f"图表输出路径必须位于工作区内: {rel_out}")

        mono = bool(args.blind or item.get("monochrome", False))
        item_variant = args.variant if args.variant is not None else int(item.get("variant", auto_seed))
        if kind == "gantt":
            info = render_gantt_chart(item, out_path, monochrome=mono, variant=item_variant)
        elif kind == "org_tree":
            info = render_org_tree(item, out_path, monochrome=mono, variant=item_variant)
        elif kind == "flow":
            info = render_process_flow(item, out_path, monochrome=mono, variant=item_variant)
        elif kind == "labor_curve":
            info = render_labor_curve(item, out_path, monochrome=mono, variant=item_variant)
        else:
            raise ValueError(f"不支持的图表类型: {kind}（可选: gantt | org_tree | flow | labor_curve）")
        generated.append({**info, "relative_path": rel_out})

    print(json.dumps({"status": "succeeded", "generated_count": len(generated), "charts": generated}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
