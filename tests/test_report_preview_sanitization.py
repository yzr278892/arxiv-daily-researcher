"""Regression tests for archived HTML report preview sanitization and CSP."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess


REPO_ROOT = Path(__file__).resolve().parents[1]
APP_JS = REPO_ROOT / "src/modern_webui/static/report-preview.js"


def _extract_js_block(source: str, start_marker: str, end_marker: str) -> str:
    start = source.index(start_marker)
    end = source.index(end_marker, start)
    return source[start:end]


def test_report_preview_url_and_style_validators_block_bypass_payloads():
    source = APP_JS.read_text(encoding="utf-8")
    snippet = _extract_js_block(
        source,
        "const REPORT_DANGEROUS_ELEMENTS = [",
        "function sanitizeArchivedReportHtml(rawHtml)",
    )
    node_script = (
        snippet
        + r"""
const results = {
  ctrlJs: isSafeReportUrl("java\tscript:alert(1)"),
  nulJs: isSafeReportUrl("java\u0000script:alert(1)"),
  vbscript: isSafeReportUrl("vbscript:msgbox(1)"),
  dataHtml: isSafeReportUrl("data:text/html,<script>alert(1)</script>"),
  dataSvgImg: isSafeReportUrl("data:image/svg+xml;base64,PHN2Zz4=", { allowImageData: true }),
  dataPngImg: isSafeReportUrl("data:image/png;base64,iVBORw0KGgo=", { allowImageData: true }),
  dataPngLink: isSafeReportUrl("data:image/png;base64,iVBORw0KGgo=", { allowImageData: false }),
  protoRel: isSafeReportUrl("//evil.example/a"),
  httpsOk: isSafeReportUrl("https://arxiv.org/abs/2501.00001"),
  mailtoOk: isSafeReportUrl("mailto:research@example.org"),
  fragOk: isSafeReportUrl("#paper-1"),
  relOk: isSafeReportUrl("images/fig1.png"),
  srcsetBad: isSafeReportSrcset("https://example.org/a.png 1x, javascript:alert(1) 2x"),
  srcsetGood: isSafeReportSrcset("https://example.org/a.png 1x, data:image/png;base64,AAAA 2x"),
  styleExpr: isSafeInlineStyle("width: expression(alert(1))"),
  styleUrlJs: isSafeInlineStyle("background: url(javascript:alert(1))"),
  styleImport: isSafeInlineStyle("@import url(https://evil.example/x.css)"),
  styleOk: isSafeInlineStyle("color: #123456; margin-top: 8px"),
  dangerousTags: REPORT_DANGEROUS_ELEMENTS,
};
console.log(JSON.stringify(results));
"""
    )
    res = subprocess.run(["node", "-"], input=node_script, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    assert data["ctrlJs"] is False
    assert data["nulJs"] is False
    assert data["vbscript"] is False
    assert data["dataHtml"] is False
    assert data["dataSvgImg"] is False
    assert data["dataPngImg"] is True
    assert data["dataPngLink"] is False
    assert data["protoRel"] is False
    assert data["httpsOk"] is True
    assert data["mailtoOk"] is True
    assert data["fragOk"] is True
    assert data["relOk"] is True
    assert data["srcsetBad"] is False
    assert data["srcsetGood"] is True
    assert data["styleExpr"] is False
    assert data["styleUrlJs"] is False
    assert data["styleImport"] is False
    assert data["styleOk"] is True
    for tag in ("template", "set", "animate", "foreignobject", "link", "script"):
        assert tag in data["dangerousTags"]


def test_report_preview_csp_uses_nonce_without_unsafe_inline():
    source = APP_JS.read_text(encoding="utf-8")
    block = source[source.index("function generateReportScriptNonce()"):]
    assert "script-src 'nonce-${scriptNonce}' ${origin}" in block
    assert "script-src 'unsafe-inline'" not in block
    assert '<script nonce="${scriptNonce}">' in block
