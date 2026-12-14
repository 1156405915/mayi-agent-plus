"""M14 回归测试：验证三项中危架构缺陷修复（并发文件锁与防雷同库分片无损归档、SQLite FTS5 零漏检全文检索、历史大入参与旧思考链瘦身）。"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agentscope.memory import InMemoryMemory
from agentscope.message import Msg

from packages.doc_engine.file_concurrency import patch_parsed_markdown_pages
from packages.doc_engine.similarity_radar import load_bid_vault
from runtime.session_state import SessionStateManager, compact_memory_if_needed
from runtime.tools_fs import WorkspaceFS


class MediumArchitecturalDefectsTests(unittest.TestCase):
    """覆盖 #4 并发竞态丢数据、#5 检索截断漏检、#6 记忆隐性膨胀三项修复的确定性验收测试。"""

    def test_concurrent_full_md_page_patching_zero_lost_updates(self) -> None:
        """8 个线程同时并发回写同一份 `full.md` 的不同物理页槽位，所有页面更新均须 100% 保留零覆盖丢失。"""
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "full.md"
            initial_pages = [
                "<!-- source: 市政道路施工图集.pdf | hash: deadbeef -->",
                "# 源文档：市政道路施工图集.pdf",
                *(f"<!-- page: {p} -->\n[待识扫描页 P{p}]" for p in range(1, 11)),
            ]
            md_path.write_text("\n\n".join(initial_pages), encoding="utf-8")

            def _worker(page_no: int) -> bool:
                time.sleep(0.01 * (page_no % 3))
                block = f"<!-- page: {page_no} -->\n> [并发精读完成：第 {page_no} 页]\n结构层参数_P{page_no}_验证通过"
                return patch_parsed_markdown_pages(md_path, {page_no: block})

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(_worker, range(1, 9)))

            self.assertTrue(all(results))
            final_md = md_path.read_text(encoding="utf-8")
            for p in range(1, 9):
                self.assertIn(f"结构层参数_P{p}_验证通过", final_md, f"第 {p} 页并发回写内容发生 Lost Update 丢失！")
            for p in (9, 10):
                self.assertIn(f"[待识扫描页 P{p}]", final_md)

    def test_concurrent_cross_process_bid_vault_archiving_preserves_all_projects(self) -> None:
        """4 个独立 Python 子进程同时向同一 `bid-vault` 归档不同项目标书，分片与 index.json 均不得丢失任何项目。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault_dir = root / "shared-bid-vault"

            procs: list[subprocess.Popen[str]] = []
            for idx in range(4):
                ws = root / f"ws_{idx}"
                (ws / "drafts").mkdir(parents=True)
                (ws / "00-facts.md").write_text(
                    f"# 事实基线\n- 项目名称：合肥高新区测试道路工程_{idx}标段\n- 项目编号：HF-2026-00{idx}\n",
                    encoding="utf-8",
                )
                (ws / "drafts" / "01-overview.md").write_text(
                    f"# 第1章 工程概况\n本标段为合肥高新区测试道路工程_{idx}标段，全长 {1200 + idx * 150}m，采用沥青混凝土路面与雨水箱涵结构。",
                    encoding="utf-8",
                )
                inline = (
                    "import sys; from pathlib import Path; "
                    f"sys.path.insert(0, {str(PROJECT_ROOT)!r}); "
                    "from packages.doc_engine.similarity_radar import archive_project_to_vault; "
                    f"ws = Path({str(ws)!r}); "
                    f"archive_project_to_vault([ws / 'drafts/01-overview.md'], workspace_dir=ws, title='项目{idx}', vault_dir=Path({str(vault_dir)!r}))"
                )
                procs.append(
                    subprocess.Popen(
                        [sys.executable, "-c", inline],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                )

            for p in procs:
                _out, err = p.communicate(timeout=30)
                self.assertEqual(p.returncode, 0, f"并发归档子进程失败: {err}")

            shards = list((vault_dir / "projects").glob("*.json"))
            self.assertEqual(len(shards), 4, "应生成 4 个互不冲突的独立项目分片文件")

            loaded = load_bid_vault(vault_dir)
            self.assertEqual(len(loaded["projects"]), 4, "跨进程并发归档后 load_bid_vault 应完整包含全部 4 个项目")

            idx_json = json.loads((vault_dir / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(len(idx_json["projects"]), 4, "汇总 index.json 也应在排他锁保护下完整保留 4 个项目")

    def test_fts5_search_eliminates_rear_file_truncation_and_syncs_incremental_edits(self) -> None:
        """
        复现前排海量高频词文件（350 条命中）+ 后排补遗文件（稀缺关键条款）场景：
        1. 验证 SQLite FTS5 + BM25/IDF 将后排多词精准命中排在首位，彻底根除旧版全局 200 条提前 break 漏检；
        2. 验证单词泛搜时的跨文档边际递减均衡能力，后排文档不会被前排刷屏淹没；
        3. 验证 `patch_parsed_markdown_pages` 更新 `full.md` 后 FTS5 自动增量同步生效，同时兼容正则检索。
        """
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            noisy_dir = ws / ".workspace" / "parsed" / "01_huge_boq_aaaa"
            rear_dir = ws / ".workspace" / "parsed" / "99_tender_addendum_zzzz"
            noisy_dir.mkdir(parents=True)
            rear_dir.mkdir(parents=True)

            # 前排文件故意塞入 350 行“混凝土”泛词，旧版在扫完此文件前 200 行后就会耗尽全局配额导致后排文件漏检
            noisy_lines = [
                "<!-- source: 01-工程量清单.xlsx | hash: 1111 -->",
                "# 源文档：01-工程量清单.xlsx",
                "<!-- page: 1 -->",
                *(f"| 序号 {i} | C30普通混凝土垫层常规子目 | m3 | 120 |" for i in range(1, 351)),
            ]
            (noisy_dir / "full.md").write_text("\n".join(noisy_lines), encoding="utf-8")

            rear_lines = [
                "<!-- source: 99-答疑补遗文件.pdf | hash: 9999 -->",
                "# 源文档：99-答疑补遗文件.pdf",
                "<!-- page: 1 -->",
                *(f"补遗常规说明第 {i} 条：按现行规范执行。" for i in range(1, 35)),
                "<!-- page: 2 -->",
                "第35条关键变更：箱涵主体采用抗渗混凝土，抗渗等级P8，逾期违约金调整为每日万分之五。",
            ]
            rear_md = rear_dir / "full.md"
            rear_md.write_text("\n".join(rear_lines), encoding="utf-8")

            fs = WorkspaceFS(ws, ws)

            # 1. 多关键词检索：后排补遗文件的第 2 页必须排在第 1 位！
            res_multi = fs.search_text("混凝土 抗渗等级P8 违约金", scope="parsed", max_hits=15)
            self.assertEqual(res_multi["engine"], "fts5_bm25")
            self.assertTrue((ws / ".workspace" / "parsed" / ".fts5_index.sqlite").is_file())
            self.assertGreater(res_multi["hit_count"], 0)
            top_hit = res_multi["hits"][0]
            self.assertIn("99_tender_addendum_zzzz/full.md", top_hit["file"])
            self.assertEqual(top_hit["origin_source"], "99-答疑补遗文件.pdf")
            self.assertEqual(top_hit["page"], 2)
            self.assertEqual(top_hit["matched_terms"], 3)

            # 2. 单一高频泛词“混凝土”检索（max_hits=10）：依靠同文档边际递减，后排补遗文件也必须出现在前 10 条结果中！
            res_broad = fs.search_text("混凝土", scope="parsed", max_hits=10)
            hit_files = {h["file"] for h in res_broad["hits"]}
            self.assertEqual(len(hit_files), 2, f"跨文档多样性均衡失效，实际命中文件集: {hit_files}")

            # 3. 模拟 OCR / VLM 原地更新 full.md 页槽后，立即增量同步 FTS5 索引可搜到新词，且支持复杂正则
            time.sleep(0.02)
            patch_parsed_markdown_pages(
                rear_md,
                {1: "<!-- page: 1 -->\n> [VLM 精读页：第 1 页]\n工作井采用拉森IV型钢板桩支护，桩号 K1+380。"},
            )
            res_inc = fs.search_text("拉森IV型钢板桩", scope="parsed", max_hits=5)
            self.assertEqual(res_inc["hit_count"], 1)
            self.assertEqual(res_inc["hits"][0]["page"], 1)

            res_regex = fs.search_text(r"K\d+\+\d{3}", scope="parsed", max_hits=5)
            self.assertEqual(res_regex["engine"], "fts5_regex_scan")
            self.assertEqual(res_regex["hit_count"], 1)
            self.assertIn("K1+380", res_regex["hits"][0]["snippet"])

    def test_memory_compaction_folds_large_tool_use_inputs_and_prunes_completed_turn_thinking(self) -> None:
        """
        验证上下文瘦身与检查点保存：
        1. 自动剥离已完成旧用户回合的 `thinking` 块，同时 100% 保留当前进行中回合的 `thinking` 块；
        2. 同时折叠旧轮次超大 `tool_use.input`（保留 `path` 等元数据键与合法 JSON 结构）和已常驻挂载的 `load_skill_detail` 重复回执。
        """
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)

            async def _run() -> None:
                mem = InMemoryMemory()
                # 第一回合（历史已完成用户回合）：带 5,000 字旧思考链 + 8,000 字 write_workspace_file 大入参 + 已挂载技能回执
                await mem.add(Msg("user", "开始编写第1章", "user"))
                await mem.add(
                    Msg(
                        "assistant",
                        [
                            {"type": "thinking", "thinking": "旧回合思考链_" + ("思" * 5000)},
                            {
                                "type": "tool_use",
                                "id": "call_skill_1",
                                "name": "load_skill_detail",
                                "input": {"skill_id": "document-authoring"},
                            },
                        ],
                        "assistant",
                    )
                )
                await mem.add(
                    Msg(
                        "system",
                        [
                            {
                                "type": "tool_result",
                                "id": "call_skill_1",
                                "name": "load_skill_detail",
                                "output": [
                                    {
                                        "type": "text",
                                        "text": json.dumps(
                                            {"skill_id": "document-authoring", "instructions": "规程正文_" + ("规" * 4000)},
                                            ensure_ascii=False,
                                        ),
                                    }
                                ],
                            }
                        ],
                        "system",
                    )
                )
                await mem.add(
                    Msg(
                        "assistant",
                        [
                            {"type": "thinking", "thinking": "旧写稿思考_" + ("想" * 3000)},
                            {
                                "type": "tool_use",
                                "id": "call_write_1",
                                "name": "write_workspace_file",
                                "input": {"path": "drafts/01-overview.md", "content": "# 第1章\n" + ("正" * 8000)},
                            },
                        ],
                        "assistant",
                    )
                )
                await mem.add(
                    Msg(
                        "system",
                        [
                            {
                                "type": "tool_result",
                                "id": "call_write_1",
                                "name": "write_workspace_file",
                                "output": [{"type": "text", "text": '{"status": "written"}'}],
                            }
                        ],
                        "system",
                    )
                )
                await mem.add(Msg("assistant", "第1章已落盘。", "assistant"))

                # 第二回合（当前活跃用户回合）：其 thinking 块绝不能被误删！
                await mem.add(Msg("user", "继续严审全稿", "user"))
                await mem.add(
                    Msg(
                        "assistant",
                        [
                            {"type": "thinking", "thinking": "当前活跃回合的关键推理链必须完整保留"},
                            {"type": "tool_use", "id": "call_cur_1", "name": "read_lines", "input": {"path": "drafts/01-overview.md"}},
                        ],
                        "assistant",
                    )
                )
                await mem.add(
                    Msg(
                        "system",
                        [
                            {
                                "type": "tool_result",
                                "id": "call_cur_1",
                                "name": "read_lines",
                                "output": [{"type": "text", "text": "预览内容"}],
                            }
                        ],
                        "system",
                    )
                )

                compacted = await compact_memory_if_needed(
                    mem,
                    trigger_chars=6000,
                    keep_recent_messages=3,
                    mounted_skills={"document-authoring"},
                )
                self.assertTrue(compacted)

                msgs = await mem.get_memory()
                # 1. 第一回合的两处历史 thinking 块均已被干净剥离
                for old_m in msgs[:6]:
                    self.assertEqual(len(old_m.get_content_blocks("thinking")), 0)

                # 2. 当前活跃回合（第二回合）的 thinking 块 100% 完好无损
                cur_thinking = msgs[7].get_content_blocks("thinking")
                self.assertEqual(len(cur_thinking), 1)
                self.assertEqual(cur_thinking[0]["thinking"], "当前活跃回合的关键推理链必须完整保留")

                # 3. 旧轮次 write_workspace_file 的 8,000 字大入参已被折叠，但 path 键和 tool_use ID 原样保留
                write_block = msgs[3].get_content_blocks("tool_use")[0]
                self.assertEqual(write_block["id"], "call_write_1")
                self.assertEqual(write_block["input"]["path"], "drafts/01-overview.md")
                self.assertIn("大参数已折叠", write_block["input"]["content"])
                self.assertLess(len(write_block["input"]["content"]), 300)

                # 4. 已常驻挂载于 System Prompt 的旧 load_skill_detail 重复回执已被折叠
                skill_res_txt = json.dumps(msgs[2].content, ensure_ascii=False)
                self.assertIn("已常驻挂载于当前 System Prompt", skill_res_txt)
                self.assertLess(len(skill_res_txt), 900)

                # 5. 所有 tool_use 与 tool_result ID 配对严格一致，且保存的 checkpoint.json 不含旧 thinking
                use_ids = {b["id"] for m in msgs for b in m.get_content_blocks("tool_use")}
                res_ids = {b["id"] for m in msgs for b in m.get_content_blocks("tool_result")}
                self.assertEqual(use_ids, res_ids)

                state_mgr = SessionStateManager(ws)
                state_mgr.save(str(ws), mem, ["document-authoring"], [])
                raw_ckpt = (ws / ".workspace" / ".state" / "checkpoint.json").read_text(encoding="utf-8")
                self.assertNotIn("旧回合思考链_", raw_ckpt)
                self.assertIn("当前活跃回合的关键推理链必须完整保留", raw_ckpt)

            asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
