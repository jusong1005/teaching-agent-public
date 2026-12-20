"""本机 API（桌面端 sidecar）的单元测试。

不联网、不起真端口、不依赖真实产物：临时目录里造一份最小的 `output/<课>/`，
用 Flask 自带的测试客户端打请求。

重点盯**这次真踩过的坑**（改好了但容易再犯）：

1. `report.json` 的 `slides` 是**页数**（int），逐页列表在 `pages` —— 别对它 len()
2. `report.total_seconds` 是**跑流水线花的时间**，不是视频时长；视频时长看 `pacing.total_seconds`
3. 每页预算两处字段名不同：`report.pages[].char_budget` / `pacing.pages[].budget`
4. 字幕 `cues.json` 的形状是 `{count, pages, items:[...]}`
5. `待复核清单.md` 要解析成结构化的 page/kind/detail
6. `/files` 只许三个根，且拒绝 `..` 越界
7. detail 里的逐页数组叫 `pageRows`，不能把 summary 的 `pages`（页数）覆盖掉

运行：
    cd 代码
    python -m unittest discover -s backend/tests -t backend/tests -v
    # 或只跑这一个：
    python -m backend.tests.test_server -v
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
_SRC = _BACKEND / "src"
for _p in (_SRC, _BACKEND.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

try:
    import flask  # noqa: F401

    HAS_FLASK = True
except ImportError:  # 没装 Flask 的机器上，这个文件整体跳过（其余 300 个测试照跑）
    HAS_FLASK = False

if HAS_FLASK:
    _spec = importlib.util.spec_from_file_location("ta_server", _BACKEND / "server.py")
    assert _spec and _spec.loader
    server = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(server)

from lectio import ppt as server_ppt  # noqa: E402  引擎探测的依赖检查在这里


# ================================================================ 造一份假产物

FAKE_REVIEW = """# 测试课 · 待复核清单

> 由质量自检（提示词 P7）自动生成。

## 问题分布

- **编造**（1 条）
- **遗漏**（1 条）

---

## 逐页明细

### 第 2 页

- **编造**
  - 讲义：这里多讲了一个页面上没有的概念。
- **遗漏**
  - 讲义：无
  - PPT 原文：1.1.3 数字媒体的发展
