"""Windows 智能应用控制（Smart App Control / WDAC）兼容性守护模块。

背景：
在启用了 Windows 11 智能应用控制（`VerifiedAndReputableDesktop` 策略）的机器上，
由开发态 Electron 派生的子进程加载刚发布、尚未积累足够微软云端信誉签名的可选 Cython `.pyd` 扩展
（如 SQLAlchemy 2.1 的 `sqlalchemy/sql/_util_cy.cp312-win_amd64.pyd`）时，系统会抛出：
`ImportError: DLL load failed while importing _util_cy: 应用程序控制策略已阻止此文件。`

由于此类库在同一目录下均内置了 100% 等价的纯 Python 同名 `.py` 实现（如 `_util_cy.py`），
本模块挂载轻量级 `ExtensionFileLoader` 回退钩子：当 `.pyd` 动态库因策略拦截加载失败且同目录存在同名 `.py` 源码时，
自动无缝降级至 `SourceFileLoader` 加载纯 Python 模块，彻底根除无签名可选扩展导致的进程崩溃。
"""
from __future__ import annotations

import importlib.machinery
import os
import sys
from pathlib import Path

_HOOK_INSTALLED = False


def install_pure_python_pyd_fallback() -> None:
    """为包含同名 `.py` 纯 Python 兜底实现的可选 `.pyd` 扩展挂载透明降级加载钩子。"""
    global _HOOK_INSTALLED
    if _HOOK_INSTALLED:
        return
    _HOOK_INSTALLED = True

    os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT_RUNTIME", "1")

    ext_loader_cls = importlib.machinery.ExtensionFileLoader
    orig_create_module = ext_loader_cls.create_module
    orig_exec_module = ext_loader_cls.exec_module

    def _safe_create_module(self, spec):
        try:
            return orig_create_module(self, spec)
        except ImportError:
            short_name = self.name.rsplit(".", 1)[-1]
            py_candidate = Path(self.path).parent / f"{short_name}.py"
            if not py_candidate.is_file():
                raise
            py_loader = importlib.machinery.SourceFileLoader(self.name, str(py_candidate))
            self._mayi_py_fallback_loader = py_loader
            if spec is not None:
                spec.origin = str(py_candidate)
                spec.cached = None
            return None

    def _safe_exec_module(self, module):
        fb_loader = getattr(self, "_mayi_py_fallback_loader", None)
        if fb_loader is not None:
            module.__file__ = fb_loader.path
            return fb_loader.exec_module(module)
        return orig_exec_module(self, module)

    ext_loader_cls.create_module = _safe_create_module  # type: ignore[method-assign]
    ext_loader_cls.exec_module = _safe_exec_module  # type: ignore[method-assign]


def ensure_utf8_stdio() -> None:
    """在导入任何第三方库前强制将标准流重配置为 UTF-8，杜绝 Windows GBK 报错乱码。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
