"""合肥“青天大模型”技术标质检雷达、历史标书导库与准入证签发 CLI 脚本。

支持三种运行模式：
1. `--mode radar`：对 `drafts/*.md` 执行确定性五维质量雷达 + 跨章数理勾稽 + 六维防雷同查重联合扫描，
   并将结果持久化写入 `.workspace/qingtian_radar.json`（供 `inspector` 子代理自动读取）；
2. `--mode certify`：结合确定性联合雷达与 `03-qingtian-review.md` 中的 AI 类人评标评分卡（含法定评分点核销与评定分离评语），
   检验是否满足“0 硬伤 + 0 查重红线 + 单维≥75% + 综合得分 >= 90 分”，达标后签发全要素 SHA-256 绑定的 `.workspace/qingtian_certificate.json`；
3. `--mode import-vault`：可选将外部目录或文件中的历史 `.docx/.pdf/.md` 标书或通用母本批量导入本地 `bid-vault` 指纹库。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from packages.doc_engine.qingtian_auditor import certify_qingtian_quality, run_qingtian_radar
from packages.doc_engine.similarity_radar import import_historical_bids_to_vault


def main() -> int:
    """解析命令行参数并执行青天联合雷达扫描、准入证终审签发或历史标书导库。"""
    parser = argparse.ArgumentParser(description="Hefei Qingtian LLM Bid-Evaluation QA Radar & Certification Gate")
    parser.add_argument(
        "--mode",
        choices=("radar", "certify", "import-vault"),
        default="radar",
        help="运行模式：radar 预检扫描 | certify 终审签发准入证 | import-vault 导入历史标书指纹",
    )
    parser.add_argument("--drafts-dir", default="drafts", help="相对于工作区的章节草稿目录")
    parser.add_argument("--review-file", default="03-qingtian-review.md", help="inspector 质检子代理输出的评标报告路径")
    parser.add_argument("--min-score", type=float, default=90.0, help="准入最低综合得分门槛（默认 90.0 分）")
    parser.add_argument("--blind", action="store_true", help="启用技术暗标匿名与纯黑白零标记合规红线")
    parser.add_argument("--import-path", default="", help="import-vault 模式下待导入的历史标书文件或目录路径")
    parser.add_argument("--vault-dir", default="", help="可选覆盖自定义 bid-vault 目录路径")
    args = parser.parse_args()

    explicit_vault = Path(args.vault_dir).resolve() if args.vault_dir.strip() else None

    if args.mode == "import-vault":
        if not args.import_path.strip():
            print(json.dumps({"status": "failed", "error": "import-vault 模式必须指定 --import-path"}, ensure_ascii=False))
            return 1
        imp_res = import_historical_bids_to_vault(Path(args.import_path), vault_dir=explicit_vault)
        print(json.dumps(imp_res, ensure_ascii=False, indent=2))
        return 0

    workspace_dir = Path(os.environ.get("MAYI_WORKSPACE_DIR") or Path.cwd()).resolve()
    drafts_dir = (workspace_dir / args.drafts_dir).resolve()
    if not drafts_dir.is_dir():
        print(json.dumps({"passed": False, "error": f"未找到草稿目录: {args.drafts_dir}"}, ensure_ascii=False))
        return 1

    draft_files = sorted(p for p in drafts_dir.glob("*.md") if p.is_file())
    if args.mode == "radar":
        report = run_qingtian_radar(
            draft_files,
            workspace_dir=workspace_dir,
            blind_mode=args.blind,
            vault_dir=explicit_vault,
        )
        meta_dir = workspace_dir / ".workspace"
        meta_dir.mkdir(parents=True, exist_ok=True)
        (meta_dir / "qingtian_radar.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["passed_radar"] else 2

    cert_result = certify_qingtian_quality(
        workspace_dir=workspace_dir,
        draft_files=draft_files,
        review_rel_path=args.review_file,
        min_score=args.min_score,
        blind_mode=args.blind,
        vault_dir=explicit_vault,
    )
    print(json.dumps(cert_result, ensure_ascii=False, indent=2))
    return 0 if cert_result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
