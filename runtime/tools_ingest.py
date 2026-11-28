"""原子工具组 2（批量文档离线标准化）：支持大规模多层级工程资料库无截断批量解析、建档与实时进度推送。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from packages.doc_engine.blueprint_reader import inspect_blueprint_page
from packages.doc_engine.parser import ingest_files, is_ignored_temp_file, ocr_pdf_page_range
from runtime.tools_fs import IGNORED_DIRS

MAX_INGEST_BATCH_FILES = 400


class DocumentIngestTool:
    """封装生产级离线文档解析引擎，自动发现深层子目录文档并向工作台实时推送解析进度。"""

    def __init__(
        self,
        workspace_dir: Path,
        source_dir: Path,
        on_workspace_changed: Callable[[str], None] | None = None,
        on_progress_event: Callable[[str], None] | None = None,
        vision_config: dict[str, Any] | None = None,
    ):
        self.workspace_dir = workspace_dir.resolve()
        self.source_dir = source_dir.resolve()
        self.on_workspace_changed = on_workspace_changed
        self.on_progress_event = on_progress_event
        self.vision_config = dict(vision_config or {})

    def ingest_documents(
        self,
        paths: list[str] | None = None,
        enable_ocr: bool = True,
    ) -> dict[str, Any]:
        """
        将源目录中的办公文档（PDF/DOCX/DOC/XLSX/XLS/XML/HFZF/18ZHZB/CSV/TXT）批量离线标准化至 `.workspace/parsed/`，
        同时对 `.dwg` 等二进制图纸登记建档，并生成总索引表 `.workspace/parsed/INDEX.md`。
        省略 `paths` 时自动递归扫描整个 `source_dir`（最多 400 个文件，自动过滤 `~$` 锁文件）。
        """
        candidates: list[Path] = []
        if paths:
            for raw in paths:
                cand = Path(raw.strip())
                resolved = cand.resolve() if cand.is_absolute() else (self.source_dir / cand).resolve()
                if not (resolved.is_relative_to(self.source_dir) or resolved.is_relative_to(self.workspace_dir)):
                    raise PermissionError(f"禁止解析未授权目录外的文件: {raw}")
                if resolved.is_file():
                    if not is_ignored_temp_file(resolved):
                        candidates.append(resolved)
                elif resolved.is_dir():
                    for root_s, dirs, files in os.walk(resolved):
                        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".workspace")]
                        for fn in sorted(files):
                            fp = Path(root_s) / fn
                            if not is_ignored_temp_file(fp):
                                candidates.append(fp)
        else:
            for root_s, dirs, files in os.walk(self.source_dir):
                dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".workspace")]
                for fn in sorted(files):
                    fp = Path(root_s) / fn
                    if not is_ignored_temp_file(fp):
                        candidates.append(fp)
                        if len(candidates) >= MAX_INGEST_BATCH_FILES:
                            break
                if len(candidates) >= MAX_INGEST_BATCH_FILES:
                    break

        if not candidates:
            return {
                "status": "empty",
                "message": "源目录下未发现任何有效资料文件。",
            }

        def _report_progress(done: int, total: int, rel_path: str, _status: str) -> None:
            if self.on_progress_event and (done == 1 or done == total or done % 5 == 0):
                self.on_progress_event(f"正在离线标准化资料 ({done}/{total})：{rel_path}")

        summary = ingest_files(
            file_paths=candidates[:MAX_INGEST_BATCH_FILES],
            workspace_dir=self.workspace_dir,
            source_base=self.source_dir,
            enable_ocr=enable_ocr,
            on_progress=_report_progress,
        )
        if self.on_workspace_changed:
            self.on_workspace_changed(".workspace/parsed/INDEX.md")
        return summary

    def ocr_pdf_pages(self, source_path: str, start_page: int, end_page: int) -> dict[str, Any]:
        """
        当超长扫描版 PDF 在首轮标准化中提示仍有按需待识页面（`deferred_ocr_pages`）时，
        按页码区间 `[start_page, end_page]`（单次最多 20 页）补做本地 OCR 并原地更新 `.workspace/parsed/*/full.md`。
        """
        cand = Path(source_path.strip())
        resolved = cand.resolve() if cand.is_absolute() else (self.source_dir / cand).resolve()
        if not (resolved.is_relative_to(self.source_dir) or resolved.is_relative_to(self.workspace_dir)):
            raise PermissionError(f"未授权访问的 PDF 路径: {source_path}")
        if not resolved.is_file() or resolved.suffix.lower() != ".pdf":
            raise ValueError(f"目标文件不存在或不是 PDF: {source_path}")

        res = ocr_pdf_page_range(
            source_file=resolved,
            workspace_dir=self.workspace_dir,
            start_page=start_page,
            end_page=end_page,
            source_base=self.source_dir,
        )
        if self.on_workspace_changed:
            self.on_workspace_changed(res["parsed_markdown"])
        return res

    def _resolve_blueprint_target(self, doc_path: str) -> Path:
        """解析待识读图纸或扫描件路径：支持相对源目录/工作区路径、授权根内绝对路径，或源目录内唯一文件名快捷匹配。"""
        cleaned = doc_path.strip().replace("\\", "/")
        cand = Path(cleaned)
        if cand.is_absolute():
            resolved = cand.resolve()
            if resolved.is_file() and (
                resolved.is_relative_to(self.source_dir) or resolved.is_relative_to(self.workspace_dir)
            ):
                return resolved
            raise PermissionError(f"未授权访问的图纸或扫描件路径: {doc_path}")

        for base in (self.source_dir, self.workspace_dir):
            direct = (base / cleaned).resolve()
            if direct.is_file() and direct.is_relative_to(base):
                return direct

        # 支持仅传文件名（如 "标准横断面图@A3.pdf"）在深层嵌套图纸目录中精准寻址
        target_name = Path(cleaned).name.lower()
        matches: list[Path] = []
        for root_s, dirs, files in os.walk(self.source_dir):
            dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".workspace")]
            for fn in files:
                if fn.lower() == target_name:
                    matches.append((Path(root_s) / fn).resolve())
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            rels = [m.relative_to(self.source_dir).as_posix() for m in matches[:5]]
            raise ValueError(f"存在多个同名图纸 `{doc_path}`，请传入具体相对路径：{rels}")
        raise FileNotFoundError(f"未找到目标图纸或扫描文档: {doc_path}")

    def inspect_blueprint_vlm(
        self,
        doc_path: str,
        page_number: int = 1,
        focus_prompt: str = "",
        crop_region: list[float] | None = None,
        save_asset_as: str | None = None,
    ) -> dict[str, Any]:
        """
        调用多模态视觉大模型（默认 `qwen3-vl-plus`）高倍渲染精读 CAD 施工蓝图（如 `@A3.pdf` 横断面、路面结构、沟槽支护、交口竖向图）或盖红章扫描补疑页：
        - 提取图签、空间结构层厚度与材料配比、引出线尺寸及扫描表格，原地更新 `.workspace/parsed/*/full.md`，并自动与 Excel 清单交叉核验防读数幻觉；
        - 可选传入 `crop_region=[x0, y0, x1, y1]`（0.0~1.0 归一化坐标）局部放大节点大样，或传 `save_asset_as="assets/xxx.png"` 裁剪净化入标（暗标自动转纯黑白灰阶）；
        - 若未填写视觉 API Key 或断网，自动无感回退本地 RapidOCR 离线兜底。
        """
        resolved = self._resolve_blueprint_target(doc_path)
        if self.on_progress_event:
            self.on_progress_event(f"正在高倍精读施工蓝图/扫描页：{resolved.name} (P{page_number})")

        res = inspect_blueprint_page(
            source_file=resolved,
            workspace_dir=self.workspace_dir,
            source_base=self.source_dir,
            page_number=int(page_number),
            focus_prompt=focus_prompt,
            crop_region=crop_region,
            save_asset_as=save_asset_as,
            vision_config=self.vision_config,
        )
        if self.on_workspace_changed:
            if res.get("saved_asset"):
                self.on_workspace_changed(res["saved_asset"]["asset_path"])
            elif res.get("updated_parsed_markdown"):
                self.on_workspace_changed(res["updated_parsed_markdown"])
        return res
