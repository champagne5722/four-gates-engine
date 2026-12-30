"""只有真的交給四關引擎的 pr_dir 才算啟用；長得像的文字不算，換一種合法寫法也要認得出來。

前兩組都用真的 git 版本，執行 actions/verify/action.yml 裡的那段腳本或同一支讀取程式。
"""
import shutil
import unittest

import test_base_config as flow
import test_folder_protection as folders
import test_parallel_changes as parallel

import fetch_base_config
import verify_gates as vg

OTHER = "  documentation:\n    runs-on: ubuntu-latest\n"
STEPS = "    steps:\n"
ECHO = STEPS + "      - run: echo ok\n"
CALL = "    uses: owner/four-gates-engine/.github/workflows/four-gates-check.yml@SHA\n"
HEAD = "on:\n  pull_request:\n    branches: [main]\n"
DOCS_YML = ".github/workflows/docs.yml"
INNER = ".github/workflows/inner.yml"


class LookAlikeTests(parallel.TwoChangesCase):
    """目標分支沒有啟用，只是別的地方有同樣的文字：正常的小改動照舊要過，報告也不可以說專案已經改制。"""

    def assert_not_enabled(self, text=flow.GATES, **others):
        self.git("checkout", "-q", "-f", "main")
        self.put(flow.WORKFLOW, text)
        for name, content in others.items():
            self.put(".github/workflows/%s.yml" % name, content)
        self.commit("look alike")
        self.start("feat/a")
        self.put("README.md", "改一個字")
        self.fill("current")
        self.assert_only(self.check())
        self.assertNotIn("pr_dir", self.report)
        self.assertNotIn("每張改動用自己的資料夾", self.report)
        data = fetch_base_config.collect(self.repo, "HEAD^1", "project-gate.json", pr_dir="changes/current")
        self.assertEqual((data["pr_dir"], data["change_folders"]), ("changes/current", None))

    def test_env_of_another_job(self):
        self.assert_not_enabled(flow.GATES + OTHER + "    env:\n      pr_dir: changes/*\n" + ECHO)

    def test_env_of_the_whole_file_and_of_a_step(self):
        self.assert_not_enabled(flow.GATES + "env:\n  pr_dir: changes/*\n")
        self.assert_not_enabled(flow.GATES + OTHER + ECHO + "        env: {pr_dir: changes/*}\n")

    def test_quoted_env(self):
        self.assert_not_enabled(flow.GATES + OTHER + "    env:\n      \"pr_dir\": 'changes/*'\n" + ECHO)

    def test_env_shared_with_an_anchor(self):
        self.assert_not_enabled(flow.GATES + OTHER + "    env: &dirs\n      pr_dir: changes/*\n" + ECHO
                                + "        env: *dirs\n")

    def test_input_of_another_action(self):
        self.assert_not_enabled(flow.GATES + OTHER + STEPS + "      - uses: owner/publish@v1\n        with:\n          pr_dir: changes/*\n")

    def test_action_with_a_similar_name(self):
        for uses in ("owner/publish/actions/verify@v1", "owner/four-gates-check@v1", "owner/four-gates-engine/actions/weekly-antirot@v1"):
            with self.subTest(uses=uses):
                self.assert_not_enabled(flow.GATES + OTHER + STEPS + "      - uses: %s\n        with: {pr_dir: changes/*}\n" % uses)

    def test_input_of_another_reusable_workflow(self):
        for uses in ("owner/docs/.github/workflows/publish.yml@v1", "owner/docs/.github/workflows/not-four-gates-check.yml@v1"):
            with self.subTest(uses=uses):
                self.assert_not_enabled(flow.GATES + "  documentation:\n    uses: %s\n    with:\n      pr_dir: changes/*\n" % uses)

    def test_input_of_another_job_next_to_a_call_with_its_own_value(self):
        self.assert_not_enabled(flow.GATES + "    with:\n      pr_dir: changes/current\n"
                                "  documentation:\n    uses: owner/docs/.github/workflows/publish.yml@v1\n    with: {pr_dir: changes/*}\n")

    def test_text_inside_a_script(self):
        for mark in ("|", ">-", "|2"):
            with self.subTest(mark=mark):
                self.assert_not_enabled(flow.GATES + OTHER + STEPS + "      - run: %s\n          cat <<'EOF'\n" % mark
                                        + "".join("          " + line + "\n" for line in (CALL + "with:\n  pr_dir: changes/*\nEOF").splitlines()))

    def test_text_inside_quotes(self):
        self.assert_not_enabled(flow.GATES + OTHER + "    name: \"\n      pr_dir: changes/*\n      \"\n" + ECHO)
        self.assert_not_enabled(flow.GATES + OTHER + STEPS + "      - name: 'pr_dir: changes/*'\n        run: echo ok\n")

    def test_matrix(self):
        self.assert_not_enabled(flow.GATES + OTHER + "    strategy:\n      matrix:\n        include:\n          - pr_dir: changes/*\n" + ECHO)

    def test_comments(self):
        """這一條本來就分得出來，留著避免以後退步。"""
        self.assert_not_enabled(flow.GATES + "    with:\n      # pr_dir: changes/*\n      engine_ref: SHA # pr_dir: changes/*\n")

    def test_another_file_that_only_mentions_the_engine(self):
        self.assert_not_enabled(docs="# 和 four-gates-check 一起跑\n" + HEAD + "jobs:\n" + OTHER + "    env:\n      pr_dir: changes/*\n" + ECHO)

    def test_outer_workflow_whose_input_never_reaches_the_engine(self):
        """中間那一份自己寫死位置，外層同名的輸入是給別的用途。"""
        self.assert_not_enabled(
            HEAD + "jobs:\n  a:\n    uses: ./.github/workflows/inner.yml\n    with:\n      pr_dir: changes/*\n",
            inner="on:\n  workflow_call:\n    inputs:\n      pr_dir: {type: string}\njobs:\n  gates:\n" + CALL
                  + "    with:\n      pr_dir: changes/current\n")

    def test_same_file_name_in_another_repository(self):
        """別的 repo 也有一份 inner.yml：傳給它的值和這裡的四關無關。"""
        inner = "on:\n  workflow_call:\n    inputs:\n      pr_dir: {type: string, default: changes/current}\njobs:\n  gates:\n" + CALL \
            + "    with:\n      pr_dir: ${{ inputs.pr_dir }}\n"
        self.git("checkout", "-q", "main")
        self.put(INNER, inner)
        self.put(flow.WORKFLOW, HEAD + "jobs:\n  gates:\n    uses: ./.github/workflows/inner.yml\n"
                 "  docs:\n    uses: owner/docs/.github/workflows/inner.yml@v1\n    with: {pr_dir: changes/*}\n")
        self.commit("two inners")
        self.start("feat/a")
        self.fill("current")
        self.assert_only(self.check())
        self.assertNotIn("pr_dir", self.report)


