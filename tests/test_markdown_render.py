"""Results render as Markdown, built from text nodes only: report text can never become live HTML or a script link."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def render(tmp_path, text, language="zh"):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    source = tmp_path / "report.md"
    source.write_text(text, encoding="utf-8")
    result = subprocess.run(["node", str(ROOT / "tests/js/markdown_harness.js"), str(ROOT / "src/attention/resources/web/secretary.js"), str(source), language],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return result.stdout.replace("\n", "")


def test_common_markdown_renders(tmp_path):
    html = render(tmp_path, "# 结论\n\n**重点** 和 *次要*，见 [官网](https://example.com) 或 https://example.org/a。\n\n"
                            "1. 一\n   - 子项\n2. 二\n\n> 引用\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```\ncode\n```\n")
    for fragment in ["<h2>结论</h2>", "<strong>重点</strong>", "<em>次要</em>", '<a href="https://example.com" target="_blank">官网</a>',
                     '<a href="https://example.org/a" target="_blank">https://example.org/a</a>', "<ol><li>一<ul><li>子项</li></ul></li>",
                     "<blockquote><p>引用</p></blockquote>", "<th>a</th>", "<td>2</td>", "<pre><code>code</code></pre>"]:
        assert fragment in html


def test_report_text_never_becomes_html_or_a_script_link(tmp_path):
    html = render(tmp_path, '<script>alert(1)</script> <img src=x onerror=alert(2)> [x](javascript:alert(3)) **https://a.example/b**')
    assert "<script" not in html and "<img" not in html and 'href="javascript' not in html
    assert "&lt;script>" in html and 'href="https://a.example/b"' in html


@pytest.mark.parametrize("language,label", [("zh", "复制"), ("en", "Copy")])
def test_code_controls_follow_language_without_translating_report(tmp_path, language, label):
    html = render(tmp_path, "# 用户的结论\n\n```\necho 中文内容\n```\n", language)
    assert f'>{label}</button>' in html
    assert "用户的结论" in html and "echo 中文内容" in html
