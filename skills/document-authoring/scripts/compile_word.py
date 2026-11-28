"""标准 Word 编译交付脚本（M6+ 青天深化版）：支持明标/公文/技术暗标无痕净化编译、全要素 SHA-256 门禁锁与终审指纹自动入库。"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from packages.doc_engine.docx_auditor import audit_docx_file
from packages.doc_engine.docx_builder import DEFAULT_STYLE_PRESET, compile_markdown_to_docx
from packages.doc_engine.qingtian_auditor import verify_qingtian_release_gate
from packages.doc_engine.similarity_radar import archive_project_to_vault


def _load_preset(preset_name_or_path: str, workspace_dir: Path | None = None) -> dict:
    """按预设名（hefei_qingtian_bidding / formal_bidding / standard_report / blind_bidding）或自定义 JSON 加载版式。"""
    presets_dir = Path(__file__).resolve().parent.parent / "presets"
    candidates = [presets_dir / f"{preset_name_or_path}.json", Path(preset_name_or_path)]
    if workspace_dir is not None:
        candidates.append((workspace_dir / preset_name_or_path).resolve())
    for cand in candidates:
        if cand.is_file():
            return {**DEFAULT_STYLE_PRESET, **json.loads(cand.read_text(encoding="utf-8"))}
    return dict(DEFAULT_STYLE_PRESET)


def main() -> int:
    """将工作区章节 Markdown 集合编译为无痕原生 .docx，执行成品审计并在达标后自动归档项目查重指纹。"""
    parser = argparse.ArgumentParser(description="Compile Markdown chapters into a styled native Word (.docx)")
    parser.add_argument("--drafts-dir", default="drafts", help="章节 Markdown 所在目录")
    parser.add_argument("--output", default="deliverables/output.docx", help="输出的相对工作区 .docx 路径")
    parser.add_argument("--title", required=True, help="文档主标题")
    parser.add_argument("--subtitle", default="", help="可选文档副标题（暗标模式下自动忽略）")
    parser.add_argument("--preset", default="formal_bidding", help="版式预设：hefei_qingtian_bidding | formal_bidding | standard_report | blind_bidding")
    parser.add_argument("--blind", action="store_true", help="强制切换为 blind_bidding 技术暗标纯黑白无痕合规模式")
    parser.add_argument("--max-pages", type=int, default=None, help="招标规定的页数上限（真实排版测页）")
    parser.add_argument("--no-archive-vault", action="store_true", help="跳过终审达标后的历史标书指纹自动归档")
    args = parser.parse_args()

    workspace_dir = Path(os.environ.get("MAYI_WORKSPACE_DIR") or Path.cwd()).resolve()
    drafts_dir = (workspace_dir / args.drafts_dir).resolve()
    output_docx = (workspace_dir / args.output).resolve()

    if not output_docx.is_relative_to(workspace_dir):
        print(json.dumps({"passed": False, "error": "输出路径必须位于当前工作区内"}, ensure_ascii=False))
        return 1

    if not drafts_dir.is_dir():
        print(json.dumps({"passed": False, "error": f"未找到章节目录: {args.drafts_dir}"}, ensure_ascii=False))
        return 1

    chapters = sorted(p for p in drafts_dir.glob("*.md") if p.is_file())
    if not chapters:
        print(json.dumps({"passed": False, "error": f"`{args.drafts_dir}` 目录下没有任何 .md 章节文件"}, ensure_ascii=False))
        return 1

    preset_name = "blind_bidding" if args.blind else args.preset
    preset = _load_preset(preset_name, workspace_dir=workspace_dir)
    is_blind = bool(args.blind or preset.get("monochrome", False))

    require_qa = bool(
        preset.get("require_qingtian_gate", False)
        or (workspace_dir / ".workspace" / "qingtian_radar.json").is_file()
        or (workspace_dir / "03-qingtian-review.md").is_file()
    )
    qa_gate: dict | None = None
    if require_qa:
        min_score = float(preset.get("qingtian_min_score", 90.0))
        qa_gate = verify_qingtian_release_gate(
            workspace_dir=workspace_dir,
            draft_files=chapters,
            min_score=min_score,
            blind_mode=is_blind,
        )
        if not qa_gate["passed"]:
            print(json.dumps({"passed": False, "qingtian_gate": qa_gate}, ensure_ascii=False, indent=2))
            return 3

    build_info = compile_markdown_to_docx(
        chapter_files=chapters,
        output_docx=output_docx,
        title=args.title,
        subtitle=args.subtitle,
        preset=preset,
        workspace_dir=workspace_dir,
    )
    audit_info = audit_docx_file(output_docx, blind_mode=is_blind, max_pages=args.max_pages)

    vault_info: dict | None = None
    if audit_info["passed"] and require_qa and not args.no_archive_vault:
        vault_info = archive_project_to_vault(
            draft_files=chapters,
            workspace_dir=workspace_dir,
            title=args.title,
        )

    payload = {
        "passed": audit_info["passed"],
        "preset_used": preset.get("name", preset_name),
        "blind_mode": is_blind,
        "deliverable_relative_path": output_docx.relative_to(workspace_dir).as_posix(),
        "build": build_info,
        "audit": audit_info,
        **({"qingtian_gate": qa_gate} if qa_gate is not None else {}),
        **({"vault_archived": vault_info} if vault_info is not None else {}),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if audit_info["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