class ConfigPathLookAlikeTests(folders.RuleCase):
    """同一支程式也用來找 config_path，所以有同樣的誤認。"""

    def test_config_path_of_another_job(self):
        self.git("checkout", "-q", "main")
        self.put("docs.json", dict(self.config, error_history_path="docs-history.json"))
        self.put("docs-history.json", {"errors": [{"id": "E-7", "occurrence_count": 5}]})
        self.put(flow.WORKFLOW, flow.GATES + "    with:\n      pr_dir: changes/*\n" + OTHER + "    env:\n      config_path: docs.json\n" + ECHO)
        self.commit("docs")
        self.start("feat/a")
        self.fill("a-1", "major")
        self.error("a-1", "E-7")
        self.assert_only(self.check())
        self.assertNotIn("config_path", self.report)


class SpellingTests(folders.RuleCase):
    """真的啟用的專案，用哪一種合法寫法都一樣：這張把設定拿掉、刪舊紀錄，照樣擋得住。"""

    def assert_enabled(self, text, **others):
        self.git("checkout", "-q", "-f", "main")
        self.put(flow.WORKFLOW, text)
        for name, content in others.items():
            self.put(".github/workflows/%s.yml" % name, content)
        self.commit("spelling")
        # 啟用的那一張：流程檔裡讀得出設定，不會被 META-17 擋。
        self.start("feat/a")
        self.fill("a-1", "major")
        self.commit("change")
        data = fetch_base_config.collect(self.repo, "main", "project-gate.json", pr_dir="changes/*")
        self.assertTrue(data["change_folders"]["readable"], text)
        # 之後的每一張：設定被拿掉，舊紀錄仍受保護。
        self.wire(None)
        shutil.rmtree(str(self.repo / "changes/old-1"))
        self.commit("drop")
        data = fetch_base_config.collect(self.repo, "main", "project-gate.json", pr_dir="changes/current")
        self.assertEqual((data["pr_dir"], data["change_folders"] and data["change_folders"]["old_touched"]),
                         ("changes/*", ["changes/old-1"]), text)

    def test_ways_to_write_the_value(self):
        for value in ("changes/*", "'changes/*'", '"changes/*"', '"changes\\x2f\\u002A"', ">-\n        changes/*", "|\n        changes/*",
                      "\n        changes/*", "\n        # 說明\n        'changes/*'", "!!str changes/*", "&dir changes/*", "changes/*/",
                      "${{ 'changes/*' }}"):
            with self.subTest(value=value):
                self.assert_enabled(flow.GATES + "    with:\n      pr_dir: %s\n      engine_ref: SHA\n" % value)

    def test_ways_to_write_the_name(self):
        for name in ("pr_dir", "'pr_dir'", '"pr_dir" ', '"pr\\x5fdir"', "PR_DIR", "? pr_dir\n      ", "!!str pr_dir", "&key pr_dir"):
            with self.subTest(name=name):
                self.assert_enabled(flow.GATES + "    with:\n      engine_ref: SHA\n      %s: changes/*\n" % name)

    def test_ways_to_write_the_job(self):
        uses = CALL.split()[1]
        for job in ("  gates: {uses: %s, with: {engine_ref: SHA, pr_dir: changes/*}}\n" % uses,
                    "  gates: {\n    uses: '%s', # 說明\n    with: {\n      \"pr_dir\":\"changes/*\",\n    },\n  }\n" % uses,
                    "  gates:\n    with:\n        pr_dir: changes/*\n    uses: \"%s\"\n" % uses,
                    "  gates:\n    uses:\n      %s\n    'with':\n      pr_dir: changes/*\n" % uses,
                    "  gates:\n    uses: %s\n    with: &x\n      pr_dir: changes/*\n  again:\n    uses: owner/a/.github/workflows/b.yml@c\n    with: *x\n" % uses,
                    "  first:\n    uses: owner/a/.github/workflows/b.yml@c\n    with: &x\n      pr_dir: changes/*\n  gates:\n    uses: %s\n    with: *x\n" % uses,
                    "  first:\n    runs-on: x\n    env: {A: &dir changes/*}\n  gates:\n    uses: %s\n    with:\n      pr_dir: *dir\n" % uses,
                    "  gates:\n    uses: %s\n    with:\n      <<: {pr_dir: changes/*}\n" % uses,
                    "  gates:\n    uses: %s\n    with:\n      pr_dir: changes/*\n" % uses.replace(".yml", ".yaml")):
            with self.subTest(job=job):
                self.assert_enabled(HEAD + "jobs:\n" + job)

    def test_ways_to_write_the_file(self):
        text = flow.GATES + "    with:\n      pr_dir: changes/*\n"
        for whole in ("---\n" + text + "...\n", "%YAML 1.2\n---\n" + text, "\ufeff" + text, "# 說明\n\n" + text.rstrip("\n")):
            with self.subTest(whole=whole):
                self.assert_enabled(whole)

    def test_windows_line_ends(self):
        path = self.repo / flow.WORKFLOW
        self.git("checkout", "-q", "main")
        path.write_bytes((flow.GATES + "    with:\n      pr_dir: changes/*\n").replace("\n", "\r\n").encode("utf-8"))
        self.commit("crlf")
        self.assertIn(b"\r\n", self.git("cat-file", "blob", "HEAD:" + flow.WORKFLOW).encode("utf-8").replace(b"\n", b"\r\n"))
        self.assertEqual(fetch_base_config.collect(self.repo, "HEAD", "project-gate.json")["pr_dir"], "changes/*")

    def test_step_that_runs_the_engine_directly(self):
        self.assert_enabled(HEAD + "jobs:\n  four-gates-check:\n    runs-on: ubuntu-latest\n    steps:\n    - uses: actions/checkout@v4\n"
                            "    - uses: owner/four-gates-engine/actions/verify@SHA\n      with:\n        pr_dir: changes/*\n")

    def test_value_handed_over_by_outer_workflows(self):
        """外層寫值，中間那一份用別的名稱轉交；沒寫時看中間那一份的預設值。"""
        inner = "on:\n  workflow_call:\n    inputs:\n      folder:\n        type: string\n        default: %s\njobs:\n  gates:\n" + CALL \
            + "    with:\n      pr_dir: %s\n"
        outer = HEAD + "jobs:\n  a:\n    uses: ./.github/workflows/inner.yml\n"
        for default, forward, given in (("changes/current", "${{ inputs.folder }}", "    with:\n      folder: changes/*\n"),
                                        ("changes/current", "${{inputs['folder']}}", "    with: {Folder: 'changes/*'}\n"),
                                        ("changes/*", "'${{ inputs.folder }}'", "")):
            with self.subTest(default=default, forward=forward):
                self.assert_enabled(outer + given, inner=inner % (default, forward))

    def test_own_copy_of_the_shared_workflow(self):
        """專案把共用流程複製成自己的一份，並改了預設值。"""
        copy = "on:\n  workflow_call:\n    inputs:\n      pr_dir: {type: string, default: changes/*}\njobs:\n  a:\n    runs-on: x\n" + ECHO
        for given in ("", "    with:\n", "    with: {config_path: project-gate.json}\n"):
            with self.subTest(given=given):
                self.assert_enabled(HEAD + "jobs:\n  gates:\n    uses: ./.github/workflows/four-gates-check.yml\n" + given,
                                    **{"four-gates-check": copy})

    def test_look_alikes_do_not_hide_the_real_setting(self):
        self.assert_enabled(flow.GATES + "    with:\n      pr_dir: changes/*\n" + OTHER + "    env:\n      pr_dir: other/*\n" + ECHO)
        data = fetch_base_config.collect(self.repo, "main", "project-gate.json", pr_dir="other/*")
        self.assertEqual(data["pr_dir"], "changes/*")


