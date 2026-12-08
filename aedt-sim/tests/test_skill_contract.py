#!/usr/bin/env python3
"""aedt-sim 的合同测试。

只机械校验「能被测试强制」的部分：身份、触发描述、薄度、原始标识、不泄漏机器信息、
以及"缺前置条件要停下"的措辞。至于接口是否真能用，属于 AEDT 真机验证，不做字符串断言。
"""
from __future__ import annotations

import re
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
    block = text[4:end]
    data = {}
    for line in block.splitlines():
        if not line.strip():
            continue
        key, _, value = line.partition(":")
        data[key.strip()] = value.strip()
    return data


class SkillContract(unittest.TestCase):
    def test_name_matches_directory(self):
        fm = frontmatter(read())
        self.assertIn("name", fm)
        self.assertEqual(fm["name"], SKILL_ROOT.name)

    def test_description_is_trigger_not_workflow(self):
        desc = frontmatter(read()).get("description", "")
        self.assertGreater(len(desc), 40, "描述太短，无法让 agent 判断何时加载")
        for word in ("AEDT", "HFSS", "仿真", "脚本", "排查"):
            self.assertIn(word, desc)
        # 描述里不该塞执行步骤
        for marker in ("步骤 1", "第一步", "## ", "\n"):
            self.assertNotIn(marker, desc)

    def test_stays_thin(self):
        lines = read().splitlines()
        self.assertLessEqual(len(lines), 70, "主文件开始变厚了：把细节移到笔记或 reference")

    def test_keeps_raw_identifiers(self):
        text = read()
        for ident in ("WhichAxis", "DrivenTerminal", "AssignTerminal", "FullResistance",
                      "ExportNetworkData", "LinearStep", "Fast", "WORK_DIR", "MODE", "T1"):
            self.assertIn(ident, text, f"缺少原始标识 {ident}")

    def test_no_machine_specific_leaks(self):
        raw = read()
        patterns = {
            "绝对用户路径": r"/Users/[A-Za-z0-9._-]+",
            "虚拟机 UUID": r"\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?",
            "许可证服务器": r"\d{3,5}@[A-Za-z0-9.-]+",
            "真实 Windows 工作目录": r"C:\\\\work\\\\[A-Za-z0-9_-]+",
        }
        for label, pat in patterns.items():
            self.assertIsNone(re.search(pat, raw), f"技能里出现了{label}，应当只留占位符")

    def test_declares_preconditions_and_stop_path(self):
        text = read()
        self.assertIn("前提", text)
        self.assertIn("tools/aedt/", text)
        self.assertIn("停下问", text, "缺前置条件时必须写明停下，而不是自己造目录")

    def test_points_at_single_source_of_truth(self):
        text = read()
        self.assertIn("docs/aedt-scripting-notes.md", text)
        self.assertIn("唯一真相", text)
        # 未验证清单必须被点到，避免把候选当结论
        self.assertIn("未验证", text)


if __name__ == "__main__":
    unittest.main()
