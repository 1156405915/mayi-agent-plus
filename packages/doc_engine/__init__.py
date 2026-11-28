"""纯确定性本地文档标准化解析、原生 Word 编译、青天类人评审门禁与六维防雷同查重引擎。"""

from .parser import ingest_files, parse_single_file
from .blueprint_reader import cross_verify_blueprint_against_boq, inspect_blueprint_page
from .vector_canvas import GeometryLayoutCollisionError, VectorCanvas
from .docx_builder import DEFAULT_STYLE_PRESET, compile_markdown_to_docx, sanitize_docx_metadata
from .docx_auditor import audit_docx_file, audit_markdown_drafts
from .qingtian_auditor import (
    certify_qingtian_quality,
    compute_drafts_sha256,
    compute_release_bundle_sha256,
    parse_inspector_scorecard,
    run_qingtian_radar,
    verify_qingtian_release_gate,
)
from .similarity_radar import (
    archive_project_to_vault,
    compute_image_dhash_64,
    extract_project_identity,
    import_historical_bids_to_vault,
    resolve_bid_vault_dir,
    run_similarity_radar,
)

__all__ = [
    "DEFAULT_STYLE_PRESET",
    "GeometryLayoutCollisionError",
    "VectorCanvas",
    "archive_project_to_vault",
    "audit_docx_file",
    "audit_markdown_drafts",
    "certify_qingtian_quality",
    "compile_markdown_to_docx",
    "compute_drafts_sha256",
    "compute_release_bundle_sha256",
    "compute_image_dhash_64",
    "cross_verify_blueprint_against_boq",
    "extract_project_identity",
    "import_historical_bids_to_vault",
    "ingest_files",
    "inspect_blueprint_page",
    "parse_inspector_scorecard",
    "parse_single_file",
    "resolve_bid_vault_dir",
    "run_qingtian_radar",
    "run_similarity_radar",
    "sanitize_docx_metadata",
    "verify_qingtian_release_gate",
]
