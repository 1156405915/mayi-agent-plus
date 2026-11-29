"""M11 回归测试：验证 Windows 智能应用控制（Smart App Control）拦截无签名 .pyd 时的纯 Python 降级回退能力。"""
from __future__ import annotations

import importlib
import importlib.machinery
import sys
import tempfile
import unittest
from pathlib import Path

from runtime.site_compat import install_pure_python_pyd_fallback


class TestSmartAppControlPydFallback(unittest.TestCase):
    """验证当 `.pyd` 扩展被系统策略拒绝加载且同目录存在同名 `.py` 时，能够无缝降级加载。"""

    def test_blocked_pyd_falls_back_to_sibling_py(self) -> None:
        install_pure_python_pyd_fallback()
        with tempfile.TemporaryDirectory() as tmp:
            pkg_dir = Path(tmp) / "dummy_sac_pkg"
            pkg_dir.mkdir(parents=True, exist_ok=True)
            (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
            # 写入伪造被破坏/策略拦截的同名 .pyd 文件与纯 Python 兜底 .py 文件
            ext_suffix = importlib.machinery.EXTENSION_SUFFIXES[0]
            fake_pyd = pkg_dir / f"_util_cy{ext_suffix}"
            fake_pyd.write_bytes(b"NOT_A_VALID_PE_DLL")
            (pkg_dir / "_util_cy.py").write_text(
                "FALLBACK_ACTIVE = True\ndef compute_magic():\n    return 42\n",
                encoding="utf-8",
            )

            sys.path.insert(0, tmp)
            try:
                mod = importlib.import_module("dummy_sac_pkg._util_cy")
                self.assertTrue(getattr(mod, "FALLBACK_ACTIVE", False))
                self.assertEqual(mod.compute_magic(), 42)
            finally:
                sys.path.remove(tmp)
                sys.modules.pop("dummy_sac_pkg._util_cy", None)
                sys.modules.pop("dummy_sac_pkg", None)

    def test_sqlalchemy_and_runtime_import_cleanly(self) -> None:
        import sqlalchemy
        from sqlalchemy.sql import visitors

        self.assertIsNotNone(sqlalchemy.__version__)
        self.assertTrue(callable(visitors.anon_map))


if __name__ == "__main__":
    unittest.main()