"""


def build_fake_output(root: Path) -> Path:
    """在 root/output/测试课/ 下造一份最小但形状真实的产物。返回 output 根。"""
    out_root = root / "output"
    course = out_root / "测试课"
    (course / "notes").mkdir(parents=True)
    (course / "讲稿").mkdir(parents=True)
    (course / "audio").mkdir(parents=True)
    (course / "clips").mkdir(parents=True)
    (course / "subtitle").mkdir(parents=True)
    # 渲染图放在 .work 下（report.json 的 image_path 真实就是指向那里的）
    image_dir = root / ".work" / "ch9" / "png"
    image_dir.mkdir(parents=True)
    (image_dir / "Slide001.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")

    report = {
        "title": "测试课",
        "slides": 3,                     # ← 是**页数**，不是列表
        "used_vision": 1,                # ← 也是数量
        "total_seconds": 0.1,            # ← 处理耗时，不是视频时长
        "seconds_per_slide": 0.03,
        "cached_pages": 0,
        "prompt_tokens": 1000,
        "completion_tokens": 500,
        "reasoning_tokens": 0,
        "failed": [],
        "calls": [
            {"model": "qwen3-vl-plus", "ok": True, "seconds": 1.0, "prompt_tokens": 600,
             "completion_tokens": 200, "reasoning_tokens": None, "error": ""},
            {"model": "deepseek-chat", "ok": True, "seconds": 0.5, "prompt_tokens": 400,
             "completion_tokens": 300, "reasoning_tokens": None, "error": ""},
        ],
        "pages": [
            {
                "index": 1, "raw_text": "封面文字", "image_path": str(image_dir / "Slide001.png"),
                "note": "第一页讲义", "topic": "封面", "note_final": "第一页讲义（终）",
                "script": "第一页讲稿", "script_clean": "第一页讲稿（干净）", "section": "未编号",
                "char_budget": 111, "compressed": False, "used_vision": True, "error": "",
                "seconds": 12.0, "text_len": 120,
            },
            {
                "index": 2, "raw_text": "正文文字", "image_path": "",
                "note": "第二页讲义", "topic": "正文", "note_final": "第二页讲义（终）",
                "script": "第二页讲稿", "script_clean": "第二页讲稿（干净）", "section": "1.1",
                "char_budget": 222, "compressed": True, "used_vision": False, "error": "",
                "seconds": 24.0, "text_len": 240,
            },
            {
                "index": 3, "raw_text": "", "image_path": "",
                "note": "", "topic": "", "note_final": "", "script": "", "script_clean": "",
                "section": "1.1", "char_budget": 333, "compressed": False, "used_vision": False,
                "error": "视觉复核未通过", "seconds": 0.0, "text_len": 0,
            },
        ],
    }
    (course / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    pacing = {
        "target_minutes_per_section": 10.0,
        "chapter_minutes": 90.0,
        "effective_section_minutes": 5.0,
        "section_limit_binding": True,
        "chars_per_min": 243.0,
        "section_level": 3,
        "total_chars": 360,
        "total_seconds": 300.0,          # ← 视频时长看这个
        "total_time": "5:00",
        "chapter_over": False,
        "over_page_count": 1,
        "under_page_count": 1,
        "over_pages": [2],
        "under_pages": [3],
        "over_sections": ["1.1"],
        "sections": [
            {"section": "未编号", "pages": [1], "page_count": 1, "chars": 120, "budget": 111,
             "seconds": 100.0, "time": "1:40", "target_minutes": 2.0, "over": False, "under": False},
            {"section": "1.1", "pages": [2, 3], "page_count": 2, "chars": 240, "budget": 555,
             "seconds": 200.0, "time": "3:20", "target_minutes": 5.0, "over": False, "under": True},
        ],
        "pages": [
            {"page": 1, "section": "未编号", "chars": 120, "budget": 111, "pauses": 1,
             "seconds": 100.0, "time": "1:40", "over": False, "severe": False},
            {"page": 2, "section": "1.1", "chars": 240, "budget": 222, "pauses": 0,
             "seconds": 150.0, "time": "2:30", "over": True, "severe": True},
            {"page": 3, "section": "1.1", "chars": 0, "budget": 333, "pauses": 0,
             "seconds": 50.0, "time": "0:50", "over": False, "severe": False, "under": True},
        ],
    }
    (course / "pacing.json").write_text(json.dumps(pacing, ensure_ascii=False), encoding="utf-8")

    (course / "notes" / "page_001.md").write_text("真实讲义文件第一页", encoding="utf-8")
    (course / "讲稿" / "page_001.md").write_text("真实讲稿文件第一页", encoding="utf-8")
    (course / "notes.md").write_text("# 测试课 讲义", encoding="utf-8")
    (course / "audio" / "page_001.mp3").write_bytes(b"ID3fake-mp3")
    (course / "clips" / "clip_001.mp4").write_bytes(b"fake-mp4")
    (course / "video.mp4").write_bytes(b"x" * 2048)
    (course / "subtitle" / "cues.json").write_text(
        json.dumps(
            {"count": 2, "pages": 2, "items": [
                {"page": 1, "start": 0.1, "end": 3.4, "text": "第一句"},
                {"page": 1, "start": 3.4, "end": 6.5, "text": "第二句"},
                {"page": 2, "start": 0.0, "end": 2.0, "text": "第三句"},
            ]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (course / "待复核清单.md").write_text(FAKE_REVIEW, encoding="utf-8")
    return out_root


# ================================================================ 测试基类


@unittest.skipUnless(HAS_FLASK, "没装 Flask（pip install -e '.[server]'）")
class ServerTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out_root = build_fake_output(self.root)

        self._patches = [
            mock.patch.object(server.paths, "REPO_ROOT", self.root),
            mock.patch.object(server.paths, "DEFAULT_OUT_DIR", self.out_root),
            mock.patch.object(server.paths, "DEFAULT_WORK_DIR", self.root / ".work"),
            mock.patch.object(server.paths, "DATA_DIR", self.root / "data"),
            mock.patch.object(server.paths, "STATE_DIR", self.root / ".state"),
            mock.patch.object(server.paths, "COURSEWARE_ZIP", self.root / "data" / "ppt.zip"),
            # 引擎/依赖探测不打真实的注册表与 import
            mock.patch.object(server, "_powerpoint_version", return_value="16.0"),
            mock.patch.object(server, "_soffice_path", return_value=None),
            mock.patch.object(server, "_wps_info", return_value=None),
            mock.patch.object(server_ppt, "has_pywin32", return_value=True),
            mock.patch.dict("os.environ", {"LECTIO_RENDERER": ""}),
            mock.patch.object(server, "find_ffmpeg", return_value="ffmpeg-fake"),
            # 导入目录与「课程 → 源文件」记录：模块导入时就算好了路径，要重指到临时目录，
            # 否则删课测试会去动真实的 data/imported 与 .work/job-sources.json
            mock.patch.object(server, "IMPORT_DIR", self.root / "data" / "imported"),
            mock.patch.object(sys.modules["jobs"], "SOURCES_FILE", self.root / ".work" / "job-sources.json"),
        ]
        for patch in self._patches:
            patch.start()
            self.addCleanup(patch.stop)

        server.app.config.update(TESTING=True)
        self.client = server.app.test_client()

    def tearDown(self):
        self._tmp.cleanup()

    def get_json(self, url: str):
        response = self.client.get(url)
        return response.status_code, json.loads(response.data.decode("utf-8"))


# ================================================================ 课程库


class TestCourses(ServerTestCase):
    def test_counts_pages_from_pages_list_not_slides_int(self):
        """`slides` 是数量；页数应当等于逐页列表的长度。"""
        status, data = self.get_json("/api/courses")
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["courses"][0]["pages"], 3)

    def test_duration_comes_from_pacing_not_processing_time(self):
        """视频时长取 pacing.total_seconds；处理耗时单独放在 processingSeconds。"""
        _, data = self.get_json("/api/courses")
        course = data["courses"][0]
        self.assertEqual(course["seconds"], 300.0)
        self.assertEqual(course["time"], "5:00")
        self.assertEqual(course["processingSeconds"], 0.1)

    def test_counts_and_artifacts(self):
        _, data = self.get_json("/api/courses")
        course = data["courses"][0]
        self.assertEqual(course["overPages"], 1)
        self.assertEqual(course["underPages"], 1)
        self.assertEqual(course["overSections"], ["1.1"])
        self.assertEqual(course["usedVision"], 1)
        self.assertEqual(course["failedPages"], 1)  # 第 3 页 error 非空
        arts = course["artifacts"]
        self.assertEqual(arts["notesDir"], 1)
        self.assertEqual(arts["audio"], 1)
        self.assertEqual(arts["clips"], 1)
        self.assertEqual(arts["subtitles"], 0)  # 没有 page_*.json，只有 cues.json
        self.assertTrue(arts["video"])
        self.assertEqual(arts["videoMb"], 0.0)  # 2 KB → 0.0 MB

    def test_cost_estimate_uses_model_price_table(self):
        _, data = self.get_json("/api/courses")
        cost = data["courses"][0]["cost"]
        # 600in/200out @qwen3-vl-plus(1.6/6.4) + 400in/300out @deepseek-chat(0.7/2.1)
        expected = 600 / 1e6 * 1.6 + 200 / 1e6 * 6.4 + 400 / 1e6 * 0.7 + 300 / 1e6 * 2.1
        self.assertAlmostEqual(cost["cny"], round(expected, 4), places=4)
        self.assertTrue(cost["estimated"])
        self.assertIn("qwen3-vl-plus", cost["byModel"])

    def test_review_flags_parsed(self):
        _, data = self.get_json("/api/courses")
        flags = data["courses"][0]["reviewFlags"]
        self.assertEqual(len(flags), 2)
        self.assertEqual(flags[0]["page"], 2)
        self.assertEqual(flags[0]["kind"], "编造")
        self.assertIn("页面上没有的概念", flags[0]["detail"])
        self.assertEqual(flags[1]["kind"], "遗漏")
        self.assertEqual(data["courses"][0]["reviewPages"], [2])

    def test_contract_issues_join_review_flags(self):
        """重写后仍不合输出规则的页（report.json 的 contract_issues）也进待复核。"""
        path = self.out_root / "测试课" / "report.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        report["pages"][0]["contract_issues"] = {
            "stage4_scripts": ["出现了指着页面说话的词：这一页。"],
            "stage3_coherence": ["出现了课堂套话：大家好"]}
        path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

        _, data = self.get_json("/api/courses")
        course = data["courses"][0]
        first = int(report["pages"][0]["index"])
        mine = [f for f in course["reviewFlags"] if f["kind"] == "措辞"]
        self.assertEqual(len(mine), 2)
        self.assertEqual({f["page"] for f in mine}, {first})
        self.assertTrue(any(f["detail"].startswith("讲稿：") and "这一页" in f["detail"] for f in mine))
        self.assertIn(first, course["reviewPages"])
        self.assertEqual(len(course["reviewFlags"]), 4, "质量自检的两条还在")

        _, page = self.get_json(f"/api/courses/测试课/pages/{first}")
        self.assertEqual([r["kind"] for r in page["review"]].count("措辞"), 2)

    def test_script_check_and_pause_overflow_excluded_from_review_flags(self):
        """已自动处理的成稿检查（script_check）和停顿标记超限不进入待复核列表。"""
        path = self.out_root / "测试课" / "report.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        report["pages"][0]["contract_issues"] = {
            "script_check": ["删去 2 句：凑字数：示例句", "整页重写过，原稿 5 句有问题：凑字数：示例句"],
            "stage4_scripts": ["停顿标记有 3 个，最多 2 个", "出现了指着页面说话的词：这一页。"],
        }
        path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

        _, data = self.get_json("/api/courses")
        mine = [f for f in data["courses"][0]["reviewFlags"] if f["kind"] == "措辞"]
        self.assertEqual(len(mine), 1)
        self.assertIn("这一页", mine[0]["detail"])

    def test_missing_course_is_404_json(self):
        status, data = self.get_json("/api/courses/不存在的课")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "not_found")


class TestCourseDetail(ServerTestCase):
    def test_page_rows_not_confused_with_page_count(self):
        _, data = self.get_json("/api/courses/测试课")
        self.assertEqual(data["pages"], 3)          # 页数
        self.assertEqual(len(data["pageRows"]), 3)  # 逐页数组
        self.assertEqual(data["sections"][0]["section"], "未编号")
        self.assertNotEqual(data["sections"][0].get("label"), "未编号")
        self.assertIn("pageKind", data["pageRows"][0])
        self.assertIn("pageKindLabel", data["pageRows"][0])

    def test_budget_read_from_both_field_names(self):
        """第 2 页两边都有值（pacing.budget 优先）；第 1 页只有 report.char_budget 时也要读到。"""
        _, data = self.get_json("/api/courses/测试课")
        rows = {row["index"]: row for row in data["pageRows"]}
        self.assertEqual(rows[1]["budget"], 111)  # 仅 report.char_budget
        self.assertEqual(rows[2]["budget"], 222)  # pacing.budget
        self.assertTrue(rows[2]["over"] and rows[2]["severe"])
        self.assertTrue(rows[3]["under"])
        self.assertEqual(rows[3]["error"], "视觉复核未通过")

    def test_chars_and_seconds_from_pacing(self):
        _, data = self.get_json("/api/courses/测试课")
        rows = {row["index"]: row for row in data["pageRows"]}
        self.assertEqual(rows[1]["chars"], 120)
        self.assertEqual(rows[1]["seconds"], 100.0)

    def test_page_row_flags_assets(self):
        _, data = self.get_json("/api/courses/测试课")
        rows = {row["index"]: row for row in data["pageRows"]}
        self.assertTrue(rows[1]["hasImage"])
        self.assertEqual(rows[1]["imageUrl"], "/files/work/ch9/png/Slide001.png")
        self.assertEqual(rows[1]["audioUrl"], "/files/out/测试课/audio/page_001.mp3")
        self.assertTrue(rows[1]["hasClip"])
        self.assertEqual(rows[1]["subtitles"], 2)
        # 待复核清单里只写了第 2 页，第 1 页不该被安上复核项；
        # 第 2 页有两条（编造 + 遗漏），**两条都要在**——早期版本用字典覆盖掉了一条
        self.assertIsNone(rows[1]["review"])
        kinds = [r["kind"] for r in rows[2]["review"]]
        self.assertEqual(kinds, ["编造", "遗漏"])
        self.assertIn("页面上没有的概念", rows[2]["review"][0]["detail"])


class TestPageDetail(ServerTestCase):
    def test_full_page_payload(self):
        status, data = self.get_json("/api/courses/测试课/pages/1")
        self.assertEqual(status, 200)
        self.assertEqual(data["rawText"], "封面文字")
        self.assertEqual(data["noteFile"], "真实讲义文件第一页")
        self.assertEqual(data["speechFile"], "真实讲稿文件第一页")
        self.assertEqual(data["imageUrl"], "/files/work/ch9/png/Slide001.png")
        self.assertEqual(data["clipUrl"], "/files/out/测试课/clips/clip_001.mp4")
        self.assertEqual(data["budget"], 111)

    def test_cues_from_items_shape(self):
        """cues.json 是 {count, pages, items:[...]}，不是按页分组的字典。"""
        _, data = self.get_json("/api/courses/测试课/pages/1")
        self.assertEqual(len(data["cues"]), 2)
        self.assertEqual(data["cues"][0]["text"], "第一句")

    def test_page_without_files_still_answers(self):
        """第 2 页没有 notes/ 与讲稿/ 文件，但 report 里有内容——不能 500。"""
        status, data = self.get_json("/api/courses/测试课/pages/2")
        self.assertEqual(status, 200)
        self.assertEqual(data["noteFile"], "")
        self.assertEqual(data["note"], "第二页讲义")

    def test_missing_page_is_404(self):
        status, data = self.get_json("/api/courses/测试课/pages/99")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "not_found")


class TestFiles(ServerTestCase):
    def test_serves_from_all_three_roots(self):
        for url in (
            "/files/out/测试课/audio/page_001.mp3",
            "/files/work/ch9/png/Slide001.png",
        ):
            response = self.client.get(url)
            with response:  # send_file 会打开句柄，测试里要显式关掉
                self.assertEqual(response.status_code, 200, url)
                self.assertTrue(response.data)

    def test_data_root_scope(self):
        target = self.root / "data" / "勘察" / "Slide001.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"png")
        response = self.client.get("/files/data/勘察/Slide001.png")
        with response:
            self.assertEqual(response.status_code, 200)

    def test_rejects_unknown_scope(self):
        self.assertEqual(self.client.get("/files/bogus/x.png").status_code, 404)

    def test_rejects_traversal(self):
        """跳出产物根的路径一律不许（Werkzeug 规范化后可能直接 404）。"""
        response = self.client.get("/files/out/../../../Windows/win.ini")
        with response:
            self.assertIn(response.status_code, (403, 404))


class TestHealthAndSource(ServerTestCase):
    def test_health_shape_for_desktop_shell(self):
        status, data = self.get_json("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["service"], server.SERVICE)
        self.assertEqual(data["version"], server.__version__)
        self.assertIsInstance(data["pid"], int)
        self.assertEqual(data["courseCount"], 1)
        self.assertEqual(data["roots"]["output"], str(self.out_root))
        engines = {e["id"]: e for e in data["engines"]}
        self.assertTrue(engines["powerpoint"]["available"])
        self.assertFalse(engines["libreoffice"]["available"])
        self.assertIn("未安装 LibreOffice", engines["libreoffice"]["reason"])
        self.assertFalse(engines["wps"]["available"])
        self.assertTrue(engines["builtin"]["available"])
        self.assertEqual(list(engines), ["powerpoint", "wps", "libreoffice", "builtin"])
        self.assertTrue(engines["powerpoint"]["active"])
        self.assertEqual(data["renderer"], {"requested": "auto", "active": "powerpoint"})
        self.assertEqual(data["ffmpeg"], "ffmpeg-fake")
        self.assertFalse(data["packaged"])

    def test_health_reports_which_shell_started_it(self):
        """壳靠 shellPid 认出上次崩溃留下的后端；命令行起的没有这个字段，壳会照旧复用。"""
        with mock.patch.dict(server.os.environ, {"LECTIO_SHELL_PID": "4321"}):
            self.assertEqual(self.get_json("/api/health")[1]["shellPid"], 4321)
        with mock.patch.dict(server.os.environ, {"LECTIO_SHELL_PID": "abc"}):
            self.assertIsNone(self.get_json("/api/health")[1]["shellPid"])
        env = {k: v for k, v in server.os.environ.items() if k != "LECTIO_SHELL_PID"}
        with mock.patch.dict(server.os.environ, env, clear=True):
            self.assertIsNone(self.get_json("/api/health")[1]["shellPid"])

    def test_source_reports_missing_zip(self):
        status, data = self.get_json("/api/source")
        self.assertEqual(status, 200)
        self.assertFalse(data["present"])
        self.assertEqual(data["chapters"], [])


class TestNotesWrite(ServerTestCase):
    """讲义写回：这是唯一会写盘的接口，安全性要盯紧。"""

    def notes_file(self, index: int = 1) -> Path:
        return self.out_root / "测试课" / "notes" / f"page_{index:03d}.md"

    def test_write_then_read_back(self):
        response = self.client.post("/api/courses/测试课/pages/1/notes", json={"text": "老师改过的讲义第一行"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.notes_file().read_text(encoding="utf-8"), "老师改过的讲义第一行")
        # 读接口拿到的 noteFile 也要跟着变
        _, page = self.get_json("/api/courses/测试课/pages/1")
        self.assertEqual(page["noteFile"], "老师改过的讲义第一行")

    def test_response_recomputes_with_real_pacing_module(self):
        from lectio import pacing

        text = "这是一段用来验证字数统计的讲义。" * 10
        response = self.client.post("/api/courses/测试课/pages/1/notes", json={"text": text})
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["chars"], pacing.count_spoken_chars(text))
        self.assertEqual(body["seconds"], round(pacing.estimate_seconds(text, 243.0), 1))
        # 第 1 页预算 111 字：这段明显超了
        self.assertTrue(body["over"])
        self.assertTrue(body["severe"])
        self.assertEqual(body["budget"], 111)
        self.assertEqual(body["staleDownstream"], ["speech", "audio", "subtitles", "clips", "video"])

    def test_no_tmp_file_left_behind(self):
        self.client.post("/api/courses/测试课/pages/1/notes", json={"text": "原子写验证"})
        leftovers = list((self.out_root / "测试课" / "notes").glob("*.tmp"))
        self.assertEqual(leftovers, [])

    def test_backup_created_and_listed(self):
        original = self.notes_file().read_text(encoding="utf-8")
        response = self.client.post("/api/courses/测试课/pages/1/notes", json={"text": "第二版"})
        backup_name = response.get_json()["backup"]
        self.assertTrue(backup_name)
        backup = server._backup_dir(self.out_root / "测试课") / backup_name
        self.assertEqual(backup.read_text(encoding="utf-8"), original)

        _, history = self.get_json("/api/courses/测试课/pages/1/notes/history")
        self.assertTrue(history["current"])
        self.assertEqual([r["name"] for r in history["revisions"]], [backup_name])

    def test_unchanged_text_does_not_create_backup(self):
        first = self.client.post("/api/courses/测试课/pages/1/notes", json={"text": "同一版"})
        self.assertTrue(first.get_json()["ok"])
        second = self.client.post("/api/courses/测试课/pages/1/notes", json={"text": "同一版"})
        self.assertTrue(second.get_json()["unchanged"])
        _, history = self.get_json("/api/courses/测试课/pages/1/notes/history")
        # 两次保存内容相同：只应产生第一次那一个备份
        self.assertEqual(len(history["revisions"]), 1)

    def test_restore_from_backup(self):
        original = self.notes_file().read_text(encoding="utf-8")
        response = self.client.post("/api/courses/测试课/pages/1/notes", json={"text": "改坏了"})
        backup_name = response.get_json()["backup"]

        restored = self.client.post(
            "/api/courses/测试课/pages/1/notes", json={"restore": backup_name}
        )
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(restored.get_json()["source"], f"restore:{backup_name}")
        self.assertEqual(self.notes_file().read_text(encoding="utf-8"), original)
        # 还原也要先备份"改坏了"的那一版，否则撤销不可逆
        _, history = self.get_json("/api/courses/测试课/pages/1/notes/history")
        self.assertEqual(len(history["revisions"]), 2)

    def test_restore_missing_backup_is_404(self):
        response = self.client.post("/api/courses/测试课/pages/1/notes", json={"restore": "page_001.19700101-000000.md"})
        self.assertEqual(response.status_code, 404)

    def test_missing_text_field_is_400(self):
        response = self.client.post("/api/courses/测试课/pages/1/notes", json={})
        self.assertEqual(response.status_code, 400)

    def test_unknown_course_is_404(self):
        response = self.client.post("/api/courses/不存在的课/pages/1/notes", json={"text": "x"})
        self.assertEqual(response.status_code, 404)

    def test_cannot_write_outside_notes_dir(self):
        """路径由服务端拼，客户端塞不进来——用一个带 .. 的课名试试。"""
        response = self.client.post(
            "/api/courses/..%2F..%2Ftmp/pages/1/notes", json={"text": "越界"}
        )
        self.assertIn(response.status_code, (400, 404))
        self.assertFalse((self.root / "tmp" / "notes").exists())

    def test_new_page_creates_notes_dir(self):
        """第 3 页原本没有讲义文件，写回时应当自己建目录与文件。"""
        target = self.out_root / "测试课" / "notes" / "page_003.md"
        self.assertFalse(target.exists())
        response = self.client.post("/api/courses/测试课/pages/3/notes", json={"text": "第三页新写的讲义"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(target.read_text(encoding="utf-8"), "第三页新写的讲义")
        self.assertIsNone(response.get_json()["backup"])  # 之前没有内容，不该产生空备份


class TestPreflightCourse(ServerTestCase):
    """只预检过（`--dry-run`）的产物：**页面必须能看**。

    老师导入 PPT 预检完，界面原来显示 0 页、一页都看不到——因为预检不写 report.json，
    而"有几页、图在哪"全靠它。现在预检会写 `pages.json`，这一组测试钉住这条回退路径。
    """

    def setUp(self):
        super().setUp()
        self.course = self.out_root / "预检课件"
        (self.course / "notes").mkdir(parents=True, exist_ok=True)
        (self.course / "文字层.md").write_text("# 预检课件（文字层抽取结果）\n", encoding="utf-8")
        # 渲染图放在一个独立的中间目录里（预检不再默认写 .work/ch<N>）
        self.work = self.root / ".work" / "import" / "预检课件" / "png"
        self.work.mkdir(parents=True, exist_ok=True)
        pages = []
        for i in (1, 2, 3):
            png = self.work / f"Slide{i:03d}.png"
            png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
            pages.append(
                {
                    "index": i,
                    "chars": 100 + i,
                    "section": f"1.{i}",
                    "topic": f"第 {i} 页的标题",
                    "image": str(png),
                    "needsVision": i == 3,
                }
            )
        (self.course / "pages.json").write_text(
            json.dumps(
                {"title": "预检课件", "kind": "text-only", "note": "只有文字层与渲染图", "pages": pages},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def test_summary_counts_pages_from_pages_json(self):
        summary = server._course_summary(self.course)
        self.assertEqual(summary["pages"], 3)
        self.assertTrue(summary["preflightOnly"], "应标成'只预检过'")
        self.assertFalse(summary["artifacts"]["notes"], "预检不该被当成有讲义")

    def test_detail_returns_rows_with_images(self):
        detail = server._course_detail(self.course)
        rows = detail["pageRows"]
        self.assertEqual([r["index"] for r in rows], [1, 2, 3])
        self.assertTrue(all(r["preflightOnly"] for r in rows))
        self.assertTrue(all(r["hasImage"] for r in rows))
        self.assertTrue(all("Slide" in (r["imageUrl"] or "") for r in rows), rows[0]["imageUrl"])
        self.assertEqual(rows[2]["needsVision"], True)
        self.assertEqual(rows[0]["topic"], "第 1 页的标题")

    def test_page_detail_serves_a_preflight_page(self):
        page = server._page_detail(self.course, 2)
        self.assertEqual(page["index"], 2)
        self.assertTrue(page["preflightOnly"])
        self.assertIn("Slide002", page["imageUrl"])
        self.assertEqual(page["notesChars"], 0, "还没有讲义")

    def test_page_detail_404_for_unknown_page(self):
        with self.assertRaises(Exception):
            server._page_detail(self.course, 99)


class TestSecurity(ServerTestCase):
    """2026-11-12 实测复现过的两个洞，修完钉在这里。"""

    def test_course_id_cannot_escape_output_on_write(self):
        outside = self.root / "outside_dir"
        outside.mkdir()
        response = self.client.post(
            "/api/courses/..%2Foutside_dir/pages/1/notes", json={"text": "不该写进来"}
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse((outside / "notes").exists(), "越界的课程名不该在 output 之外建目录或写文件")

    def test_course_id_cannot_escape_output_on_read(self):
        (self.root / "outside_dir").mkdir()
        for url in (
            "/api/courses/..%2Foutside_dir",
            "/api/courses/..%2Foutside_dir/pages/1",
            "/api/courses/..%2Foutside_dir/pages/1/notes/history",
            "/api/courses/..%2Foutside_dir/speech-rate",
        ):
            self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_nested_course_id_rejected(self):
        """课程目录只有一层：`课/notes` 这种子目录不能冒充一门课。"""
        course = next(d for d in self.out_root.iterdir() if d.is_dir())
        (course / "notes").mkdir(exist_ok=True)
        self.assertEqual(self.client.get(f"/api/courses/{course.name}/notes").status_code, 404)

    def test_foreign_origin_is_refused_before_the_route_runs(self):
        response = self.client.post(
            "/api/jobs", json={"kind": "dry-run"}, headers={"Origin": "https://evil.example"}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(response.headers.get("Access-Control-Allow-Origin"))

    def test_preflight_from_foreign_origin_is_refused(self):
        response = self.client.open(
            "/api/jobs",
            method="OPTIONS",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(response.headers.get("Access-Control-Allow-Origin"))

    def test_dev_frontend_origin_is_allowed_and_echoed(self):
        response = self.client.get("/api/health", headers={"Origin": "http://localhost:5173"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("Access-Control-Allow-Origin"), "http://localhost:5173")

    def test_extra_origin_from_env(self):
        with mock.patch.dict(server.os.environ, {"LECTIO_ORIGINS": "http://localhost:6000/"}):
            response = self.client.get("/api/health", headers={"Origin": "http://localhost:6000"})
        self.assertEqual(response.status_code, 200)

    def test_request_without_origin_still_works(self):
        """CLI、桌面壳的健康检查、`<img>` 取图都不带 Origin。"""
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_foreign_host_header_is_refused(self):
        """DNS 重绑定：域名指到 127.0.0.1，但 Host 头还是那个域名。"""
        response = self.client.get("/api/health", headers={"Host": "attacker.example:8765"})
        self.assertEqual(response.status_code, 403)

    def test_loopback_host_headers_pass(self):
        for host in ("127.0.0.1:8765", "localhost:8765", "[::1]:8765"):
            self.assertEqual(self.client.get("/api/health", headers={"Host": host}).status_code, 200, host)

    def test_health_reports_workspace_roots_and_counts(self):
        status, data = self.get_json("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(Path(data["roots"]["data"]), self.root / "data")
        self.assertEqual(Path(data["roots"]["output"]), self.out_root)
        self.assertEqual(Path(data["roots"]["work"]), self.root / ".work")
        self.assertEqual(data["workspace"]["generatedChapters"], 1)
        self.assertEqual(data["workspace"]["importedFiles"], 0)


class TestTtsPreview(ServerTestCase):
    def test_preview_returns_audio_headers_and_bytes(self):
        from lectio import tts as tts_mod

        with mock.patch.object(tts_mod, "preview_voice", return_value=b"fake-mp3") as preview:
            response = self.client.post(
                "/api/tts/preview",
                json={"voice": "zh-CN-XiaoxiaoNeural", "text": "你好"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "audio/mpeg")
        self.assertEqual(response.get_data(), b"fake-mp3")
        self.assertEqual(response.headers.get("X-Lectio-TTS-Voice"), "zh-CN-XiaoxiaoNeural")
        self.assertEqual(response.headers.get("X-Lectio-TTS-Bytes"), "8")
        preview.assert_called_once_with("zh-CN-XiaoxiaoNeural", "你好")

    def test_preview_rejects_empty_audio(self):
        from lectio import tts as tts_mod

        with mock.patch.object(tts_mod, "preview_voice", return_value=b""):
            response = self.client.post(
                "/api/tts/preview",
                json={"voice": "zh-CN-XiaoxiaoNeural", "text": "你好"},
            )
        self.assertEqual(response.status_code, 502)
        self.assertIn("空音频", response.get_json()["message"])


class TestHelpers(unittest.TestCase):
    @unittest.skipUnless(HAS_FLASK, "没装 Flask")
    def test_image_url_only_maps_inside_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(server.paths, "REPO_ROOT", root):
                self.assertEqual(server._image_url(root / ".work" / "ch1" / "a.png"), "/files/work/ch1/a.png")
                self.assertEqual(server._image_url(root / "output" / "x" / "b.png"), "/files/out/x/b.png")
                self.assertEqual(server._image_url(root / "data" / "c.png"), "/files/data/c.png")
                self.assertIsNone(server._image_url(""))
                self.assertIsNone(server._image_url(r"D:\别的地方\d.png"))

    @unittest.skipUnless(HAS_FLASK, "没装 Flask")
    def test_loopback_detection(self):
        self.assertTrue(server._loopback("127.0.0.1"))
        self.assertTrue(server._loopback("localhost"))
        self.assertTrue(server._loopback("127.0.0.5"))
        self.assertFalse(server._loopback("0.0.0.0"))
        self.assertFalse(server._loopback("192.168.1.10"))

    @unittest.skipUnless(HAS_FLASK, "没装 Flask")
    def test_page_parser_tolerates_slides_as_int(self):
        """直接喂一个 slides=int 的畸形 report，也不能炸。"""
        self.assertEqual(server._pages_of({"slides": 3}), [])
        self.assertEqual(len(server._pages_of({"slides": 3, "pages": [{"index": 1}]})), 1)

    @unittest.skipUnless(HAS_FLASK, "没装 Flask")
    def test_mmss(self):
        self.assertEqual(server._mmss(0), "0:00")
        self.assertEqual(server._mmss(85.4), "1:25")
        self.assertEqual(server._mmss(3600), "60:00")


# ================================================================ 只重做某一页的讲义与讲稿


class TestRegenPageBackup(ServerTestCase):
    """编辑器的「重新生成本页」：开跑前先把这一页现有的讲义、讲稿存进历史版本。

    流水线覆盖产物时不留旧版本，老师手改过的内容不存就找不回来了。
    """

    BODY = {"kind": "notes", "courseId": "测试课", "ppt": "D:/课件/测试课.pptx"}

    def start(self, **extra):
        with mock.patch.object(server, "_course_busy", return_value=False), \
                mock.patch.object(server.runner, "start") as start:
            start.return_value.as_dict.return_value = {"id": "j1"}
            response = self.client.post("/api/jobs", json={**self.BODY, **extra})
        return response, start

    def backups(self, kind: str) -> list[str]:
        folder = self.root / ".work" / kind / "测试课"
        return [p.read_text(encoding="utf-8") for p in sorted(folder.glob("page_*.md"))] if folder.is_dir() else []

    def test_backs_up_notes_and_script_before_the_job_starts(self):
        response, start = self.start(pages="1", regenPages="1")
        self.assertEqual(response.status_code, 201)
        start.assert_called_once()
        self.assertEqual(self.backups("notes-backup"), ["真实讲义文件第一页"])
        self.assertEqual(self.backups("script-backup"), ["真实讲稿文件第一页"])
        # 编辑器的「历史版本」里看得到，能还原
        _, history = self.get_json("/api/courses/测试课/pages/1/notes/history")
        self.assertEqual(len(history["revisions"]), 1)
        _, history = self.get_json("/api/courses/测试课/pages/1/script/history")
        self.assertEqual(len(history["revisions"]), 1)

    def test_whole_chapter_run_backs_up_nothing(self):
        response, _ = self.start()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.backups("notes-backup") + self.backups("script-backup"), [])

    def test_page_without_files_is_skipped(self):
        response, _ = self.start(pages="3", regenPages="1-3")      # 第 2、3 页没有逐页文件
        self.assertEqual(response.status_code, 201)
        self.assertEqual(server._backup_before_regen("测试课", "2,3"), [])
        self.assertEqual(len(self.backups("notes-backup")), 1)

    def test_bad_input_starts_nothing(self):
        response, start = self.start(pages="1", regenPages="1;rm")
        self.assertEqual(response.status_code, 400)
        start.assert_not_called()
        self.assertEqual(self.backups("notes-backup"), [])
        with mock.patch.object(server, "_course_busy", return_value=True), \
                mock.patch.object(server.runner, "start") as start:
            response = self.client.post("/api/jobs", json={**self.BODY, "pages": "1", "regenPages": "1"})
        self.assertEqual(response.status_code, 409)                 # 这门课正在跑别的任务：不备份、不启动
        self.assertEqual(self.backups("notes-backup"), [])
        # 课程目录越界、还没生成过：没有东西可存，也不出错
        self.assertEqual(server._backup_before_regen("../别处", "1"), [])
        self.assertEqual(server._backup_before_regen("没有这门课", "1"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ================================================================ 播放器：页内时间与整章起点

class TestPlayerTimeline(ServerTestCase):
    """成片 = 逐页片段按页码拼接。字幕要按**页内时间**给，再附上每页在成片里的起点。

    真机发现的 bug：cues.json 是成片时间，以前直接当页内时间用，第 2 页起字幕全部对不上
    （第 3 页第一句显示 1:56，片段从 0:00 开始；点字幕跳错位置；音频时长也算错）。
    """

    def setUp(self):
        super().setUp()
        self.course = self.out_root / "测试课"
        (self.course / "clips" / "index.json").write_text(json.dumps({
            "subtitle_mode": "both",
            "items": {"1": {"seconds": 32.0, "file": "clip_001.mp4"},
                      "2": {"seconds": 80.0, "file": "clip_002.mp4"},
                      "3": {"seconds": 50.0, "file": "clip_003.mp4"}},
        }), encoding="utf-8")
        # 成片时间：第 2 页从 32 秒开始
        (self.course / "subtitle" / "cues.json").write_text(json.dumps({"items": [
            {"page": 1, "start": 0.1, "end": 3.0, "text": "一"},
            {"page": 2, "start": 32.1, "end": 40.0, "text": "二"},
            {"page": 2, "start": 40.0, "end": 111.5, "text": "三"},
        ]}, ensure_ascii=False), encoding="utf-8")

    def test_timeline_accumulates_clip_lengths(self):
        self.assertEqual(server._timeline(self.course), [
            {"page": 1, "start": 0.0, "seconds": 32.0},
            {"page": 2, "start": 32.0, "seconds": 80.0},
            {"page": 3, "start": 112.0, "seconds": 50.0},
        ])

    def test_chapter_cues_are_converted_to_page_time(self):
        _, data = self.get_json("/api/courses/测试课/pages/2")
        self.assertEqual([(c["start"], c["end"]) for c in data["cues"]], [(0.1, 8.0), (8.0, 79.5)])
        self.assertEqual((data["offset"], data["mediaSeconds"]), (32.0, 80.0))
        self.assertTrue(data["burnedSubtitles"])

    def test_per_page_subtitle_files_win(self):
        """逐页字幕本来就是页内时间，有就直接用（不再做换算）。"""
        (self.course / "subtitle" / "page_002.json").write_text(
            json.dumps([{"start": 0.5, "end": 1.5, "text": "逐页"}], ensure_ascii=False), encoding="utf-8")
        _, data = self.get_json("/api/courses/测试课/pages/2")
        self.assertEqual([c["text"] for c in data["cues"]], ["逐页"])

    def test_course_detail_carries_timeline(self):
        _, data = self.get_json("/api/courses/测试课")
        self.assertEqual([t["page"] for t in data["timeline"]], [1, 2, 3])
        self.assertTrue(data["burnedSubtitles"])

    def test_soft_only_subtitles_are_not_burned(self):
        index = json.loads((self.course / "clips" / "index.json").read_text(encoding="utf-8"))
        index["subtitle_mode"] = "soft"
        (self.course / "clips" / "index.json").write_text(json.dumps(index), encoding="utf-8")
        self.assertFalse(server._burned_subtitles(self.course))

    def test_falls_back_to_audio_manifest(self):
        (self.course / "clips" / "index.json").unlink()
        (self.course / "audio" / "manifest.json").write_text(json.dumps(
            {"items": {"1": {"seconds": 10.0}, "2": {"seconds": 5.0}}}), encoding="utf-8")
        self.assertEqual([t["start"] for t in server._timeline(self.course)], [0.0, 10.0])


# ================================================================ 下载：音频 / 字幕 / 分页视频 / 成片

class TestMediaDownload(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.course = self.out_root / "测试课"
        (self.course / "audio" / "page_002.mp3").write_bytes(b"ID3second")
        (self.course / "subtitle" / "all.srt").write_text("1\n00:00:00,100 --> 00:00:03,000\n一\n", encoding="utf-8")

    def _get(self, kind: str):
        """读完就关：Windows 上没关的响应会占着文件，tearDown 删临时目录会失败。"""
        response = self.client.get(f"/api/courses/测试课/download/{kind}")
        response.get_data()
        response.close()
        return response

    def test_video_is_an_attachment_with_readable_names(self):
        response = self._get("video")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "video/mp4")
        disposition = response.headers["Content-Disposition"]
        self.assertIn('filename="video.mp4"', disposition)          # 不再是被删光中文的 "-1 .mp4"
        self.assertIn("filename*=UTF-8''", disposition)
        self.assertIn("%E6%B5%8B%E8%AF%95%E8%AF%BE", disposition)   # 「测试课」
        self.assertEqual(response.get_data(), b"x" * 2048)

    def test_audio_is_zipped(self):
        import io
        import zipfile as zf

        response = self._get("audio")
        self.assertEqual(response.mimetype, "application/zip")
        with zf.ZipFile(io.BytesIO(response.get_data())) as archive:
            self.assertEqual(sorted(archive.namelist()),
                             ["测试课 音频/page_001.mp3", "测试课 音频/page_002.mp3"])
            self.assertEqual(archive.getinfo("测试课 音频/page_001.mp3").compress_type, zf.ZIP_STORED)
            self.assertEqual(archive.read("测试课 音频/page_002.mp3"), b"ID3second")

    def test_subtitles(self):
        response = self._get("srt")
        self.assertEqual(response.status_code, 200)
        self.assertIn("一", response.get_data(as_text=True))

    def test_missing_and_unknown(self):
        self.assertEqual(self._get("vtt").status_code, 404)        # 没有 all.vtt
        self.assertEqual(self._get("slides").status_code, 400)
        response = self.client.get("/api/courses/..%2F..%2Fetc/download/video")
        response.close()
        self.assertEqual(response.status_code, 404)

    def test_zip_is_built_in_an_anonymous_temp_file(self):
        """打包用的临时文件关掉就没了，不在磁盘上留几百 MB 的 zip。"""
        import tempfile

        made = []
        real = tempfile.TemporaryFile

        def spy(*args, **kwargs):
            handle = real(*args, **kwargs)
            made.append(handle)
            return handle

        with mock.patch.object(tempfile, "TemporaryFile", spy):
            response = self._get("clips")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0].closed)

    def test_markdown_export_has_one_charset(self):
        response = self.client.get("/api/courses/测试课/export/notes?format=md")
        response.get_data()
        response.close()
        self.assertEqual(response.headers["Content-Type"].count("charset"), 1)
        self.assertIn('filename="notes.md"', response.headers["Content-Disposition"])

    def test_knowledge_export_xmind_and_xlsx(self):
        import io
        import zipfile as zf
        from lectio import knowledge as kn

        kn.save(self.course, [{"number": "1.1", "title": "基础概念", "pages": [1, 2],
                               "points": [{"title": "采样定理", "pages": [1], "brief": "重点"}]}])

        r_xmind = self.client.get("/api/courses/测试课/export/knowledge?format=xmind")
        self.assertEqual(r_xmind.status_code, 200)
        self.assertIn('filename="knowledge.xmind"', r_xmind.headers["Content-Disposition"])
        with zf.ZipFile(io.BytesIO(r_xmind.get_data())) as archive:
            self.assertIn("content.xml", archive.namelist())
            self.assertIn("content.json", archive.namelist())
            self.assertIn("采样定理", archive.read("content.json").decode("utf-8"))
        r_xmind.close()

        r_xlsx = self.client.get("/api/courses/测试课/export/knowledge?format=xlsx")
        self.assertEqual(r_xlsx.status_code, 200)
        with zf.ZipFile(io.BytesIO(r_xlsx.get_data())) as archive:
            xml = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("采样定理", xml)
            self.assertIn("一级分类（节）", xml)
        r_xlsx.close()

        r_bad = self.client.get("/api/courses/测试课/export/knowledge?format=pdf")
        r_bad.close()
        self.assertEqual(r_bad.status_code, 400)

    def test_download_grouped_videos_by_section_and_point(self):
        import io
        import zipfile as zf
        from lectio import knowledge as kn

        # 按节导出：仅 clip_001.mp4（第1页）即可直接单页导出成 zip
        r_sec = self._get("videos-by-section")
        self.assertEqual(r_sec.status_code, 200)
        self.assertEqual(r_sec.mimetype, "application/zip")
        with zf.ZipFile(io.BytesIO(r_sec.get_data())) as archive:
            names = archive.namelist()
            self.assertTrue(any(n.endswith(".mp4") for n in names))
            self.assertTrue(any(n.endswith("学习通上传清单.md") for n in names))

        # 还没生成知识点时按知识点导出应返回 409
        r_pt_missing = self._get("videos-by-point")
        self.assertEqual(r_pt_missing.status_code, 409)

        kn.save(self.course, [{"number": "", "title": "本章", "pages": [1],
                               "points": [{"title": "封面概念", "pages": [1], "brief": "导出测试"}]}])
        r_pt = self._get("videos-by-point")
        self.assertEqual(r_pt.status_code, 200)
        with zf.ZipFile(io.BytesIO(r_pt.get_data())) as archive:
            self.assertIn("测试课 按知识点视频/01_封面概念.mp4", archive.namelist())
            self.assertEqual(archive.read("测试课 按知识点视频/01_封面概念.mp4"), b"fake-mp4")


# ================================================================ 老产物：缺字段别当成「达标」

class TestOldPacingShortfall(ServerTestCase):
    def test_missing_shortfall_is_computed(self):
        """老版本的 pacing.json 没有 shortfall_seconds：54 分钟对 90 分钟目标，以前显示「达标」。"""
        course = self.out_root / "测试课"
        pacing = json.loads((course / "pacing.json").read_text(encoding="utf-8"))
        pacing.pop("shortfall_seconds", None)
        pacing.pop("shortfall_time", None)
        (course / "pacing.json").write_text(json.dumps(pacing, ensure_ascii=False), encoding="utf-8")
        summary = server._course_summary(course)
        self.assertEqual(summary["shortfallSeconds"], 90 * 60 - 300.0)
        self.assertEqual(summary["shortfallTime"], "85:00")

    def test_recorded_value_is_respected(self):
        self.assertEqual(server._shortfall_seconds({"shortfall_seconds": 0, "chapter_minutes": 90,
                                                    "total_seconds": 60}), 0.0)


# ================================================================ 删除课程：导入的源文件一起移走

class TestDeleteCourse(ServerTestCase):
    """真机上被问到：删了一门导入的课，课程页马上又把它列成「待生成」。"""

    def setUp(self):
        super().setUp()
        self.jobs = sys.modules["jobs"]
        self.imported = self.root / "data" / "imported"
        self.imported.mkdir(parents=True)
        self.source = self.imported / "测试课.pptx"
        self.source.write_bytes(b"PK fake")
        self.jobs.remember_source("测试课", str(self.source))

    def _delete(self, course: str = "测试课"):
        response = self.client.post(f"/api/courses/{course}/delete", json={})
        return response.status_code, json.loads(response.data.decode("utf-8"))

    def test_imported_source_goes_to_the_same_trash_folder(self):
        status, body = self._delete()
        self.assertEqual(status, 200)
        self.assertEqual(body["removedSource"], "测试课.pptx")
        self.assertFalse(self.source.exists())
        moved = Path(body["movedTo"])
        self.assertTrue((moved / server.IMPORTED_SOURCE_DIR / "测试课.pptx").is_file())
        self.assertTrue((moved / "report.json").is_file())         # 产物也在
        self.assertIsNone(self.jobs.known_source("测试课"))
        _, listing = self.get_json("/api/imported")
        self.assertEqual(listing["files"], [], "删掉的课不该又出现在「待生成」里")

    def test_found_by_name_when_no_source_was_recorded(self):
        self.jobs.forget_source("测试课")
        status, body = self._delete()
        self.assertEqual((status, body["removedSource"]), (200, "测试课.pptx"))

    def test_courseware_bundle_is_never_touched(self):
        """第 5 章这类从 data/ppt.zip 生成的课：只移产物，课件包不动。"""
        bundle = self.root / "data" / "ppt.zip"
        bundle.write_bytes(b"zip")
        self.jobs.remember_source("测试课", "data/ppt.zip")
        self.source.unlink()
        status, body = self._delete()
        self.assertEqual((status, body["removedSource"]), (200, None))
        self.assertTrue(bundle.is_file())

    def test_remove_pending_import(self):
        other = self.imported / "还没生成.pptx"
        other.write_bytes(b"PK")
        response = self.client.post("/api/imported/delete", json={"name": "还没生成.pptx"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(other.exists())
        self.assertTrue((Path(response.get_json()["movedTo"]) / "还没生成.pptx").is_file())
        for bad in ("../ppt.zip", "不存在.pptx", ""):
            self.assertEqual(self.client.post("/api/imported/delete", json={"name": bad}).status_code, 404)


# ================================================================ 生成参数：每门课记住

class TestRunSettings(ServerTestCase):
    """真机上被问到：编辑器里改了目标时长 / 费用上限，一刷新就没了。"""

    def test_round_trip(self):
        self.assertEqual(self.get_json("/api/courses/测试课/run-settings"), (200, {}))
        response = self.client.post("/api/courses/测试课/run-settings", json={
            "targetMinutes": 45, "sectionMinutes": 8, "speechRate": 230, "budgetCny": 1.5,
            "qualityCheck": True, "evil": "rm -rf"})
        self.assertEqual(response.status_code, 200)
        status, saved = self.get_json("/api/courses/测试课/run-settings")
        self.assertEqual(status, 200)
        self.assertEqual({k: saved[k] for k in ("targetMinutes", "sectionMinutes", "speechRate", "budgetCny", "qualityCheck")},
                         {"targetMinutes": 45, "sectionMinutes": 8, "speechRate": 230, "budgetCny": 1.5, "qualityCheck": True})
        self.assertNotIn("evil", saved)

    def test_out_of_range_is_rejected(self):
        for body in ({"targetMinutes": 0}, {"speechRate": 9999}, {"budgetCny": "abc"}, {"sectionMinutes": True}):
            self.assertEqual(self.client.post("/api/courses/测试课/run-settings", json=body).status_code, 400, body)

    def test_unknown_course(self):
        self.assertEqual(self.client.get("/api/courses/..%2Fx/run-settings").status_code, 404)

    def test_forgotten_when_course_is_deleted(self):
        self.client.post("/api/courses/测试课/run-settings", json={"targetMinutes": 45})
        self.client.post("/api/courses/测试课/delete", json={})
        self.assertEqual(server.store.get_setting("run_settings:测试课"), {})


# ================================================================ 重新生成用哪份课件


class TestRunSources(ServerTestCase):
    def test_course_imported_by_an_old_version_finds_its_file(self):
        """旧版本导入的课没有「课程 → 源课件」记录：按 data/imported 里同名的文件找回来，
        编辑器的「重新生成」才不会退回 data/ppt.zip。"""
        status, data = self.get_json("/api/jobs/kinds")
        self.assertEqual(status, 200)
        self.assertIsNone(data["sources"]["测试课"])

        imported = self.root / "data" / "imported"
        imported.mkdir(parents=True)
        (imported / "测试课.pptx").write_bytes(b"pptx")
        _, data = self.get_json("/api/jobs/kinds")
        self.assertEqual(Path(data["sources"]["测试课"]), (imported / "测试课.pptx").resolve())

    def test_recorded_source_wins(self):
        sys.modules["jobs"].remember_source("测试课", "D:/课件/测试课 修订版.pptx")
        _, data = self.get_json("/api/jobs/kinds")
        self.assertEqual(data["sources"]["测试课"], "D:/课件/测试课 修订版.pptx")

    def test_import_job_on_a_busy_course_is_rejected(self):
        """导入的课件没传 courseId，也按文件名算到那门课上：同一门课不能同时跑两个任务。"""
        with mock.patch.object(server, "_course_busy", side_effect=lambda cid: cid == "测试课"), \
                mock.patch.object(server.runner, "start") as start:
            response = self.client.post("/api/jobs", json={"kind": "dry-run", "ppt": "D:/课件/测试课.pptx"})
        self.assertEqual(response.status_code, 409)
        start.assert_not_called()