class CannotReadTests(folders.RuleCase):
    """看不出來的時候：要啟用的那一張在合併前擋下，並說清楚是哪個檔、為什麼。"""

    def test_reason_is_named(self):
        gates = flow.GATES + "    with:\n      pr_dir: %s\n"
        for text, reason in ((gates % "${{ vars.PR_DIR }}", "${{ vars.PR_DIR }}"),
                             (gates % "${{ matrix.dir }}", "${{ matrix.dir }}"),
                             (gates % "changes/${{ inputs.kind }}", "要到執行時才知道"),
                             (flow.GATES + OTHER + "    env:\n      pr_dir: changes/*\n" + ECHO, "沒有任何一個呼叫四關引擎的地方"),
                             (gates % "changes/*" + "      pr_dir: changes/*\n", "第 9 行讀不懂"),
                             (HEAD + "jobs:\n  gates:\n    uses: owner/shared/.github/workflows/gates.yml@v1\n    with:\n      pr_dir: changes/*\n",
                              "不是四關引擎本身")):
            with self.subTest(reason=reason):
                self.start("feat/a")
                self.wire("changes/*", text=text)
                self.fill("a-1", "major")
                self.assert_only(self.check(), "META-17")
                self.assertIn(reason, self.report)
                self.assertIn(flow.WORKFLOW, self.report)
                self.assertIn("直接寫 `pr_dir: changes/*`", self.report)

    def broken_target(self, text):
        self.git("checkout", "-q", "main")
        self.put(flow.WORKFLOW, text)
        self.commit("broken")
        self.start("feat/a")

    def test_broken_target_file_is_treated_as_enabled_when_it_is_edited(self):
        """目標分支那一份讀不懂，這張又改了它：先當成已啟用，並說清楚是推測。"""
        broken = flow.GATES + "    with:\n      pr_dir: changes/*\n      pr_dir: changes/*\n"
        self.broken_target(broken)
        self.wire(None)
        self.fill("current", "major")
        shutil.rmtree(str(self.repo / "changes/old-1"))
        self.assert_only(self.check(), "META-14", "META-15")
        self.assertIn("第 9 行讀不懂", self.report)
        self.assertIn("先當成已啟用", self.report)
        self.assertNotIn("這個專案已經改成", self.report)
        # 報告說的出路真的走得通：放在自己的資料夾，而且不動舊紀錄。
        self.start("feat/b")
        self.wire(None)
        self.fill("b-1", "major")
        self.assert_only(self.check())
        self.assertIn("看不出有沒有啟用", self.standard_changes())

    def test_broken_target_file_changes_nothing_when_it_stays(self):
        """那一份沒動，只改別的流程檔：這次傳進來的值就是答案，沒啟用就照舊。"""
        self.broken_target(flow.GATES + OTHER + "    env:\n      pr_dir: changes/*\n      pr_dir: changes/*\n" + ECHO)
        self.pr_dir = "changes/current"
        self.put(".github/workflows/deploy.yml", "on: pull_request\n")
        self.fill("current")
        self.assert_only(self.check())
        self.assertNotIn("pr_dir", self.report)

    def test_unrelated_broken_file_changes_nothing(self):
        self.git("checkout", "-q", "main")
        self.put(flow.WORKFLOW, flow.GATES)
        self.put(DOCS_YML, "a: [\npr_dir: changes/*\n")
        self.commit("broken docs")
        self.start("feat/a")
        self.pr_dir = "changes/current"
        self.put(DOCS_YML, "a: 1\n")
        self.fill("current")
        self.assert_only(self.check())
        self.assertNotIn("pr_dir", self.report)

    def test_every_file_on_the_way_needs_a_big_change(self):
        """設定寫在外層、那一份沒提到四關：改它一樣是改檢查標準。"""
        self.git("checkout", "-q", "main")
        self.put(INNER, "on:\n  workflow_call:\n    inputs:\n      pr_dir: {type: string}\njobs:\n  gates:\n" + CALL
                 + "    with:\n      pr_dir: ${{ inputs.pr_dir }}\n")
        self.put(flow.WORKFLOW, HEAD + "jobs:\n  a:\n    uses: ./.github/workflows/inner.yml\n    with:\n      pr_dir: changes/*\n")
        self.commit("nested")
        self.start("feat/a")
        self.put(flow.WORKFLOW, HEAD + "jobs:\n  a:\n    uses: ./.github/workflows/inner.yml\n    with:\n      pr_dir: changes/*\n" + OTHER + ECHO)
        self.fill("a-1")
        self.assert_only(self.check(caller=".github/workflows/deploy.yml"), "META-05")
        self.assertIn(flow.WORKFLOW, self.report)


class DefaultsTests(unittest.TestCase):
    def test_defaults_match_the_shared_workflow(self):
        text = (flow.ROOT / ".github/workflows/four-gates-check.yml").read_text(encoding="utf-8")
        inputs = fetch_base_config.read_yaml(text)["on"]["workflow_call"]["inputs"]
        self.assertEqual({k: inputs[k]["default"] for k in fetch_base_config.ENGINE_DEFAULTS}, fetch_base_config.ENGINE_DEFAULTS)
        self.assertEqual(vg.SHARED_FOLDER, inputs["pr_dir"]["default"].split("/")[1])


if __name__ == "__main__":
    unittest.main()
