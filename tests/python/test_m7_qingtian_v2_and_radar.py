"""M7 青天大模型 V2（双层 AI 类人评分 + 跨章数理勾稽 + 六维防雷同与冷启动雷达 + 暗标零痕迹取证）全链路单元测试。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from docx import Document
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from packages.doc_engine.docx_auditor import audit_docx_file
from packages.doc_engine.docx_builder import DEFAULT_STYLE_PRESET, compile_markdown_to_docx
from packages.doc_engine.qingtian_auditor import certify_qingtian_quality, run_qingtian_radar
from packages.doc_engine.similarity_radar import (
    archive_project_to_vault,
    compute_image_dhash_64,
    hamming_distance_hex64,
    import_historical_bids_to_vault,
    run_similarity_radar,
)
from runtime.skill_loader import SkillRegistry
from runtime.tools_exec import PythonExecTool


class QingtianV2AndSimilarityRadarTests(unittest.TestCase):
    """全面验证 0 历史标书冷启动防八股、跨项目六维查重、双层评分勾稽与暗标数字取证。"""

    def test_cold_start_zero_vault_catches_boilerplate_typos_and_deprecated_standards(self) -> None:
        """预期无历史标书（空 bid-vault）时：精准拦截公网套话、同错错别字、已废止规范与跨章自抄袭。"""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws_cold"
            empty_vault = Path(tmp) / "empty_vault"
            (ws / "drafts").mkdir(parents=True)
            (ws / "00-facts.md").write_text("# 事实\n- 项目编号：2026BFJGZ90001\n- 总工期：180 日历天\n", encoding="utf-8")

            repeated_clause = "在路基分层填筑碾压施工全过程中由测量工程师使用电子水准仪逐层复测标高并留存影像台账"
            (ws / "drafts" / "01-overview.md").write_text(
                "# 第1章 工程概况与质量体系\n\n## 1.1 编制原则\n\n"
                "本工程施工组织设计严格按照招标文件要求及国家现行施工验收规范进行编制。"
                "建立以项目经理为第一责任人的质量安全管理保证体系确保工程一次验收合格。"
                "实行事前有预防事中有控制事后有总结的全过程闭环动态质量管理机制。"
                "合理安排施工工序科学组织流水作业充分利用工作面确保按期保质完成施工任务。\n\n"
                f"浇筑 C30 混泥土管座，临时用电执行 JGJ 46-2005 标准。{repeated_clause}。\n",
                encoding="utf-8",
            )
            (ws / "drafts" / "02-method.md").write_text(
                "# 第2章 施工方案\n\n## 2.1 路基与工期节点\n\n"
                f"计划节点为 D150—D210（越界），日均外运 3500 m³/d，投入挖机合计产能 2100 m³/d。{repeated_clause}。\n",
                encoding="utf-8",
            )

            radar = run_qingtian_radar(sorted((ws / "drafts").glob("*.md")), workspace_dir=ws, vault_dir=empty_vault)
            self.assertFalse(radar["passed_radar"])
            self.assertTrue(radar["similarity_radar"]["cold_start_mode"])
            msgs = "\n".join(b["message"] for b in radar["blocking_issues"])
            self.assertIn("引用已废止标准", msgs)
            self.assertIn("JGJ 46-2005", msgs)
            self.assertIn("混泥土", msgs)
            self.assertIn("反同质化红线", msgs)
            self.assertIn("跨章工期越界", msgs)
            self.assertIn("产能验算赤字", msgs)

    def test_cross_project_vault_whitelist_ghost_entity_and_skeleton_swap(self) -> None:
        """测试历史库归档、同项目重修豁免、法定标准白名单防误报、跨项目幽灵路名猎杀与换路名套模板拦截。"""
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "shared_vault"

            # 1. 项目 A（延锋地块 2026BFJGZ50374）入库
            ws_a = Path(tmp) / "proj_a"
            (ws_a / "drafts").mkdir(parents=True)
            (ws_a / "00-facts.md").write_text(
                "# 事实基线\n- 项目编号：2026BFJGZ50374\n- 项目名称：延锋地块支路工程\n- 关键位置：云谷路交口、翡翠湖大道\n",
                encoding="utf-8",
            )
            ch_a = ws_a / "drafts" / "01-deploy.md"
            ch_a.write_text(
                "# 第1章 总体施工部署与重难点对策\n\n## 1.1 针对性部署\n\n"
                "延锋地块支路工程在云谷路交口采用半幅封闭导改并设置水马物理隔离护栏保障社会车辆安全顺畅通行。"
                "针对清表土方 58128.47 m³ 集中外运任务，配备 4 台反铲挖掘机与 18 辆全密闭渣土车昼夜错峰联运闭环消纳。"
                "雨水沟槽开挖严格依据《给水排水管道工程施工及验收规范》GB 50268-2008 在槽底预留 20cm 人工清底保护层。\n",
                encoding="utf-8",
            )
            archive_project_to_vault([ch_a], workspace_dir=ws_a, title="延锋地块支路工程", vault_dir=vault)

            # 2. 同一项目 A（相同 project_key）迭代精修必须 100% 豁免，绝不与自身误撞
            same_check = run_similarity_radar([ch_a], workspace_dir=ws_a, vault_dir=vault)
            self.assertTrue(same_check["passed_similarity"])
            self.assertEqual(same_check["vault_compared_projects"], 0)

            # 3. 新项目 B1：合法引用相同国标名称但独立撰写工艺 -> 零误报通过！
            ws_b = Path(tmp) / "proj_b"
            (ws_b / "drafts").mkdir(parents=True)
            (ws_b / "00-facts.md").write_text(
                "# 事实基线\n- 项目编号：2026BFJGZ88888\n- 项目名称：创新大道改造工程\n- 关键位置：望江西路交口\n",
                encoding="utf-8",
            )
            ch_b = ws_b / "drafts" / "01-deploy.md"
            ch_b.write_text(
                "# 第1章 工程概况与施工组织\n\n## 1.1 现场组织方案\n\n"
                "创新大道改造工程全线分南北两个独立流水工区平行推进，望江西路交口利用夜间低峰窗口期实施铣刨加铺。"
                "全线雨水主管网施工遵循《给水排水管道工程施工及验收规范》GB 50268-2008 与《城镇道路工程施工与质量验收规范》CJJ 1-2008，"
                "采用承插式钢筋混凝土管与激光指向仪精准控坡，管基垫层摊铺与闭水试验分段平行流水验收。\n",
                encoding="utf-8",
            )
            clean_b = run_similarity_radar([ch_b], workspace_dir=ws_b, vault_dir=vault)
            self.assertTrue(clean_b["passed_similarity"], clean_b["blocking_issues"])
            self.assertEqual(clean_b["vault_compared_projects"], 1)

            # 4. 新项目 B2：混入 1 处旧项目路名“云谷路交口” -> 立即触发跨项目幽灵实体致命红线！
            ch_b.write_text(ch_b.read_text(encoding="utf-8") + "\n在云谷路交口增设专职交通协管员指挥。\n", encoding="utf-8")
            ghost_b = run_similarity_radar([ch_b], workspace_dir=ws_b, vault_dir=vault)
            self.assertFalse(ghost_b["passed_similarity"])
            self.assertTrue(any("跨项目幽灵残留" in i["message"] and "云谷路交口" in i["message"] for i in ghost_b["blocking_issues"]))

            # 5. 新项目 B3：把项目 A 的路名和工程量全换掉，但照搬整段句式骨架 -> 被去参数骨架+滑窗抓获！
            ch_b.write_text(
                "# 第1章 总体施工部署与重难点对策\n\n## 1.1 针对性部署\n\n"
                "创新大道改造工程在望江西路交口采用半幅封闭导改并设置水马物理隔离护栏保障社会车辆安全顺畅通行。"
                "针对清表土方 31200.50 m³ 集中外运任务，配备 3 台反铲挖掘机与 12 辆全密闭渣土车昼夜错峰联运闭环消纳。"
                "雨水沟槽开挖严格依据《给水排水管道工程施工及验收规范》GB 50268-2008 在槽底预留 15cm 人工清底保护层。\n",
                encoding="utf-8",
            )
            swap_b = run_similarity_radar([ch_b], workspace_dir=ws_b, vault_dir=vault)
            self.assertFalse(swap_b["passed_similarity"])
            self.assertTrue(any("青天查重防雷同红线" in i["message"] for i in swap_b["blocking_issues"]))

            # 6. 验证外部历史 .docx 母本一键批量导入 bid-vault
            imp_dir = Path(tmp) / "legacy_docs"
            imp_dir.mkdir()
            legacy_doc = Document()
            legacy_doc.add_heading("历史老标书母本", level=1)
            legacy_doc.add_paragraph("长江西路快速化改造工程（2025BFJGZ10086）采用拉森钢板桩支护与井点降水结合方案，全线长 1850m。")
            legacy_doc.save(str(imp_dir / "长江西路老标书.docx"))
            imp_res = import_historical_bids_to_vault(imp_dir, vault_dir=vault)
            self.assertEqual(imp_res["imported_count"], 1)

    def test_rubric_ledger_qualitative_review_and_asset_sha256_lock(self) -> None:
        """测试招标原表评分项核销、评定分离 RISKY 阻断、单维75%木桶底线及配图篡改 SHA-256 锁。"""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws_cert"
            (ws / "drafts").mkdir(parents=True)
            (ws / "assets").mkdir(parents=True)
            fig = ws / "assets" / "fig1.png"
            Image.new("RGB", (300, 180), "white").save(fig)

            (ws / "01-requirements.md").write_text(
                "# 招标要求\n- 总工期：200 日历天\n- R-01：总体施工部署（15分）\n- R-02：危大工程方案（15分）\n",
                encoding="utf-8",
            )
            (ws / "00-facts.md").write_text(
                "# 事实\n- 项目编号：2026BFJGZ77777\n- 位置：习友路交口\n- 土方：24000.55 m³\n",
                encoding="utf-8",
            )
            ch1 = ws / "drafts" / "01-main.md"
            ch1.write_text(
                "# 第1章 习友路交口施工部署与危大管控\n\n## 1.1 痛点与产能闭合\n\n"
                "本项目（2026BFJGZ77777）位于习友路交口，计划总工期 200 日历天（D1—D200）。"
                "土方 24000.55 m³ 计划 10d 完成，日均外运 2400 m³/d；投入 3 台挖掘机（单机台班产能 950 m³/d，合计产能 2850 m³/d ≥ 2400 m³/d）。\n\n"
                "![图 1-1 施工现场平面布置图](assets/fig1.png)\n\n"
                "表 1-1 质量与安全强条控制表\n\n"
                "| 项目 | 标准号 | 量化阈值 | 频次 |\n"
                "| --- | --- | --- | --- |\n"
                "| 临时用电 | JGJ/T 46-2024 / GB 55034-2022 | 接地电阻≤4Ω，漏保≤30mA·0.1s | 每日巡检 |\n"
                "| 路床压实 | CJJ 1-2008 / DB34/T 5040 | 压实度≥95%，弯沉≤210(0.01mm) | 每1000m²测3点 |\n"
                "| 危大沟槽 | 住建部令第37号 / GB 50268-2008 | 坡顶位移≤20mm，速率≤2mm/d | 1次/d |\n",
                encoding="utf-8",
            )

            # 1. 若 R-02 得分过低（<75%）或评定分离定性为 RISKY -> 必须拒绝签发！
            (ws / "03-qingtian-review.md").write_text(
                "# 质检报告\n```json\n"
                + json.dumps({
                    "inspector": "hefei-qingtian-v2",
                    "scores": {"completeness": 28, "specificity": 23, "compliance": 19, "feasibility": 14, "normativity": 9},
                    "rubric_items": [
                        {"id": "R-01", "title": "总体部署", "max_score": 15, "awarded_score": 14},
                        {"id": "R-02", "title": "危大方案", "max_score": 15, "awarded_score": 9},
                    ],
                    "qualitative_review": {"strengths": ["算式清晰"], "weaknesses": ["危大深度不足"], "separation_verdict": "RISKY"},
                    "blocking_defects": [],
                }, ensure_ascii=False)
                + "\n```\n",
                encoding="utf-8",
            )
            bad_cert = certify_qingtian_quality(ws, [ch1])
            self.assertFalse(bad_cert["passed"])
            defect_txt = "\n".join(bad_cert["ai_blocking_defects"])
            self.assertIn("R-02", defect_txt)
            self.assertIn("RISKY", defect_txt)

            # 2. 全部达标后签发准入证，但如果偷偷把配图换成红色彩图，暗标编译与 SHA-256 锁必须双重拦截！
            (ws / "03-qingtian-review.md").write_text(
                "# 质检报告\n```json\n"
                + json.dumps({
                    "inspector": "hefei-qingtian-v2",
                    "scores": {"completeness": 28.5, "specificity": 23.5, "compliance": 19.0, "feasibility": 14.0, "normativity": 9.5},
                    "rubric_items": [
                        {"id": "R-01", "title": "总体部署", "max_score": 15, "awarded_score": 14.5},
                        {"id": "R-02", "title": "危大方案", "max_score": 15, "awarded_score": 14.0},
                    ],
                    "qualitative_review": {"strengths": ["产能闭合、强条精准"], "weaknesses": [], "separation_verdict": "RECOMMENDED"},
                    "blocking_defects": [],
                }, ensure_ascii=False)
                + "\n```\n",
                encoding="utf-8",
            )
            ok_cert = certify_qingtian_quality(ws, [ch1], blind_mode=True)
            self.assertTrue(ok_cert["passed"], ok_cert)

            # 签发后篡改配图字节（改成红色彩图），验证 compile_word.py 立即因 bundle_sha256 变化拒编！
            Image.new("RGB", (300, 180), (255, 0, 0)).save(fig)
            exec_tool = PythonExecTool(PROJECT_ROOT, ws, ws, PROJECT_ROOT / "skills")
            scripts = SkillRegistry(PROJECT_ROOT / "skills").load_skill_detail("document-authoring")["scripts"]
            tamper_res = exec_tool.run_python(
                script_path=scripts["compile_word.py"],
                args=["--drafts-dir", "drafts", "--output", "deliverables/out.docx", "--title", "测试", "--blind"],
            )
            self.assertEqual(tamper_res["status"], "failed")
            self.assertIn("SHA-256 摘要不一致", tamper_res["stdout"])

    def test_zero_trace_docx_sanitization_blind_forensics_and_chart_variants(self) -> None:
        """测试 OOXML 零痕迹净化、暗标彩图/特殊符号取证拦截，以及制图引擎三拓扑变体的视觉差异性。"""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws_forensic"
            (ws / "drafts").mkdir(parents=True)
            (ws / "assets").mkdir(parents=True)

            exec_tool = PythonExecTool(PROJECT_ROOT, ws, ws, PROJECT_ROOT / "skills")
            scripts = SkillRegistry(PROJECT_ROOT / "skills").load_skill_detail("document-authoring")["scripts"]

            # 1. 生成同一组织架构图的 variant=0 与 variant=2（暗标模式，故意传入 ★ 符号验证自动剥离）
            for v in (0, 2):
                spec = {
                    "type": "org_tree",
                    "output": f"assets/org_v{v}.png",
                    "title": "★ 项目施工管理组织机构图",
                    "variant": v,
                }
                r = exec_tool.run_python(
                    script_path=scripts["render_charts.py"],
                    args=["--spec-json", json.dumps(spec, ensure_ascii=False), "--blind"],
                )
                self.assertEqual(r["status"], "succeeded", r["stderr"])

            h0 = compute_image_dhash_64(ws / "assets" / "org_v0.png")
            h2 = compute_image_dhash_64(ws / "assets" / "org_v2.png")
            # 不同拓扑变体的视觉感知哈希海明距离必须显著拉开（> 6），避免图表查重撞车
            self.assertGreater(hamming_distance_hex64(h0, h2), 6)

            # 2. 编译纯净暗标文档，核验 core.xml 与 app.xml 完全无 python-docx 或作者痕迹
            md = ws / "drafts" / "01-blind.md"
            md.write_text(
                "# 第1章 施工方案\n\n投标人严格执行规范要求。\n\n![图 1-1 组织机构图](assets/org_v2.png)\n\n"
                "| 工序 | 标准 |\n| --- | --- |\n| 压实 | ≥96% |\n",
                encoding="utf-8",
            )
            clean_docx = ws / "clean_blind.docx"
            compile_markdown_to_docx(
                [md],
                clean_docx,
                title="施工组织设计",
                preset={**DEFAULT_STYLE_PRESET, "monochrome": True, "include_cover": False, "include_toc": False, "table_header_fill": ""},
                workspace_dir=ws,
            )
            audit_ok = audit_docx_file(clean_docx, blind_mode=True)
            self.assertTrue(audit_ok["passed"], audit_ok["issues"])

            with zipfile.ZipFile(clean_docx, "r") as zf:
                app_xml = zf.read("docProps/app.xml").decode("utf-8")
                self.assertNotIn("python-docx", app_xml.lower())

            # 3. 构造违规暗标文档（含彩色图片 + 表格内含 ★ 暗号），验证 audit_docx_file(blind_mode=True) 精准拦截！
            Image.new("RGB", (120, 80), (30, 140, 250)).save(ws / "assets" / "color_bad.png")
            bad_md = ws / "drafts" / "02-bad.md"
            bad_md.write_text(
                "# 第1章 违规暗标\n\n![图 1-1 彩图](assets/color_bad.png)\n\n"
                "| 节点 | 标记 |\n| --- | --- |\n| 验收 | ★重点关注 |\n",
                encoding="utf-8",
            )
            bad_docx = ws / "bad_blind.docx"
            compile_markdown_to_docx(
                [bad_md],
                bad_docx,
                title="施工组织设计",
                preset={**DEFAULT_STYLE_PRESET, "monochrome": True, "include_cover": False, "include_toc": False, "table_header_fill": ""},
                workspace_dir=ws,
            )
            audit_bad = audit_docx_file(bad_docx, blind_mode=True)
            self.assertFalse(audit_bad["passed"])
            joined_issues = "\n".join(audit_bad["issues"])
            self.assertIn("彩色像素", joined_issues)
            self.assertIn("特殊暗号装饰符号", joined_issues)


if __name__ == "__main__":
    unittest.main()
