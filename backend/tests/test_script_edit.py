"""讲稿写回与复核记录（界面上改讲稿、把待复核标成已复核）。"""

from __future__ import annotations

import io
import json
import sys
import unittest
import zipfile
from xml.dom import minidom
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND, _BACKEND / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import test_pipeline_integration as tpi  # noqa: E402
import test_server as ts  # noqa: E402
from lectio import prompts, providers, quality  # noqa: E402
from lectio.config import RunConfig  # noqa: E402
from lectio.models import Slide  # noqa: E402

server = ts.server

NEW = "先把概念讲清楚。[停顿]数字媒体用二进制记录信息，这一点贯穿整章。"


class TestScriptEdit(ts.ServerTestCase):
    def setUp(self):
        super().setUp()
        self.course = self.out_root / "测试课"
        # 逐页缓存：下一次续跑读的是它
        self.cache = self.root / ".work" / "ch9" / "state.json"
        self.cache.write_text(json.dumps({
            "version": 1, "title": "测试课",
            "pages": {"2": {"script": "第二页讲稿", "script_clean": "第二页讲稿",
                            "script_tts": "旧朗读稿", "script_tts_src": "x", "note": "第二页讲义",
                            "contract_issues": {"stage4_scripts": ["旧标记"],
                                                "stage1_notes": ["讲义的标记"]}}},
        }, ensure_ascii=False), encoding="utf-8")

    def post(self, path, body):
        response = self.client.post(path, json=body)
        return response.status_code, json.loads(response.data.decode("utf-8"))

    def save(self, text=NEW, page=2):
        return self.post(f"/api/courses/测试课/pages/{page}/script", {"text": text})

    def report(self):
        return json.loads((self.course / "report.json").read_text(encoding="utf-8"))

    def test_save_reaches_every_reader(self):
        code, data = self.save()
        self.assertEqual(code, 200, data)
        self.assertFalse(data["unchanged"])
        self.assertEqual(data["pauses"], 1)
        self.assertGreater(data["chars"], 20)

        # 合成音频读的逐页文件、合并稿、TTS 稿
        self.assertEqual((self.course / "讲稿" / "page_002.md").read_text(encoding="utf-8"), NEW)
        self.assertIn("数字媒体用二进制记录信息", (self.course / "讲稿.md").read_text(encoding="utf-8"))
        tts_text = (self.course / "讲稿" / "TTS稿.md").read_text(encoding="utf-8")
        self.assertIn("数字媒体用二进制记录信息", tts_text)
        self.assertNotIn("[停顿]", tts_text)

        # 界面读的报告和时长表
        page = next(p for p in self.report()["pages"] if p["index"] == 2)
        self.assertEqual(page["script"], NEW)
        self.assertNotIn("[停顿]", page["script_clean"])
        pacing = json.loads((self.course / "pacing.json").read_text(encoding="utf-8"))
        row = next(p for p in pacing["pages"] if p["page"] == 2)
        self.assertEqual(row["chars"], data["chars"])
        self.assertEqual(self.report()["pacing"]["total_chars"], pacing["total_chars"])

        _, detail = self.get_json("/api/courses/测试课/pages/2")
        self.assertEqual(detail["speechFile"], NEW)
        self.assertEqual(detail["chars"], data["chars"])

    def test_cache_is_updated_so_resume_keeps_the_edit(self):
        self.save()
        page = json.loads(self.cache.read_text(encoding="utf-8"))["pages"]["2"]
        self.assertEqual(page["script"], NEW)
        self.assertEqual((page["script_tts"], page["script_tts_src"]), ("", ""), "旧朗读稿作废")
        self.assertEqual(page["note"], "第二页讲义", "讲义不动")

    def test_other_pages_untouched(self):
        first = (self.course / "讲稿" / "page_001.md").read_text(encoding="utf-8")
        self.save()
        after = {p["index"]: p["script"] for p in self.report()["pages"]}
        self.assertEqual(after[1], first)
        self.assertEqual((self.course / "讲稿" / "page_001.md").read_text(encoding="utf-8"), first)
        self.assertEqual(self.report()["slides"], 3, "报告的其它字段保留")
        self.assertTrue(self.report()["calls"])

    def test_stale_speech_text_is_dropped(self):
        report = self.report()
        report["pages"][1]["script_tts"] = "旧朗读稿"
        report["pages"][1]["script_tts_src"] = prompts.fingerprint("第二页讲稿")
        report["pages"][1]["contract_issues"] = {"stage4_scripts": ["旧标记"], "stage1_notes": ["留着"]}
        (self.course / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        self.save()
        page = next(p for p in self.report()["pages"] if p["index"] == 2)
        self.assertEqual(page["script_tts"], "")
        self.assertEqual(page["contract_issues"], {"stage1_notes": ["留着"]})

    def test_restoring_a_script_brings_its_speech_text_back(self):
        """改了讲稿再改回来：那一版的朗读稿（算式已改成读法）跟着回来，不用重新花钱改写。"""
        original = next(p for p in self.report()["pages"] if p["index"] == 2)["script"]
        report = self.report()
        report["pages"][1].update(script=original, script_tts="二的平方等于四",
                                  script_tts_src=prompts.fingerprint(original))
        (self.course / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

        self.save()
        page = next(p for p in self.report()["pages"] if p["index"] == 2)
        self.assertEqual(page["script_tts"], "", "改过的讲稿不能念旧朗读稿")

        self.save(original)
        page = next(p for p in self.report()["pages"] if p["index"] == 2)
        self.assertEqual((page["script_tts"], page["script_tts_src"]),
                         ("二的平方等于四", prompts.fingerprint(original)))
        speech = json.loads((self.course / "讲稿" / "朗读稿.json").read_text(encoding="utf-8"))
        self.assertEqual(speech["2"]["text"], "二的平方等于四")
        cached = json.loads(self.cache.read_text(encoding="utf-8"))["pages"]["2"]
        self.assertEqual(cached["script_tts"], "二的平方等于四", "续跑也接着用")

    def test_audio_made_from_the_restored_script_is_not_stale(self):
        """讲稿改了又还原：音频本来就是按这一版合成的，不该再提示「音频需重新合成」。"""
        from lectio import tts

        original = next(p for p in self.report()["pages"] if p["index"] == 2)["script"]
        voice, rate = "zh-CN-XiaoxiaoNeural", "+0%"
        spoken = tts.apply_symbol_readings(tts.prepare_speech_text(original)).strip()
        (self.course / "audio" / "page_002.mp3").write_bytes(b"ID3second")
        (self.course / "audio" / "manifest.json").write_text(json.dumps({"items": {"2": {
            "seconds": 3.0, "voice": voice, "rate": rate, "cues": [],
            "hash": tts.content_hash(spoken, voice, rate)}}}), encoding="utf-8")

        _, edited = self.save()
        self.assertTrue(edited["hasAudio"])
        self.assertTrue(edited["audioStale"])
        self.assertIn("audio", edited["staleDownstream"])

        _, restored = self.save(original)
        self.assertTrue(restored["hasAudio"])
        self.assertFalse(restored["audioStale"])
        self.assertEqual(restored["staleDownstream"], [])

    def test_no_audio_is_not_stale(self):
        (self.course / "audio" / "page_002.mp3").unlink(missing_ok=True)
        _, data = self.save()
        self.assertFalse(data["hasAudio"])
        self.assertFalse(data["audioStale"])

    def test_history_and_restore(self):
        self.save("第一版讲稿内容。")
        self.save("第二版讲稿内容。")
        _, history = self.get_json("/api/courses/测试课/pages/2/script/history")
        self.assertGreaterEqual(len(history["revisions"]), 1)
        first = next(r["name"] for r in history["revisions"]
                     if "第一版" in (self.root / ".work" / "script-backup" / "测试课" / r["name"])
                     .read_text(encoding="utf-8"))
        code, data = self.post("/api/courses/测试课/pages/2/script", {"restore": first})
        self.assertEqual(code, 200, data)
        self.assertEqual((self.course / "讲稿" / "page_002.md").read_text(encoding="utf-8"),
                         "第一版讲稿内容。")

    def test_unchanged_makes_no_backup(self):
        self.save()
        _, before = self.get_json("/api/courses/测试课/pages/2/script/history")
        code, data = self.save()
        self.assertTrue(data["unchanged"])
        _, after = self.get_json("/api/courses/测试课/pages/2/script/history")
        self.assertEqual(len(after["revisions"]), len(before["revisions"]))

    def test_bad_requests(self):
        self.assertEqual(self.save("   ")[0], 400)
        self.assertEqual(self.post("/api/courses/测试课/pages/2/script", {})[0], 400)
        self.assertEqual(self.save(page=99)[0], 404)
        self.assertEqual(self.post("/api/courses/测试课/pages/2/script",
                                   {"restore": "../../report.json"})[0], 404)
        self.assertEqual(self.post("/api/courses/没有这门课/pages/2/script", {"text": "x"})[0], 404)

    def test_refused_while_a_job_is_running(self):
        running = [{"status": "running", "courseId": "测试课"}]
        with mock.patch.object(server.runner, "list", return_value=running):
            code, data = self.save()
        self.assertEqual(code, 409)
        self.assertIn("任务", data["message"])
        self.assertNotEqual((self.course / "讲稿" / "page_002.md").read_text(encoding="utf-8")
                            if (self.course / "讲稿" / "page_002.md").exists() else "", NEW)

    def test_file_edited_by_hand_wins_over_report(self):
        (self.course / "讲稿" / "page_001.md").write_text("老师直接改了文件。", encoding="utf-8")
        self.save()
        page = next(p for p in self.report()["pages"] if p["index"] == 1)
        self.assertEqual(page["script"], "老师直接改了文件。")


class TestReviewState(ts.ServerTestCase):
    def post(self, body):
        response = self.client.post("/api/courses/测试课/review", json=body)
        return response.status_code, json.loads(response.data.decode("utf-8"))

    def course(self):
        return self.get_json("/api/courses")[1]["courses"][0]

    def test_flags_have_stable_ids(self):
        first, second = self.course()["reviewFlags"], self.course()["reviewFlags"]
        self.assertEqual([f["id"] for f in first], [f["id"] for f in second])
        self.assertEqual(len({f["id"] for f in first}), len(first))

    def test_resolve_and_undo(self):
        flags = self.course()["reviewFlags"]
        target = flags[0]
        code, data = self.post({"id": target["id"], "resolved": True})
        self.assertEqual((code, data["open"], data["resolved"]), (200, len(flags) - 1, 1))

        course = self.course()
        self.assertNotIn(target["id"], [f["id"] for f in course["reviewFlags"]])
        self.assertEqual(course["reviewResolved"][0]["id"], target["id"])
        self.assertTrue(course["reviewResolved"][0]["resolvedAt"])
        _, page = self.get_json(f"/api/courses/测试课/pages/{target['page']}")
        self.assertNotIn(target["id"], [r["id"] for r in page["review"] or []])

        self.post({"id": target["id"], "resolved": False})
        self.assertEqual(len(self.course()["reviewFlags"]), len(flags))
        self.assertEqual(self.course()["reviewResolved"], [])

    def test_resolved_page_leaves_review_pages(self):
        for flag in self.course()["reviewFlags"]:
            self.post({"id": flag["id"]})
        course = self.course()
        self.assertEqual((course["reviewFlags"], course["reviewPages"]), ([], []))

    def test_changed_content_comes_back(self):
        """重新生成后内容变了，就是一条新的待复核。"""
        flag = self.course()["reviewFlags"][0]
        self.post({"id": flag["id"]})
        path = self.out_root / "测试课" / "待复核清单.md"
        path.write_text(path.read_text(encoding="utf-8").replace("页面上没有的概念", "另一个新编的概念"),
                        encoding="utf-8")
        self.assertEqual(len(self.course()["reviewFlags"]), 2)

    def test_unknown_id(self):
        self.assertEqual(self.post({"id": "nope"})[0], 404)


class TestNotesSyncScript(ts.ServerTestCase):
    """保存讲义时顺带按新讲义重写这一页讲稿。"""

    def setUp(self):
        super().setUp()
        self.course = self.out_root / "测试课"
        self.cache = self.root / ".work" / "ch9" / "state.json"
        self.cache.write_text(json.dumps({
            "version": 1, "title": "测试课",
            "pages": {"2": {"note_final": "旧讲义", "script": "第二页讲稿"}}}, ensure_ascii=False),
            encoding="utf-8")
        self.fake = tpi.FakeClient()
        self.fake.spent_cny = 0.0012
        self.sent = []
        original = self.fake.chat_text

        def spy(model, prompt, **kw):
            self.sent.append(prompt)
            return original(model, prompt, **kw)
        self.fake.chat_text = spy
        resolved = providers.Resolved(api_key="k", text_model="t-model", thinking="off")
        patcher = mock.patch.object(server, "_sync_client", return_value=(self.fake, resolved))
        patcher.start()
        self.addCleanup(patcher.stop)

    def save(self, text="新的讲义内容，讲清楚二进制。", sync=True, page=2):
        response = self.client.post(f"/api/courses/测试课/pages/{page}/notes",
                                    json={"text": text, "syncScript": sync})
        return response.status_code, json.loads(response.data.decode("utf-8"))

    def page(self, index=2):
        report = json.loads((self.course / "report.json").read_text(encoding="utf-8"))
        return next(p for p in report["pages"] if p["index"] == index)

    def test_notes_edit_reaches_report_and_cache(self):
        code, data = self.save(sync=False)
        self.assertEqual(code, 200, data)
        self.assertNotIn("scriptSync", data)
        self.assertEqual(self.page()["note_final"], "新的讲义内容，讲清楚二进制。")
        cached = json.loads(self.cache.read_text(encoding="utf-8"))["pages"]["2"]
        self.assertEqual(cached["note_final"], "新的讲义内容，讲清楚二进制。")
        self.assertEqual(self.fake.calls, [], "不勾同步就不调模型")

    def test_sync_rewrites_only_this_page(self):
        first = (self.course / "讲稿" / "page_001.md").read_text(encoding="utf-8")
        code, data = self.save()
        self.assertEqual(code, 200, data)
        sync = data["scriptSync"]
        self.assertTrue(sync["synced"], sync)
        self.assertEqual(sync["costCny"], 0.0012)

        kinds = tpi.kinds(self.fake)
        self.assertTrue(kinds and set(kinds) <= {"script", "script_compress", "script_expand"}, kinds)
        self.assertIn("新的讲义内容", self.sent[0])
        script = (self.course / "讲稿" / "page_002.md").read_text(encoding="utf-8")
        self.assertIn("首先要讲清楚数字媒体这个概念", script)
        self.assertEqual(self.page()["script"], script)
        self.assertEqual((self.course / "讲稿" / "page_001.md").read_text(encoding="utf-8"), first)
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8"))["pages"]["2"]["script"], script)

        _, history = self.get_json("/api/courses/测试课/pages/2/script/history")
        self.assertEqual(len(history["revisions"]), 1, "旧讲稿先备份")

    def test_no_provider_keeps_notes_and_says_why(self):
        with mock.patch.object(server, "_sync_client", return_value=(None, None)):
            code, data = self.save()
        self.assertEqual(code, 200)
        self.assertEqual(data["scriptSync"]["synced"], False)
        self.assertIn("服务商", data["scriptSync"]["reason"])
        self.assertEqual(self.page()["note_final"], "新的讲义内容，讲清楚二进制。")
        self.assertEqual(self.page()["script"], "第二页讲稿")

    def test_model_failure_keeps_old_script(self):
        def boom(*a, **k):
            raise RuntimeError("HTTP 429 限流")
        self.fake.chat_text = boom
        _, data = self.save()
        self.assertFalse(data["scriptSync"]["synced"])
        self.assertEqual(self.page()["script"], "第二页讲稿")

    def test_page_without_script_is_not_synced(self):
        _, data = self.save(page=3)
        self.assertFalse(data["scriptSync"]["synced"])
        self.assertEqual(self.fake.calls, [])

    def test_unchanged_notes_do_not_call_the_model(self):
        self.save()
        calls = len(self.fake.calls)
        _, data = self.save()
        self.assertTrue(data["unchanged"])
        self.assertEqual(len(self.fake.calls), calls)


class TestExport(ts.ServerTestCase):
    def fetch(self, kind="notes", fmt="docx"):
        return self.client.get(f"/api/courses/测试课/export/{kind}?format={fmt}")

    def test_docx_opens_and_holds_the_notes(self):
        notes = self.out_root / "测试课" / "notes"
        (notes / "page_001.md").write_text(
            "# 小节标题\n\n正文 <第一段> & 符号\n- 要点一\n> AI 补充：一句话\n", encoding="utf-8")
        response = self.fetch()
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        archive = zipfile.ZipFile(io.BytesIO(response.data))
        self.assertIsNone(archive.testzip())
        self.assertLessEqual({"[Content_Types].xml", "_rels/.rels", "word/document.xml",
                              "word/styles.xml"}, set(archive.namelist()))
        for name in ("word/document.xml", "word/styles.xml", "[Content_Types].xml"):
            minidom.parseString(archive.read(name))            # 必须是合法 XML，否则 Word 打不开
        text = archive.read("word/document.xml").decode("utf-8")
        for needle in ("测试课 讲义", "第 1 页", "小节标题", "正文 &lt;第一段&gt; &amp; 符号",
                       "• 要点一", "AI 补充：一句话"):
            self.assertIn(needle, text)
        self.assertNotIn("# 小节标题", text)

    def test_markdown(self):
        text = self.fetch(fmt="md").data.decode("utf-8")
        self.assertTrue(text.startswith("# 测试课 讲义"))
        self.assertIn("## 第 1 页", text)

    def test_script_export_has_no_pause_marks(self):
        (self.out_root / "测试课" / "讲稿" / "page_001.md").write_text(
            "先说结论。[停顿]再展开。", encoding="utf-8")
        text = self.fetch("script", "md").data.decode("utf-8")
        self.assertIn("先说结论。", text)
        self.assertNotIn("[停顿]", text)

    def test_bad_requests(self):
        self.assertEqual(self.fetch("video").status_code, 400)
        self.assertEqual(self.fetch(fmt="pdf").status_code, 400)
        self.assertEqual(self.client.get("/api/courses/没有/export/notes").status_code, 404)

    def test_control_chars_do_not_break_the_file(self):
        (self.out_root / "测试课" / "notes" / "page_001.md").write_text("正文\x0b带控制符", encoding="utf-8")
        archive = zipfile.ZipFile(io.BytesIO(self.fetch().data))
        minidom.parseString(archive.read("word/document.xml"))


class TestQualityFilter(unittest.TestCase):
    def slide(self, **kw):
        base = dict(index=1, raw_text="数据视听技术\n1.1.4数字媒体的关键技术\n磁存储和光存储是两条路线",
                    note="磁存储和光存储是两条主要路线。机械硬盘容量大、成本低。",
                    note_final="在明确了压缩技术之后，进一步来看存储。磁存储和光存储是两条主要路线。机械硬盘容量大、成本低。")
        base.update(kw)
        return Slide(**base)

    def run_filter(self, slide, *issues):
        kept, dropped = quality.filter_issues(slide, [
            quality.Issue(page=1, kind=k, note_excerpt=n, source_excerpt=s) for k, n, s in issues])
        return [(i.kind, i.note_excerpt) for i in kept], dropped

    def test_transition_added_by_coherence_is_dropped(self):
        kept, dropped = self.run_filter(self.slide(), ("编造", "在明确了压缩技术之后，进一步来看存储。", "无"))
        self.assertEqual((kept, dropped), ([], {quality.DROP_TRANSITION: 1}))

    def test_real_fabrication_is_kept(self):
        kept, dropped = self.run_filter(self.slide(), ("编造", "机械硬盘容量大、成本低。", ""))
        self.assertEqual(len(kept), 1)
        self.assertEqual(dropped, {})

    def test_without_coherence_nothing_is_assumed(self):
        kept, _ = self.run_filter(self.slide(note_final=""), ("编造", "凭空多出来的一句话。", ""))
        self.assertEqual(len(kept), 1)

    def test_headings_are_not_omissions(self):
        kept, dropped = self.run_filter(
            self.slide(), ("遗漏", "无", "1.1.4数字媒体的关键技术"), ("遗漏", "", "数据视听技术"),
            ("遗漏", "无", "磁存储和光存储是两条路线"))
        self.assertEqual(dropped, {quality.DROP_HEADING: 2})
        self.assertEqual(len(kept), 1)

    def test_vision_pages_cannot_be_judged_for_fabrication(self):
        kept, dropped = self.run_filter(
            self.slide(used_vision=True), ("编造", "机械硬盘容量大、成本低。", ""),
            ("不一致", "容量 2TB", "容量 1TB"))
        self.assertEqual(dropped, {quality.DROP_VISION: 1})
        self.assertEqual([k for k, _ in kept], ["不一致"])

    def test_scarce_vision_page_filters_false_image_mismatches_only(self):
        scarce = self.slide(raw_text="二进制的产生\nB", used_vision=True)
        kept, dropped = self.run_filter(
            scarce,
            ("不一致", "从第一行到第七行", "B"),
            ("不一致", "先看 B 语言代码再看 C 语言代码", "C JAVA PYTHON B"),
            ("不一致", "表格列出六列信息：版本、操作系统、说明、MD5校验值、文件大小和GPG签名", "选择可执行的安装程序"),
            ("不一致", "阴记为六，阳记为九", "二进制的产生"),
            ("不一致", "调用库中函数的格式是先写库名再写函数名", "使用库中函数的格式如下："),
            ("不一致", "容量 2TB", "容量 1TB"),
            ("不一致", "约一到五分之一", "其他高级语言的1/5~1/10"),
        )
        self.assertEqual(dropped, {quality.DROP_VISION: 5})
        self.assertEqual([k for k, _ in kept], ["不一致", "不一致"])

    def test_truncated_source(self):
        kept, dropped = self.run_filter(self.slide(), ("不一致", "WPS Office", "WPS Offic"),
                                        ("不一致", "44.1kHz", "48kHz"))
        self.assertEqual(dropped, {quality.DROP_TRUNCATED: 1})
        self.assertEqual(len(kept), 1)

    def test_report_counts_what_was_filtered(self):
        client = tpi.FakeClient(quality_answer="遗漏 | 无 | 数据视听技术\n编造 | 机械硬盘容量大、成本低。 | 无")
        report = quality.run_quality_check([self.slide()], client, RunConfig(api_key="k", workers=1),
                                           verbose=False)
        self.assertEqual(len(report.issues), 1)
        self.assertEqual(report.to_dict()["filtered"], {quality.DROP_HEADING: 1})


class TestDeleteCourse(ts.ServerTestCase):
    def delete(self, course="测试课"):
        response = self.client.post(f"/api/courses/{course}/delete", json={})
        return response.status_code, json.loads(response.data.decode("utf-8"))

    def test_moves_to_trash_and_leaves_the_list(self):
        code, data = self.delete()
        self.assertEqual(code, 200, data)
        self.assertFalse((self.out_root / "测试课").exists())
        moved = Path(data["movedTo"])
        self.assertEqual(moved.parent, self.root / ".work" / "trash")
        self.assertTrue((moved / "report.json").exists(), "不是直接删，文件还在")
        self.assertEqual(self.get_json("/api/courses")[1]["courses"], [])
        self.assertTrue((self.root / ".work" / "ch9" / "png" / "Slide001.png").exists(), "渲染图和缓存不动")

    def test_refused_while_running(self):
        with mock.patch.object(server.runner, "list",
                               return_value=[{"status": "running", "courseId": "测试课"}]):
            self.assertEqual(self.delete()[0], 409)
        self.assertTrue((self.out_root / "测试课").exists())

    def test_cannot_escape_output(self):
        (self.root / "别的目录").mkdir()
        self.assertEqual(self.delete("../别的目录")[0], 404)
        self.assertEqual(self.delete("没有这门课")[0], 404)
        self.assertTrue((self.root / "别的目录").exists())


if __name__ == "__main__":
    unittest.main()


class TestMoreQualityFilters(unittest.TestCase):
    """待复核里的三类噪音：数字读法、括号缩写、标点虚词。"""

    def _kept(self, note, src):
        from lectio.models import Slide
        from lectio.quality import Issue, filter_issues
        slide = Slide(index=1, raw_text=src, note=note, note_final=note)
        kept, dropped = filter_issues(slide, [Issue(page=1, kind="不一致", note_excerpt=note, source_excerpt=src)])
        return len(kept), dropped

    def test_number_read_aloud(self):
        self.assertEqual(self._kept("数据大小是三十一兆字节", "31MB")[0], 0)
        self.assertEqual(self._kept("得到三万一千七百五十二千字节", "44100×16×2×3×60/8=31752(KB)")[0], 0)

    def test_wrong_number_is_kept(self):
        self.assertEqual(self._kept("数据大小是三十二兆字节", "31MB")[0], 1)

    def test_abbreviation_and_particle(self):
        n, dropped = self._kept("虚拟现实、增强现实和混合现实等技术发展突飞猛进",
                                "虚拟现实（VR）、增强现实（AR）和混合现实（MR）等技术的发展突飞猛进")
        self.assertEqual(n, 0)
        self.assertEqual(self._kept("具有高效读写速度的非易失性存储器", "具有高效读/写速度的非易失性存储器")[0], 0)
        # 兼容部首字（如 PPT 抽出的康熙部首 `⽤` U+2F64 vs `用` U+7528）与冒号差异不算不一致
        self.assertEqual(
            self._kept("变量A 计算机变量B的CPU占用率为变量C%", "变量A：计算机变量B的CPU占\u2f64率为变量C%")[0],
            0,
        )

    def test_real_difference_is_kept(self):
        self.assertEqual(self._kept("二者没有严格区分，在技术侧重点上存在差异", "二者没有严格的定义区分")[0], 1)


class TestWrittenCues(unittest.TestCase):
    def test_shows_script_wording(self):
        from lectio.tts import written_cues
        cues = [{"start": 0, "end": 2, "text": "一共一零二四个字节。"}, {"start": 2, "end": 4, "text": "再看下一页。"}]
        out = written_cues(cues, "一共一零二四个字节。再看下一页。", "一共1024个字节。再看下一页。")
        self.assertEqual(out[0]["text"], "一共1024个字节。")
        self.assertEqual(out[0]["spoken"], "一共一零二四个字节。")
        self.assertEqual(out[1], cues[1])

    def test_keeps_cues_when_sentences_differ(self):
        from lectio.tts import written_cues
        cues = [{"start": 0, "end": 2, "text": "甲。乙。"}]
        self.assertEqual(written_cues(cues, "甲。乙。", "甲乙。"), cues)

    def test_one_cue_spans_two_sentences(self):
        from lectio.tts import written_cues
        cues = [{"start": 0, "end": 2, "text": "一加一等于二。对吧？"}]
        out = written_cues(cues, "一加一等于二。对吧？", "1+1=2。对吧？")
        self.assertEqual(out[0]["text"], "1+1=2。对吧？")


class TestOneJobPerCourse(ts.ServerTestCase):
    def test_second_job_on_busy_course_is_rejected(self):
        from unittest import mock
        with mock.patch.object(server, "_course_busy", return_value=True), \
                mock.patch.object(server.runner, "start") as start:
            response = self.client.post("/api/jobs", json={"kind": "tts", "courseId": "测试课"})
        self.assertEqual(response.status_code, 409)
        start.assert_not_called()
