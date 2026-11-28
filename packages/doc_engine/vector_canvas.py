"""纯本地精准工程矢量制图底座（轨道二：供代码大模型动态绘制项目定制横断面图、深基坑支护剖面图与路口交通导改图）。

核心设计红线与能力：
1. 禁用文生图扩散模型：100% 采用系统原生中文字库（宋体/黑体/微软雅黑）与 2x 超采样抗锯齿几何原语渲染，汉字与工程尺寸 0 幻觉；
2. 技术暗标物理锁死（`blind_mode=True`）：底层拦截一切 RGB 彩色输入并自动重映射为纯黑线条（`#000000`）、纯白底（`#FFFFFF`）与几何剖面斜线填充，且自动剥离 `★/◆/▲` 特殊符号及图内“图 X-Y”冗余编号；
3. 丰富市政/房建制图原语：内置多层结构剖面填充（土层/混凝土/碎石/砂垫层/沥青/钢材/水体）、双箭头/建筑斜杠尺寸标注线、折线引出标注框、圆管及管基包角断面、指北针与图例框；
4. 几何包围盒防压字/防越界自检器（`validate_geometry`）：保存 PNG 前自动检测所有文字包围盒是否越出画布或相互重叠，一旦压字越界直接抛出含精确像素坐标的 `GeometryLayoutCollisionError`，倒逼微调重绘。
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]

BOLD_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyhbd.ttc",
    *FONT_CANDIDATES,
]

_FIG_NUM_PREFIX_RE = re.compile(r"^图\s*\d+(?:[-.]\d+)*\s*")
_BLIND_SPECIAL_SYM_RE = re.compile(r"[★☆◆◇▲△※㊣⊕]")


class GeometryLayoutCollisionError(ValueError):
    """当定制工程图内检测到文字越出画布边界或两个文字标签包围盒相互重叠压字时抛出。"""


def _parse_rgb(color: str | tuple[int, int, int]) -> tuple[int, int, int]:
    """将十六进制颜色字符串或 RGB 元组解析为标准 `(R, G, B)`。"""
    if isinstance(color, tuple) and len(color) >= 3:
        return int(color[0]), int(color[1]), int(color[2])
    c = str(color or "#000000").strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) == 6:
        try:
            return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
        except ValueError:
            pass
    return 0, 0, 0


class VectorCanvas:
    """
    面向市政道路、给排水管网、房建深基坑及现场平面布置图的高精度 2x 超采样矢量画布。
    所有外部传入的坐标均基于逻辑画布尺寸 `(width, height)`，内部自动放大 `supersample=2` 倍绘制后下采样输出。
    """

    def __init__(
        self,
        width: int = 1800,
        height: int = 1050,
        blind_mode: bool = False,
        supersample: int = 2,
        safe_margin: int = 14,
    ):
        self.width = max(400, int(width))
        self.height = max(300, int(height))
        self.blind_mode = bool(blind_mode)
        self.ss = max(1, min(int(supersample), 3))
        self.safe_margin = max(4, int(safe_margin))

        self._img = Image.new("RGB", (self.width * self.ss, self.height * self.ss), (255, 255, 255))
        self._draw = ImageDraw.Draw(self._img)
        self._text_boxes: list[dict[str, Any]] = []

    def _s(self, val: float) -> int:
        return int(round(float(val) * self.ss))

    def _load_font(self, size: int, bold: bool = False):
        px = max(10, int(round(size * self.ss)))
        for fp in (BOLD_FONT_CANDIDATES if bold else FONT_CANDIDATES):
            if Path(fp).is_file():
                try:
                    return ImageFont.truetype(fp, size=px)
                except OSError:
                    continue
        return ImageFont.load_default()

    def _clean_text(self, text: str, strip_fig_prefix: bool = False) -> str:
        t = str(text or "").strip()
        if strip_fig_prefix:
            t = _FIG_NUM_PREFIX_RE.sub("", t).strip()
        if self.blind_mode:
            t = _BLIND_SPECIAL_SYM_RE.sub("", t)
        return t

    def _stroke_color(self, color: str | tuple[int, int, int] = "#0F172A") -> tuple[int, int, int]:
        """线条与文字颜色锁：暗标模式下任何深浅彩色线条一律锁死为纯黑或中性灰阶（R=G=B）。"""
        r, g, b = _parse_rgb(color)
        if not self.blind_mode:
            return r, g, b
        lum = int(round(0.299 * r + 0.587 * g + 0.114 * b))
        # 避免浅色线条在白底上看不清，超过 170 的浅色描边压回中深灰，其余保持纯黑
        g_val = 0 if lum < 140 else min(150, lum)
        return g_val, g_val, g_val

    def _fill_color(self, color: str | tuple[int, int, int] | None) -> tuple[int, int, int] | None:
        """区域填充颜色锁：暗标模式下除纯黑实心图元外，背景块一律锁死为纯白 `#FFFFFF`（改靠剖面斜线区分材质）。"""
        if color is None:
            return None
        r, g, b = _parse_rgb(color)
        if not self.blind_mode:
            return r, g, b
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        if lum < 35:
            return 0, 0, 0
        return 255, 255, 255

    def _register_text_bbox(self, logic_box: tuple[float, float, float, float], label: str) -> None:
        x0, y0, x1, y1 = logic_box
        # 收缩 2px 容忍行高紧贴，只抓真正压字与越界
        self._text_boxes.append({
            "label": label.replace("\n", " ")[:40],
            "box": (round(x0 + 2, 1), round(y0 + 2, 1), round(x1 - 2, 1), round(y1 - 2, 1)),
        })

    # ------------------------------------------------------------------
    # 基础工程制图原语
    # ------------------------------------------------------------------

    def draw_title(self, title: str, y: float = 22, font_size: int = 30) -> tuple[float, float, float, float]:
        """在画布顶部居中绘制纯图名标题（自动剥离误写的 `图 X-Y` 前缀以防与 Word 自动题注重复）。"""
        clean = self._clean_text(title, strip_fig_prefix=True)
        return self.draw_text(
            (self.width / 2.0, y),
            clean,
            font_size=font_size,
            bold=True,
            anchor="top_center",
        )

    def draw_line(
        self,
        p1: tuple[float, float],
        p2: tuple[float, float],
        color: str = "#0F172A",
        width: float = 2.0,
        dashed: bool = False,
        dash_len: float = 12.0,
        gap_len: float = 7.0,
    ) -> None:
        """绘制实线或工程中心线/地下管线虚线。"""
        sc = self._stroke_color(color)
        lw = max(1, self._s(width))
        x1, y1 = p1
        x2, y2 = p2
        if not dashed:
            self._draw.line((self._s(x1), self._s(y1), self._s(x2), self._s(y2)), fill=sc, width=lw)
            return

        total = math.hypot(x2 - x1, y2 - y1)
        if total < 1e-3:
            return
        ux, uy = (x2 - x1) / total, (y2 - y1) / total
        pos = 0.0
        while pos < total:
            end_pos = min(total, pos + dash_len)
            sx, sy = x1 + ux * pos, y1 + uy * pos
            ex, ey = x1 + ux * end_pos, y1 + uy * end_pos
            self._draw.line((self._s(sx), self._s(sy), self._s(ex), self._s(ey)), fill=sc, width=lw)
            pos += dash_len + gap_len

    def draw_polygon(
        self,
        points: list[tuple[float, float]],
        fill: str | None = None,
        outline: str = "#0F172A",
        width: float = 2.0,
    ) -> None:
        """绘制任意多边形（如梯形放坡路堤、沟槽边坡、导改渠化岛）。"""
        scaled = [(self._s(x), self._s(y)) for x, y in points]
        fc = self._fill_color(fill)
        oc = self._stroke_color(outline)
        self._draw.polygon(scaled, fill=fc, outline=oc, width=max(1, self._s(width)))

    def draw_hatch_rect(
        self,
        box: tuple[float, float, float, float],
        pattern: str = "slash",
        fill: str | None = "#F8FAFC",
        outline: str = "#0F172A",
        width: float = 2.0,
        label: str = "",
        font_size: int = 18,
    ) -> None:
        """
        绘制带工程材质剖面纹样的矩形结构层（完美兼容彩色明标与纯黑白暗标）：
        支持 `pattern`: `"soil"`（素土/路基斜线簇）| `"concrete"`（混凝土骨料三角+砂点）| `"gravel"`（级配碎石/水稳）|
        `"sand"`（中粗砂垫层密点）| `"asphalt"`（沥青面层交叉网格）| `"steel"`（钢板桩/钢管双斜线）| `"water"`（水体断续波纹）| `"none"`。
        """
        x0, y0, x1, y1 = box
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0

        sx0, sy0, sx1, sy1 = self._s(x0), self._s(y0), self._s(x1), self._s(y1)
        fc = self._fill_color(fill)
        oc = self._stroke_color(outline)
        self._draw.rectangle((sx0, sy0, sx1, sy1), fill=fc, outline=oc, width=max(1, self._s(width)))

        pat = (pattern or "none").lower()
        hc = self._stroke_color("#475569" if not self.blind_mode else "#000000")
        lw = max(1, self.ss)

        if pat in ("slash", "soil", "steel", "asphalt"):
            step = self._s(16 if pat != "asphalt" else 12)
            span = (sx1 - sx0) + (sy1 - sy0)
            for idx, d in enumerate(range(step // 2, max(step, span), step)):
                if pat == "soil" and idx % 3 == 2:
                    continue
                px0 = sx0 + d
                py0 = sy0
                if px0 > sx1:
                    py0 += px0 - sx1
                    px0 = sx1
                px1 = sx0
                py1 = sy0 + d
                if py1 > sy1:
                    px1 += py1 - sy1
                    py1 = sy1
                if sx0 <= px0 <= sx1 and sy0 <= py1 <= sy1:
                    self._draw.line((px0, py0, px1, py1), fill=hc, width=lw)
                if pat == "steel":
                    # 双平行紧邻斜线表征金属型钢剖面
                    off = self._s(4)
                    if px0 - off >= sx0 and py1 - off >= sy0:
                        self._draw.line((px0 - off, py0, px1, py1 - off), fill=hc, width=lw)

            if pat == "asphalt":
                for d in range(step // 2, max(step, span), step):
                    px0 = sx1 - d
                    py0 = sy0
                    if px0 < sx0:
                        py0 += sx0 - px0
                        px0 = sx0
                    px1 = sx1
                    py1 = sy0 + d
                    if py1 > sy1:
                        px1 -= py1 - sy1
                        py1 = sy1
                    if sx0 <= px0 <= sx1 and sy0 <= py1 <= sy1:
                        self._draw.line((px0, py0, px1, py1), fill=hc, width=lw)

        elif pat in ("concrete", "gravel"):
            gx_step = self._s(28)
            gy_step = self._s(22)
            r_tri = self._s(4)
            row_i = 0
            for cy in range(sy0 + gy_step // 2, sy1 - r_tri, gy_step):
                shift = (gx_step // 2) if (row_i % 2 == 1) else 0
                for cx in range(sx0 + gx_step // 2 + shift, sx1 - r_tri, gx_step):
                    pts = [(cx, cy - r_tri), (cx - r_tri, cy + r_tri), (cx + r_tri, cy + r_tri)]
                    self._draw.polygon(pts, outline=hc, width=lw)
                    if pat == "concrete" and cx + self._s(10) < sx1 - 2:
                        self._draw.ellipse(
                            (cx + self._s(9), cy - 1, cx + self._s(9) + lw * 2, cy - 1 + lw * 2),
                            fill=hc,
                        )
                row_i += 1

        elif pat == "sand":
            step = self._s(14)
            row_i = 0
            for cy in range(sy0 + step // 2, sy1 - 2, step):
                shift = (step // 2) if (row_i % 2 == 1) else 0
                for cx in range(sx0 + step // 2 + shift, sx1 - 2, step):
                    self._draw.ellipse((cx, cy, cx + lw * 2, cy + lw * 2), fill=hc)
                row_i += 1

        elif pat == "water":
            step_y = self._s(14)
            seg_w = self._s(18)
            gap_w = self._s(10)
            for cy in range(sy0 + step_y // 2, sy1 - 2, step_y):
                cx = sx0 + self._s(8)
                while cx + seg_w < sx1 - 4:
                    self._draw.line((cx, cy, cx + seg_w, cy), fill=hc, width=lw)
                    cx += seg_w + gap_w

        # 重绘外框确保剖面线端头被干净压住
        self._draw.rectangle((sx0, sy0, sx1, sy1), fill=None, outline=oc, width=max(1, self._s(width)))

        if label.strip():
            self.draw_text(
                ((x0 + x1) / 2.0, (y0 + y1) / 2.0),
                label,
                font_size=font_size,
                bold=True,
                anchor="center",
                bg_halo=True,
            )

    def draw_pipe_section(
        self,
        center: tuple[float, float],
        outer_radius: float,
        wall_thickness: float = 7.0,
        bedding_width: float | None = None,
        bedding_height: float | None = None,
        label: str = "",
        font_size: int = 17,
    ) -> None:
        """绘制市政给排水圆形管道横断面及下部混凝土/砂石管基座。"""
        cx, cy = center
        r_out = max(10.0, float(outer_radius))
        r_in = max(4.0, r_out - max(2.0, float(wall_thickness)))

        if bedding_width and bedding_height:
            bw_half = float(bedding_width) / 2.0
            bh = float(bedding_height)
            self.draw_hatch_rect(
                (cx - bw_half, cy, cx + bw_half, cy + r_out + bh),
                pattern="concrete",
                fill="#E2E8F0",
            )

        oc = self._stroke_color("#0F172A")
        ring_fill = (255, 255, 255) if self.blind_mode else (203, 213, 225)
        self._draw.ellipse(
            (self._s(cx - r_out), self._s(cy - r_out), self._s(cx + r_out), self._s(cy + r_out)),
            fill=ring_fill,
            outline=oc,
            width=max(2, self._s(2.2)),
        )
        self._draw.ellipse(
            (self._s(cx - r_in), self._s(cy - r_in), self._s(cx + r_in), self._s(cy + r_in)),
            fill=(255, 255, 255),
            outline=oc,
            width=max(1, self._s(1.8)),
        )
        # 管中心十字轴线
        self.draw_line((cx - r_out * 1.2, cy), (cx + r_out * 1.2, cy), dashed=True, dash_len=8, gap_len=5, width=1.2)
        self.draw_line((cx, cy - r_out * 1.2), (cx, cy + r_out * 1.2), dashed=True, dash_len=8, gap_len=5, width=1.2)

        if label.strip():
            self.draw_text((cx, cy), label, font_size=font_size, bold=True, anchor="center", bg_halo=True)

    def draw_text(
        self,
        xy: tuple[float, float],
        text: str,
        font_size: int = 18,
        bold: bool = False,
        color: str = "#0F172A",
        anchor: str = "top_left",
        bg_halo: bool = False,
        register_collision: bool = True,
    ) -> tuple[float, float, float, float]:
        """绘制单行或多行清晰中文标签，自动记录包围盒供防重叠自检。"""
        clean = self._clean_text(text)
        if not clean:
            return (xy[0], xy[1], xy[0], xy[1])

        font = self._load_font(font_size, bold=bold)
        spacing_px = self._s(4)
        align = "center" if "center" in anchor else ("right" if "right" in anchor else "left")
        bbox = self._draw.multiline_textbbox((0, 0), clean, font=font, spacing=spacing_px, align=align)
        tw_s, th_s = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tw, th = tw_s / self.ss, th_s / self.ss

        x, y = float(xy[0]), float(xy[1])
        if anchor == "center":
            lx0, ly0 = x - tw / 2.0, y - th / 2.0
        elif anchor == "top_center":
            lx0, ly0 = x - tw / 2.0, y
        elif anchor == "bottom_center":
            lx0, ly0 = x - tw / 2.0, y - th
        elif anchor == "middle_left":
            lx0, ly0 = x, y - th / 2.0
        elif anchor == "middle_right":
            lx0, ly0 = x - tw, y - th / 2.0
        else:
            lx0, ly0 = x, y

        logic_box = (lx0, ly0, lx0 + tw, ly0 + th)
        if bg_halo:
            pad = self._s(4)
            self._draw.rectangle(
                (self._s(lx0) - pad, self._s(ly0) - pad, self._s(lx0 + tw) + pad, self._s(ly0 + th) + pad),
                fill=(255, 255, 255),
                outline=None,
            )

        self._draw.multiline_text(
            (self._s(lx0) - bbox[0], self._s(ly0) - bbox[1]),
            clean,
            font=font,
            fill=self._stroke_color(color),
            spacing=spacing_px,
            align=align,
        )
        if register_collision:
            self._register_text_bbox(logic_box, clean)
        return logic_box

    def draw_callout_box(
        self,
        box: tuple[float, float, float, float],
        text: str,
        font_size: int = 17,
        bold: bool = False,
        fill: str = "#FFFFFF",
        outline: str = "#0F172A",
    ) -> tuple[float, float, float, float]:
        """在指定矩形框内绘制带边框和自动换行的工程说明框，并纳入越界与压字碰撞检测。"""
        x0, y0, x1, y1 = box
        clean = self._clean_text(text)
        max_chars = max(6, int((x1 - x0 - 16) / max(10.0, font_size * 0.95)))
        wrapped_lines: list[str] = []
        for raw_ln in clean.splitlines():
            if len(raw_ln) <= max_chars:
                wrapped_lines.append(raw_ln)
            else:
                for i in range(0, len(raw_ln), max_chars):
                    wrapped_lines.append(raw_ln[i : i + max_chars])
        final_txt = "\n".join(wrapped_lines)

        self._draw.rectangle(
            (self._s(x0), self._s(y0), self._s(x1), self._s(y1)),
            fill=self._fill_color(fill),
            outline=self._stroke_color(outline),
            width=max(1, self._s(1.6)),
        )
        self.draw_text(
            ((x0 + x1) / 2.0, (y0 + y1) / 2.0),
            final_txt,
            font_size=font_size,
            bold=bold,
            anchor="center",
            register_collision=False,
        )
        self._register_text_bbox((x0, y0, x1, y1), clean)
        return (x0, y0, x1, y1)

    def draw_leader_callout(
        self,
        target_xy: tuple[float, float],
        elbow_xy: tuple[float, float],
        text: str,
        shelf_len: float = 140.0,
        font_size: int = 17,
        color: str = "#0F172A",
    ) -> tuple[float, float, float, float]:
        """绘制标准工程引出线标注（带箭头指向构造部位 + 折线水平托架 + 托架上方清晰文字）。"""
        tx, ty = target_xy
        ex, ey = elbow_xy
        sc = self._stroke_color(color)
        direction = 1.0 if ex >= tx else -1.0
        end_x = ex + direction * abs(shelf_len)

        self.draw_line((tx, ty), (ex, ey), color=color, width=1.8)
        self.draw_line((ex, ey), (end_x, ey), color=color, width=1.8)

        # 绘制指向 target_xy 的实心箭头
        ang = math.atan2(ey - ty, ex - tx)
        arr_len = 10.0
        arr_half = 0.42
        p_left = (tx + arr_len * math.cos(ang - arr_half), ty + arr_len * math.sin(ang - arr_half))
        p_right = (tx + arr_len * math.cos(ang + arr_half), ty + arr_len * math.sin(ang + arr_half))
        self._draw.polygon(
            [(self._s(tx), self._s(ty)), (self._s(p_left[0]), self._s(p_left[1])), (self._s(p_right[0]), self._s(p_right[1]))],
            fill=sc,
        )

        mid_shelf_x = (ex + end_x) / 2.0
        return self.draw_text(
            (mid_shelf_x, ey - 5),
            text,
            font_size=font_size,
            bold=False,
            color=color,
            anchor="bottom_center",
            bg_halo=True,
        )

    def draw_dim_line(
        self,
        p1: tuple[float, float],
        p2: tuple[float, float],
        label: str,
        offset: float = 0.0,
        tick_style: str = "architectural_tick",
        font_size: int = 16,
        color: str = "#0F172A",
    ) -> tuple[float, float, float, float]:
        """
        绘制标准市政/建筑尺寸标注线（含尺寸界线、两端建筑 45° 斜短线或双箭头、以及居中白底尺寸数字）。
        `offset` 为尺寸线相对 `(p1, p2)` 连线法向偏移像素（正负控制上下/左右侧）。
        """
        x1, y1 = p1
        x2, y2 = p2
        dx, dy = x2 - x1, y2 - y1
        dist = math.hypot(dx, dy)
        if dist < 1e-3:
            return (x1, y1, x1, y1)

        nx, ny = -dy / dist, dx / dist
        d1 = (x1 + nx * offset, y1 + ny * offset)
        d2 = (x2 + nx * offset, y2 + ny * offset)

        if abs(offset) > 2.0:
            ext = 6.0 if offset > 0 else -6.0
            self.draw_line(p1, (d1[0] + nx * ext, d1[1] + ny * ext), color=color, width=1.2)
            self.draw_line(p2, (d2[0] + nx * ext, d2[1] + ny * ext), color=color, width=1.2)

        self.draw_line(d1, d2, color=color, width=1.8)

        if tick_style == "arrow":
            ang = math.atan2(dy, dx)
            sc = self._stroke_color(color)
            al = 9.0
            for tip, base_ang in ((d1, ang), (d2, ang + math.pi)):
                pa = (tip[0] + al * math.cos(base_ang - 0.4), tip[1] + al * math.sin(base_ang - 0.4))
                pb = (tip[0] + al * math.cos(base_ang + 0.4), tip[1] + al * math.sin(base_ang + 0.4))
                self._draw.polygon([(self._s(tip[0]), self._s(tip[1])), (self._s(pa[0]), self._s(pa[1])), (self._s(pb[0]), self._s(pb[1]))], fill=sc)
        else:
            # 建筑制图规范 45° 粗短斜杠起止符
            tx, ty = (dx / dist + nx) * 5.5, (dy / dist + ny) * 5.5
            for pt in (d1, d2):
                self.draw_line((pt[0] - tx, pt[1] - ty), (pt[0] + tx, pt[1] + ty), color=color, width=2.6)

        mid = ((d1[0] + d2[0]) / 2.0, (d1[1] + d2[1]) / 2.0)
        return self.draw_text(mid, label, font_size=font_size, bold=True, color=color, anchor="center", bg_halo=True)

    def draw_north_arrow(self, center_xy: tuple[float, float], radius: float = 26.0) -> None:
        """在平面导改图或施工总平面图右上角绘制标准指北针（`N`）。"""
        cx, cy = center_xy
        sc = self._stroke_color("#0F172A")
        r = max(16.0, float(radius))
        self._draw.ellipse(
            (self._s(cx - r), self._s(cy - r), self._s(cx + r), self._s(cy + r)),
            outline=sc,
            width=max(1, self._s(1.6)),
        )
        # 左半白翼 + 右半黑翼指针
        top = (self._s(cx), self._s(cy - r * 0.78))
        bot = (self._s(cx), self._s(cy + r * 0.45))
        left = (self._s(cx - r * 0.36), self._s(cy + r * 0.68))
        right = (self._s(cx + r * 0.36), self._s(cy + r * 0.68))
        self._draw.polygon([top, left, bot], fill=(255, 255, 255), outline=sc, width=max(1, self._s(1.4)))
        self._draw.polygon([top, right, bot], fill=sc, outline=sc)
        self.draw_text((cx, cy - r - 6), "N", font_size=16, bold=True, anchor="bottom_center")

    # ------------------------------------------------------------------
    # 几何包围盒越界与压字碰撞自检器 + 纯净 PNG 导出
    # ------------------------------------------------------------------

    def validate_geometry(self) -> dict[str, Any]:
        """
        检测画布上所有已注册文字包围盒是否存在：
        1. 越出安全边界 `[safe_margin, safe_margin, width - safe_margin, height - safe_margin]`；
        2. 任意两个文字框发生面积重叠（重叠面积占较小文字框面积 > 10%）。
        """
        violations: list[str] = []
        m = self.safe_margin

        for item in self._text_boxes:
            x0, y0, x1, y1 = item["box"]
            lbl = item["label"]
            if x0 < m or y0 < m or x1 > self.width - m or y1 > self.height - m:
                violations.append(
                    f"[越出画布边界] 标签 '{lbl}' 包围盒 [{x0}, {y0}, {x1}, {y1}] 超出安全视口 "
                    f"[{m}, {m}, {self.width - m}, {self.height - m}]，请向内收拢坐标或增大画布宽高"
                )

        n = len(self._text_boxes)
        for i in range(n):
            ax0, ay0, ax1, ay1 = self._text_boxes[i]["box"]
            a_area = max(1.0, (ax1 - ax0) * (ay1 - ay0))
            for j in range(i + 1, n):
                bx0, by0, bx1, by1 = self._text_boxes[j]["box"]
                ix0, iy0 = max(ax0, bx0), max(ay0, by0)
                ix1, iy1 = min(ax1, bx1), min(ay1, by1)
                if ix1 > ix0 and iy1 > iy0:
                    inter_area = (ix1 - ix0) * (iy1 - iy0)
                    b_area = max(1.0, (bx1 - bx0) * (by1 - by0))
                    if inter_area / min(a_area, b_area) > 0.10:
                        dy_needed = round(max(ay1 - by0, by1 - ay0) + 10)
                        violations.append(
                            f"[文字重叠压字] 标签 '{self._text_boxes[i]['label']}' [{ax0},{ay0},{ax1},{ay1}] 与 "
                            f"'{self._text_boxes[j]['label']}' [{bx0},{by0},{bx1},{by1}] 发生重叠！"
                            f"请将其中一个标签或引出线的 Y 坐标错开至少 {dy_needed}px"
                        )

        return {
            "passed": len(violations) == 0,
            "text_count": n,
            "violation_count": len(violations),
            "violations": violations,
        }

    def save(self, out_path: str | Path, strict: bool = True) -> dict[str, Any]:
        """
        执行几何碰撞自检（`strict=True` 时发现压字或越界立即报错拒绝落盘），
        通过后下采样至目标分辨率并以无元数据纯净格式保存 PNG（暗标模式下二次确保 100% R=G=B）。
        """
        check = self.validate_geometry()
        if strict and not check["passed"]:
            raise GeometryLayoutCollisionError(
                "工程图几何排版自检未通过，检测到以下越界或压字冲突，请根据坐标提示修正脚本参数后重绘：\n- "
                + "\n- ".join(check["violations"])
            )

        target = Path(out_path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        final_img = (
            self._img.resize((self.width, self.height), Image.Resampling.LANCZOS)
            if self.ss > 1
            else self._img.copy()
        )
        if self.blind_mode:
            gray = final_img.convert("L")
            final_img = Image.merge("RGB", (gray, gray, gray))

        final_img.info.clear()
        final_img.save(str(target), format="PNG", pnginfo=PngImagePlugin.PngInfo())
        return {
            "output": str(target),
            "width": self.width,
            "height": self.height,
            "blind_mode": self.blind_mode,
            "geometry_check": check,
        }
