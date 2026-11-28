"""M9 `qwen3-vl-plus` 施工蓝图精读、内容寻址缓存、清单规格交叉防幻觉校核、暗标大样脱敏裁剪与离线 RapidOCR 兜底测试。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import openpyxl
from PIL import Image, ImageDraw
from pypdf import PdfWriter

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from packages.doc_engine.blueprint_reader import inspect_blueprint_page
from runtime.tools_fs import WorkspaceFS
from runtime.tools_ingest import DocumentIngestTool


class BlueprintVlmReaderTests(unittest.TestCase):
    """验证 `qwen3-vl-plus` 蓝图识读、缓存命中、BOQ 清单交叉核验、暗标大样纯灰阶转换与无 Key 离线降级。"""

    def test_qwen3_vl_plus_cache_full_md_writeback_and_boq_cross_check(self) -> None:
        """测试 A3 蓝图识读后原地更新 full.md、二次调用零成本命中缓存，并精准抓出与 Excel 清单不符的疑似幻觉规格。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "source"
            ws = base / "ws"
            (src / "02-图纸" / "道路工程").mkdir(parents=True)
            ws.mkdir()

            # 1. 创建 A3 横向施工蓝图 PDF
            blueprint_pdf = src / "02-图纸" / "道路工程" / "道路标准横断面图@A3.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=1190, height=842)
            with open(blueprint_pdf, "wb") as f:
                writer.write(f)

            # 2. 创建真实 Excel 工程量清单（含 AC-13C、AC-25C、4.5%水泥稳定碎石、DN800，不含 DN700）
            wb = openpyxl.Workbook()
            sh = wb.active
            sh.title = "道路排水清单"
            sh.append(["项目编码", "项目名称及特征", "单位", "工程量"])
            sh.append(["040203001", "4cm细粒式SBS改性沥青混凝土AC-13C上面层", "m2", 8712.42])
            sh.append(["040203002", "8cm粗粒式沥青混凝土AC-25C下面层", "m2", 8723.31])
            sh.append(["040202001", "36cm厚 4.5%水泥稳定碎石基层", "m2", 9176.40])
            sh.append(["040501001", "II级钢筋混凝土雨水管道 DN800", "m", 620.0])
            wb.save(str(src / "工程量清单.xlsx"))

            ingest = DocumentIngestTool(ws, src, vision_config={"model": "qwen3-vl-plus", "api_key": "sk-mock"})
            ingest.ingest_documents(enable_ocr=False)

            call_counter = 0

            def fake_qwen3_vl(img: Image.Image, prompt: str, cfg: dict) -> str:
                nonlocal call_counter
                call_counter += 1
                self.assertEqual(cfg["model"], "qwen3-vl-plus")
                self.assertGreaterEqual(max(img.size), 2000)
                return (
                    "### 图签信息\n- 图名：道路标准横断面图（路施-02）\n\n"
                    "### 路面与管网构造参数\n"
                    "- 上面层：4cm AC-13C 细粒式改性沥青\n"
                    "- 下面层：8cm AC-25C 粗粒式沥青\n"
                    "- 基层：36cm 4.5%水泥稳定碎石\n"
                    "- 雨水主管：DN800 钢筋混凝土管；疑似误读支管：DN700\n"
                )

            # 首次调用走 VLM 并回写 full.md
            r1 = inspect_blueprint_page(
                source_file=blueprint_pdf,
                workspace_dir=ws,
                source_base=src,
                page_number=1,
                vision_config={"model": "qwen3-vl-plus", "api_key": "sk-mock"},
                vlm_caller=fake_qwen3_vl,
            )
            self.assertEqual(r1["engine_used"], "qwen3-vl-plus")
            self.assertFalse(r1["cache_hit"])
            self.assertEqual(call_counter, 1)

            # 验证清单交叉防幻觉核验：AC-13C / AC-25C / DN800 已获清单印证，而 DN700 触发偏差预警！
            boq = r1["boq_cross_check"]
            self.assertTrue(boq["checked"])
            self.assertIn("AC-13C", boq["confirmed_specs"])
            self.assertIn("DN800", boq["confirmed_specs"])
            self.assertTrue(any("DN700" in w for w in boq["unmatched_warnings"]))

            # 验证二次同参数调用 100% 命中内容寻址缓存，不重复消耗 VLM Token
            r2 = inspect_blueprint_page(
                source_file=blueprint_pdf,
                workspace_dir=ws,
                source_base=src,
                page_number=1,
                vision_config={"model": "qwen3-vl-plus", "api_key": "sk-mock"},
                vlm_caller=fake_qwen3_vl,
            )
            self.assertTrue(r2["cache_hit"])
            self.assertEqual(call_counter, 1)

            # 验证 read_parsed_pages 立即可读到回写后的结构层参数
            fs = WorkspaceFS(ws, src)
            page_view = fs.read_parsed_pages("道路标准横断面图@A3.pdf", 1, 1)
            self.assertIn("路施-02", page_view["content"])
            self.assertIn("4.5%水泥稳定碎石", page_view["content"])

    def test_crop_region_blind_monochrome_asset_and_offline_fallback(self) -> None:
        """测试彩色蓝图局部大样裁剪在暗标工作区自动转纯灰阶无元数据 PNG，且无 Key 时自动降级本地 RapidOCR。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "source"
            ws = base / "ws"
            (src / "nested").mkdir(parents=True)
            ws.mkdir()

            # 声明当前为技术暗标工作区
            (ws / "01-requirements.md").write_text("# 约束\n- 评审形式：技术暗标\n", encoding="utf-8")

            # 创建一张带鲜艳红蓝 CAD 图层线条的模拟蓝图图像
            cad_img = Image.new("RGB", (1000, 800), (255, 255, 255))
            draw = ImageDraw.Draw(cad_img)
            draw.rectangle((250, 200, 750, 600), outline=(255, 0, 0), width=6)
            draw.line((250, 400, 750, 400), fill=(0, 80, 255), width=5)
            cad_file = src / "nested" / "沟槽支护大样图.png"
            cad_img.save(str(cad_file), format="PNG")

            # 未配置视觉 Key，仅传短文件名调用工具 -> 验证自动寻址深层目录、离线降级 RapidOCR、裁剪并转纯黑白资产
            ingest_no_key = DocumentIngestTool(ws, src, vision_config={"model": "qwen3-vl-plus", "api_key": ""})
            res = ingest_no_key.inspect_blueprint_vlm(
                doc_path="沟槽支护大样图.png",
                page_number=1,
                crop_region=[0.2, 0.2, 0.8, 0.8],
                save_asset_as="trench_node",
            )
            self.assertEqual(res["status"], "succeeded")
            self.assertEqual(res["engine_used"], "rapidocr_fallback")
            self.assertIn("未配置多模态视觉模型 API Key", res["fallback_reason"])

            asset_info = res["saved_asset"]
            self.assertEqual(asset_info["asset_path"], "assets/trench_node.png")
            self.assertTrue(asset_info["monochrome_converted"])
            self.assertEqual((asset_info["width"], asset_info["height"]), (600, 480))

            with Image.open(ws / "assets" / "trench_node.png") as saved_im:
                px_iter = saved_im.get_flattened_data() if hasattr(saved_im, "get_flattened_data") else saved_im.getdata()
                self.assertTrue(all(r == g == b for r, g, b in px_iter))


if __name__ == "__main__":
    unittest.main()
