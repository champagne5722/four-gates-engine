"""小型 YAML 讀取器：讀得懂的要讀對，讀不懂的要說是第幾行，不可以猜。"""
import unittest

import test_base_config as flow

import init_project
from read_yaml import YamlError, read_yaml

GOOD = (
    # 空的、單一文字、註解
    ("", ""), ("# 只有註解\n", ""), ("文字", "文字"), ("a: 1 # 說明", {"a": "1"}), ("a: b#c", {"a": "b#c"}), ("a:\nb:", {"a": "", "b": ""}),
    # 縮排
    ("a:\n  b: c\n  d:\n      e: f\ng: h", {"a": {"b": "c", "d": {"e": "f"}}, "g": "h"}),
    ("a:\n- b\n- c: d\n  e: f\n-\n  g\ng: h", {"a": ["b", {"c": "d", "e": "f"}, "g"], "g": "h"}),
    ("- - a\n  - b\n-   c: d\n    e: f", [["a", "b"], {"c": "d", "e": "f"}]),
    ("? a\n: b\n? c", {"a": "b", "c": ""}), ("a:\n  - b\n\n# x\n  - c", {"a": ["b", "c"]}),
    # 文字裡的記號
    ("a: b:c\nd: http://e/*\n-f: ?g\nh: -1", {"a": "b:c", "d": "http://e/*", "-f": "?g", "h": "-1"}),
    ("a: ${{ x.y || 'z' }}", {"a": "${{ x.y || 'z' }}"}), ("a: b\n  c\n\n  d\ne: f", {"a": "b c\nd", "e": "f"}),
    # 引號
    ("a: 'it''s'\n'b': \"\\x41\\u0042\\n\\\"\"", {"a": "it's", "b": 'AB\n"'}), ("a: \"b\n  c\n\n  d \\\n  e\"", {"a": "b c\nd e"}),
    ("a: 'b: c # d'", {"a": "b: c # d"}),
    # 整段文字
    ("a: |\n  b: c\n    # d\n\n  e\nf: g", {"a": "b: c\n  # d\n\ne\n", "f": "g"}), ("a: |-\n  b\n\n", {"a": "b"}), ("a: |+\n  b\n\nc: d", {"a": "b\n\n", "c": "d"}),
    ("a: >\n  b\n  c\n\n  d\n    e\n  f\n", {"a": "b c\nd\n  e\nf\n"}), ("a: |2\n    b\n   c\n", {"a": "  b\n c\n"}),
    ("a: |\nb: c", {"a": "", "b": "c"}), ("- |\n a\n- b", ["a\n", "b"]),
    # [] 與 {}
    ("a: [b, 'c', {d: e}, [], f: g, ]", {"a": ["b", "c", {"d": "e"}, [], {"f": "g"}]}), ("{\n  a: b, # c\n  \"d\":e,\n  f,\n}", {"a": "b", "d": "e", "f": ""}),
    ("a: {b: changes/*, c: d\n  e}", {"a": {"b": "changes/*", "c": "d e"}}),
    # 錨點、標籤、合併
    ("a: &x\n  b: c\nd: *x\ne: [*x, &y z, *y]", {"a": {"b": "c"}, "d": {"b": "c"}, "e": [{"b": "c"}, "z", "z"]}),
    ("&x a: &y b\nc: *x\n*y : d", {"a": "b", "c": "a", "b": "d"}), ("a: &x 1\nb: &x 2\nc: *x", {"a": "1", "b": "2", "c": "2"}),
    ("a: !!str b\nc: !x [d]\ne: !!map\n  f: g", {"a": "b", "c": ["d"], "e": {"f": "g"}}),
    ("a: &x {b: 1, c: 2}\nd:\n  <<: *x\n  b: 3\ne:\n  <<: [{b: 4}, *x]", {"a": {"b": "1", "c": "2"}, "d": {"c": "2", "b": "3"}, "e": {"c": "2", "b": "4"}}),
    # 整份
    ("%YAML 1.2\n---\na: b\n...\n# x\n", {"a": "b"}), ("--- {a: b}", {"a": "b"}), ("\ufeffa: b\r\nc: d\r", {"a": "b", "c": "d"}), ("a: |\n  ---\n  b", {"a": "---\nb"}),
)
BAD = (
    ("a: b\na: c", 2), ("x: {a: b,\n a: c}", 2), ("a: b\n---\nc: d", 2), ("a: b: c", 1), ("a: 'b", 1), ("a: [b", 1), ("a: [b}", 1), ("a: [b,, c]", 1),
    ("a: *x", 1), ("a:\n\tb: c", 2), ("a:\n    b: c\n  d: e", 3), ("a:\n  - b\n  c: d", 3), ("- a\nb: c", 2), ("a: 'b' c", 1), ("a: \"\\q\"", 1),
    ("a: |x\n  b", 1), ("a: @b", 1), ("a\nb: c", 2), ("? [a]\n: b", 1), ("a:\n  <<: b", 2), ("[" * 5000, 1), ("a: {b: ${{ c }}}", 1),
)


class ReadYamlTests(unittest.TestCase):
    maxDiff = None

    def test_what_it_reads(self):
        for text, value in GOOD:
            with self.subTest(text=text):
                self.assertEqual(read_yaml(text), value)

    def test_what_it_refuses(self):
        for text, line in BAD:
            with self.subTest(text=text[:40]):
                with self.assertRaises(YamlError) as caught:
                    read_yaml(text)
                self.assertEqual(caught.exception.line, line)

    def test_cut_or_damaged_files_never_crash(self):
        """任何一段壞掉都只能是「讀不懂」，不可以是別的錯誤，否則檢查會連報告都沒有。"""
        text = "\n".join(t for t, _ in GOOD) + init_project.GATES_YML
        for start in range(0, len(text), 7):
            for piece in (text[start:], text[:start], text[:start] + "'" + text[start:], text[start:start + 60]):
                try:
                    read_yaml(piece)
                except YamlError:
                    pass

    def test_real_workflows(self):
        shared = read_yaml((flow.ROOT / ".github/workflows/four-gates-check.yml").read_text(encoding="utf-8"))
        steps = shared["jobs"]["four-gates"]["steps"]
        self.assertEqual(len(steps), 7)
        verify = next(s for s in steps if s.get("id") == "verify")
        self.assertEqual((verify["uses"], verify["with"]["pr_dir"]), ("$/actions/verify", "${{ inputs.pr_dir }}"))
        self.assertIn("gate-report.md", steps[3]["run"])
        gates = read_yaml(init_project.GATES_YML.replace("@REPO@", "owner/four-gates-engine").replace("@SHA@", "SHA"))
        self.assertEqual(gates["jobs"]["gates"]["with"], {"engine_ref": "SHA", "pr_dir": "changes/*"})
        self.assertEqual(gates["on"]["pull_request"]["types"], ["opened", "synchronize", "reopened", "edited"])


if __name__ == "__main__":
    unittest.main()
