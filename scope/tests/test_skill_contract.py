#!/usr/bin/env python3
"""scope 的合同测试。

机械校验：frontmatter、触发描述、主文件薄度、关键原始标识、无本机路径泄漏、
脚本可导入/可运行、参考文件与模板存在。
"""
from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
SKILL = SKILL_ROOT / "SKILL.md"


def read() -> str:
    return SKILL.read_text(encoding="utf-8")


def frontmatter(text: str) -> dict:
    if not text.startswith("---\n"):
        raise AssertionError("SKILL.md 必须以 --- 开头的 frontmatter")
    end = text.index("\n---\n", 4)
    data = {}
    for line in text[4:end].splitlines():
        if not line.strip():
            continue
        key, _, value = line.partition(":")
        data[key.strip()] = value.strip()
    return data


class SkillContract(unittest.TestCase):
    def test_name_matches_directory(self):
        fm = frontmatter(read())
        self.assertEqual(fm.get("name"), SKILL_ROOT.name)

    def test_description_is_trigger_not_workflow(self):
        desc = frontmatter(read()).get("description", "")
        self.assertGreater(len(desc), 40)
        for word in ("示波器", "波形", "分析报告", "DHO914", "VISA"):
            self.assertIn(word, desc)
        for marker in ("步骤 1", "第一步", "## ", "\n"):
            self.assertNotIn(marker, desc)

    def test_stays_thin(self):
        self.assertLessEqual(len(read().splitlines()), 100,
                             "主文件变厚：细节应下沉到 references/ 或 templates/")

    def test_keeps_raw_identifiers(self):
        text = read()
        for ident in ("dho_capture.py", "analyze_waveforms.py", "capture_meta.json",
                      ":WAV:START", ":WAV:STOP", ":WAV:SOUR", "y_reference",
                      "y_origin_counts", "y_increment"):
            self.assertIn(ident, text, f"缺少原始标识 {ident}")

    def test_no_machine_specific_leaks(self):
        raw = read()
        self.assertIsNone(re.search(r"/Users/[A-Za-z0-9._-]+", raw))
        self.assertIsNone(re.search(r"/home/[A-Za-z0-9._-]+", raw))
        self.assertIsNone(re.search(r"glpat-[A-Za-z0-9_-]+", raw))

    def test_declares_scope_and_boundaries(self):
        text = read()
        self.assertIn("适用", text)
        self.assertIn("不适用", text)
        self.assertIn("只读", text)
        self.assertIn("【待确认】", text)

    def test_referenced_files_exist(self):
        for rel in ("references/instruments.md", "references/measurement-guidelines.md",
                    "templates/report_template.md", "scripts/dho_capture.py",
                    "scripts/analyze_waveforms.py", "scripts/test_analyze_waveforms.py"):
            self.assertTrue((SKILL_ROOT / rel).is_file(), f"缺少 {rel}")

    def test_scripts_importable_and_help(self):
        for script in ("dho_capture.py", "analyze_waveforms.py"):
            p = subprocess.run([sys.executable, str(SKILL_ROOT / "scripts" / script), "--help"],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)

    def test_scripts_unit_tests_pass(self):
        p = subprocess.run([sys.executable, "-m", "unittest", "discover",
                            "-s", str(SKILL_ROOT / "scripts"), "-p", "test_*.py"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)


if __name__ == "__main__":
    unittest.main()
