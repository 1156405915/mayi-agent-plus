"""M10 画图端纯本地精准矢量制图双轨制测试：覆盖 `labor_curve` 劳动力包络图、`VectorCanvas` 定制工程断面、暗标物理色彩锁与几何碰撞自检。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from packages.doc_engine.vector_canvas import GeometryLayoutCollisionError, VectorCanvas
from runtime.skill_loader import SkillRegistry
from runtime.tools_exec import PythonExecTool


class DualTrackVectorGraphicsTests(unittest.TestCase):
    """验证轨道一 `labor_curve`、轨道二 `VectorCanvas` 几何自检器与 `domain-checklists.md` 自动挂载。"""

    def test_labor_curve_rendering_k_factor_and_blind_monochrome_lock(self) -> None:
        """测试 render_charts.py 生成多工种堆叠劳动力包络图、自动核算均衡系数 K 且暗标模式 100% 纯黑白无彩点。"""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            exec_tool = PythonExecTool(PROJECT_ROOT, ws, ws, PROJECT_ROOT / "skills")
            skill = SkillRegistry(PROJECT_ROOT / "skills").load_skill_detail("document-authoring")
            self.assertIn("domain-checklists.md", skill["references"])

            spec = {
                "charts": [
                    {
                        "type": "labor_curve",
                        "output": "assets/labor_color.png",
                        "title": "施工期各阶段劳动力动态投入柱状与峰值包络图",
                        "periods": [
                            {"label": "准备导改\n(D1-D20)", "trades": {"道路工": 12, "管道工": 10, "机械及电工": 8}},
                            {"label": "排水攻坚\n(D21-D95)", "trades": {"道路工": 20, "管道工": 36, "机械及电工": 14}},
                            {"label": "水稳沥青\n(D96-D190)", "trades": {"道路工": 48, "管道工": 12, "机械及电工": 20}},
                            {"label": "交安收尾\n(D191-D240)", "trades": {"道路工": 16, "管道工": 6, "机械及电工": 8}},
                        ],
                    },
                    {
                        "type": "labor_curve",
                        "output": "assets/labor_blind.png",
                        "monochrome": True,
                        "title": "★ 劳动力动态投入曲线图",
                        "periods": [
                            {"label": "阶段一", "trades": {"木工": 20, "钢筋工": 25, "混凝土工": 15}},
                            {"label": "阶段二", "trades": {"木工": 35, "钢筋工": 40, "混凝土工": 25}},
                        ],
                    },
                ]
            }
            res = exec_tool.run_python(
                script_path=skill["scripts"]["render_charts.py"],
                args=["--spec-json", json.dumps(spec, ensure_ascii=False)],
            )
            self.assertEqual(res["status"], "succeeded", res["stderr"])
            payload = json.loads(res["stdout"])
            c0 = payload["charts"][0]
            self.assertEqual(c0["peak_labor"], 80)
            self.assertEqual(c0["average_labor"], 52.5)
            self.assertAlmostEqual(c0["balance_coefficient_k"], round(80 / 52.5, 2))

            # 验证暗标版 labor_curve 无任何元数据且像素 100% 满足 R == G == B
            with Image.open(ws / "assets" / "labor_blind.png") as im:
                self.assertEqual(im.info, {})
                px_iter = im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata()
                self.assertTrue(all(r == g == b for r, g, b in px_iter))

    def test_vector_canvas_custom_section_blind_override_and_geometry_collision_guard(self) -> None:
        """测试 VectorCanvas 绘制沟槽支护+管道+多层路面定制断面图，拦截压字与越界，并物理锁死暗标纯黑白。"""
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)

            # 1. 构造故意压字重叠与越出右边界的错误坐标，必须触发 GeometryLayoutCollisionError！
            bad_cv = VectorCanvas(width=900, height=600, blind_mode=False)
            bad_cv.draw_text((450, 200), "4cm 细粒式改性沥青上面层 AC-13C", font_size=22, anchor="center")
            bad_cv.draw_text((455, 208), "8cm 粗粒式沥青下面层 AC-25C", font_size=22, anchor="center")
            bad_cv.draw_text((840, 320), "这段文字明显越出了画布右侧安全边界", font_size=20, anchor="top_left")

            with self.assertRaises(GeometryLayoutCollisionError) as ctx:
                bad_cv.save(out_dir / "should_fail.png", strict=True)
            err_msg = str(ctx.exception)
            self.assertIn("文字重叠压字", err_msg)
            self.assertIn("越出画布边界", err_msg)
            self.assertFalse((out_dir / "should_fail.png").exists())

            # 2. 按合理工程坐标绘制带拉森钢板桩、圆管包角、多层路面剖面、尺寸线与指北针的定制工程图（开启 blind_mode=True，故意传入彩色测试物理锁）
            cv = VectorCanvas(width=1700, height=960, blind_mode=True)
            cv.draw_title("图 3-2 ★ 雨水沟槽拉森钢板桩支护与多层路面衔接断面示意图")
            cv.draw_north_arrow((1610, 75), radius=24)

            # 绘制路面与沟槽剖面层（故意传鲜艳红/蓝/黄颜色，验证 blind_mode 自动净化为纯黑白+纹样）
            cv.draw_hatch_rect((280, 170, 1120, 225), pattern="asphalt", fill="#FF0000", outline="#2563EB", label="4cm AC-13C + 8cm AC-25C 沥青面层")
            cv.draw_hatch_rect((250, 225, 1150, 345), pattern="gravel", fill="#FEF08A", label="36cm 4.5%水泥稳定碎石基层")
            cv.draw_hatch_rect((250, 345, 420, 760), pattern="steel", fill="#93C5FD", label="IV型拉森钢板桩 L=9m")
            cv.draw_hatch_rect((980, 345, 1150, 760), pattern="steel", fill="#93C5FD", label="IV型拉森钢板桩 L=9m")
            cv.draw_hatch_rect((420, 690, 980, 770), pattern="sand", fill="#FDE68A", label="20cm 中粗砂垫层")
            cv.draw_pipe_section((700, 560), outer_radius=88, wall_thickness=10, bedding_width=240, bedding_height=42, label="DN800 II级砼管")

            cv.draw_dim_line((420, 380), (980, 380), "沟槽净宽 B = 2.40m", offset=-26)
            cv.draw_leader_callout((1120, 195), (1270, 175), "SBS改性沥青粘层油 0.4L/m²", shelf_len=240, color="#DC2626")
            cv.draw_callout_box((1220, 460, 1630, 610), "危大管控要点：沟槽挖深3.4m，钢围檩+φ219钢管内支撑随挖随撑，坡顶位移≤20mm", fill="#EFF6FF")

            saved = cv.save(out_dir / "trench_section_blind.png", strict=True)
            self.assertTrue(saved["geometry_check"]["passed"])

            with Image.open(out_dir / "trench_section_blind.png") as out_im:
                self.assertEqual(out_im.size, (1700, 960))
                px_iter = out_im.get_flattened_data() if hasattr(out_im, "get_flattened_data") else out_im.getdata()
                self.assertTrue(all(r == g == b for r, g, b in px_iter))


if __name__ == "__main__":
    unittest.main()
