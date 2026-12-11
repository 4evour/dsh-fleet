"""P2-3 回归：patrol 表格按显示宽度（东亚宽字符 = 2）对齐。

`%-14s` 数码位，中文 alias 一个字占两列，表格会错位。这里验证：
  * display_width 对 ascii / CJK / 全角 / 组合字符的宽度；
  * 文本列超宽时按显示宽度截断（加 …），右对齐数字列不截断；
  * 中文 alias 与 ascii alias 的 last / title 列从**同一显示列**开始。
"""

import importlib.util
import pathlib
import sys
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))


def load_hyphen_tool(filename, module_name):
    spec = importlib.util.spec_from_file_location(module_name, str(TOOLS / filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


patrol = load_hyphen_tool("session-patrol.py", "session_patrol_p23")


class DisplayWidthTests(unittest.TestCase):
    def test_ascii_is_one_column(self):
        self.assertEqual(patrol.display_width("fe-563b"), 7)

    def test_cjk_is_two_columns(self):
        self.assertEqual(patrol.display_width("中文"), 4)
        self.assertEqual(patrol.display_width("证书"), 4)

    def test_fullwidth_and_combining(self):
        self.assertEqual(patrol.display_width("Ａ"), 2)  # 全角 A
        self.assertEqual(patrol.display_width("e\u0301"), 1)  # e + combining acute
        self.assertEqual(patrol.display_width(""), 0)

    def test_pad_cell_counts_display_columns(self):
        self.assertEqual(patrol.display_width(patrol._pad_cell("中文", 8)), 8)
        self.assertEqual(patrol._pad_cell("x", 3), "x  ")
        self.assertEqual(patrol._pad_cell("x", 3, right=True), "  x")

    def test_overwide_text_is_truncated_to_the_column(self):
        fitted = patrol._fit_cell("dns垃圾桶与滥用", 14)
        self.assertLessEqual(patrol.display_width(fitted), 14)
        self.assertTrue(fitted.endswith("…"), fitted)


class TableAlignmentTests(unittest.TestCase):
    def _session_row(self, alias, tail="TAIL"):
        return {"alias": alias, "state": "SILENT", "silent_min": 12.3,
                "events": 42, "errors": 1, "last_reply": tail, "last_error": ""}

    def test_session_tail_starts_at_the_same_display_column(self):
        # 14 + 1 + 8 + 1 + 7 + 1 + 6 + 1 + 5 + 2（列间空格 + last 前两格）
        expected = 14 + 1 + 8 + 1 + 7 + 1 + 6 + 1 + 5 + 2
        for alias in ("fe-563b", "中文别名", "dns垃圾桶与滥用"):
            line = patrol.format_session_row(self._session_row(alias))
            prefix = line[:line.index("TAIL")]
            self.assertEqual(patrol.display_width(prefix), expected,
                             "alias=%r line=%r" % (alias, line))

    def test_gap_title_starts_at_the_same_display_column(self):
        expected = 14 + 1 + 8 + 1 + 8 + 1 + 12 + 1
        for alias in ("fe-563b", "中文别名", "dns垃圾桶与滥用"):
            row = {"alias": alias, "state": "SILENT", "gap_min": 23.4,
                   "gap_at": "12-11 09:35", "title": "TITLE"}
            line = patrol.format_gap_row(row)
            self.assertEqual(patrol.display_width(line[:line.index("TITLE")]), expected,
                             line)

    def test_headers_keep_the_same_columns(self):
        header = patrol.format_session_header()
        self.assertIn("last", header)
        title_line = patrol.format_title_line({"title": "标题"})
        self.assertTrue(title_line.startswith(" " * 14))
        self.assertIn("标题：标题", title_line)

    def test_long_numbers_are_not_truncated(self):
        row = {"alias": "x", "state": "SILENT", "gap_min": 10000.0,
               "gap_at": "12-11 09:35", "title": "T"}
        line = patrol.format_gap_row(row)
        self.assertIn("10000.0m", line)


if __name__ == "__main__":
    unittest.main()
