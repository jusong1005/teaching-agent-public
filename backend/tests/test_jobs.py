"""任务编排的单元测试（`backend/jobs.py`）。

**不真跑 CLI、不花钱、不联网**：用一个假进程替换 `subprocess.Popen`，
手动推进"进程退出"与"日志内容"，验证状态机与那几条容易搞错的规则。

盯的是四件事：

1. **argv 只由白名单拼**：客户端塞进来的路径/参数不能变成任意命令；
2. **进度解析**对着 `pipeline.StageRunner` 打的 `进度 x/y` 与「阶段①」；
3. **成本上限**由 CLI 自己守：这里只验证预算传下去了、退出码 4 被认成"到上限已停"；
4. **暂停 = 停进程 + 靠缓存续跑**（不是造一个假的 paused 状态）。

运行：
    cd 代码
    python -m unittest backend.tests.test_jobs -v
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import jobs  # noqa: E402
from lectio import paths  # noqa: E402


class FakeProcess:
    """假的子进程：`poll()` 返回 None 表示还在跑，`terminate()` 让它以 -15 结束。"""

    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.kwargs = kwargs
        self.returncode: int | None = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def finish(self, code: int = 0):
        self.returncode = code

    def terminate(self):
        self.terminated = True
        self.returncode = -15


class JobTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "output" / "测试课").mkdir(parents=True)
        (self.root / ".work").mkdir(parents=True)

        self._patches = [
            mock.patch.object(paths, "REPO_ROOT", self.root),
            mock.patch.object(paths, "DEFAULT_OUT_DIR", self.root / "output"),
            mock.patch.object(paths, "DEFAULT_WORK_DIR", self.root / ".work"),
            mock.patch.object(paths, "STATE_DIR", self.root / ".state"),
        ]
        for patch in self._patches:
            patch.start()
            self.addCleanup(patch.stop)

        # jobs.py 在导入时就把 SOURCES_FILE / JOBS_DIR 算好了，测试里要重指到临时目录
        self._job_patches = [
            mock.patch.object(jobs, "SOURCES_FILE", self.root / ".work" / "job-sources.json"),
            mock.patch.object(jobs, "JOBS_DIR", self.root / ".work" / "jobs"),
        ]
        for patch in self._job_patches:
            patch.start()
            self.addCleanup(patch.stop)

        self.processes: list[FakeProcess] = []

        def fake_popen(argv, **kwargs):
            process = FakeProcess(argv, **kwargs)
            self.processes.append(process)
            return process

        self.popen = mock.patch.object(jobs.subprocess, "Popen", side_effect=fake_popen)
        self.popen.start()
        self.addCleanup(self.popen.stop)

        #: start() 起的监控线程：清理临时目录前要等它们退出
        self._monitors: list[threading.Thread] = []

    def tearDown(self):
        # 监控线程每 0.7 秒读一次日志；Windows 上它读的那一刻删不掉文件（WinError 32），
        # 以前这里时不时报错。先让假进程都结束、等线程退出，再删临时目录。
        for process in self.processes:
            if process.returncode is None:
                process.finish(0)
        for thread in self._monitors:
            thread.join(timeout=5)
        self._tmp.cleanup()

    def start(self, kind: str, params: dict, budget: float | None = None):
        """真的调用 JobRunner.start，并记下它起的监控线程（见 tearDown）。"""
        before = set(threading.enumerate())
        job = jobs.JobRunner().start(kind, params, budget_cny=budget)
        self._monitors += [t for t in threading.enumerate() if t not in before]
        return job

    def make_job(
        self,
        *,
        kind: str = "dry-run",
        course_id: str = "",
        log_text: str = "",
        budget: float | None = None,
    ):
        """造一个已经在跑的任务（不碰 Popen、不占文件句柄），用来测监控循环。"""
        jobs.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        job_id = f"t-{len(self.processes)}"
        log_path = jobs.JOBS_DIR / f"{job_id}.log"
        log_path.write_text(log_text, encoding="utf-8")
        process = FakeProcess(["python", "-m", "backend.cli"])
        self.processes.append(process)
        job = jobs.Job(
            id=job_id,
            kind=kind,
            course_id=course_id,
            argv=process.argv,
            log_path=log_path,
            budget_cny=budget,
        )
        job._process = process
        runner = jobs.JobRunner()
        runner._jobs[job_id] = job
        return runner, job, process


class TestBuildArgv(JobTestCase):
    """argv 只认白名单——这是本地页面能调到的接口，不能变成任意命令执行。"""

    def test_dry_run_argv(self):
        argv, course_id = jobs.build_argv("dry-run", {"ppt": "data/ppt.zip", "chapter": 3})
        self.assertIn("backend.cli", " ".join(argv))
        self.assertIn("--dry-run", argv)
        self.assertEqual(argv[argv.index("--chapter") + 1], "3")
        self.assertNotIn("--no-render", argv)  # 这个开关不存在，别再写回去
        self.assertEqual(course_id, "")

    def test_notes_requires_chapter(self):
        with self.assertRaises(ValueError):
            jobs.build_argv("notes", {"ppt": "data/ppt.zip"})
        with self.assertRaises(ValueError):
            jobs.build_argv("notes", {"ppt": "data/ppt.zip", "chapter": 999})

    def test_notes_argv_with_quality_check(self):
        argv, _ = jobs.build_argv("notes", {"ppt": "data/ppt.zip", "chapter": 1, "qualityCheck": True})
        self.assertIn("--quality-check", argv)
        self.assertEqual(argv[argv.index("--chapter") + 1], "1")

    def test_notes_argv_carries_duration_and_speech_rate(self):
        """界面上「视频长短」= 这三个开关；不传就不覆盖 CLI 默认值。"""
        argv, _ = jobs.build_argv(
            "notes",
            {"ppt": "data/ppt.zip", "chapter": 5, "chapterMinutes": 45, "sectionMinutes": 8, "speechRate": 250},
        )
        self.assertEqual(argv[argv.index("--chapter-minutes") + 1], "45")
        self.assertEqual(argv[argv.index("--section-minutes") + 1], "8")
        self.assertEqual(argv[argv.index("--speech-rate") + 1], "250")

        plain, _ = jobs.build_argv("notes", {"ppt": "data/ppt.zip", "chapter": 5})
        for flag in ("--chapter-minutes", "--section-minutes", "--speech-rate"):
            self.assertNotIn(flag, plain)

    def test_duration_and_speech_rate_are_range_checked(self):
        """这几个数直接进命令行，所以必须夹区间（前端能改的东西一律不信任）。"""
        for bad in ("abc", 0, -5, 9999):
            with self.assertRaises(ValueError):
                jobs.build_argv("notes", {"ppt": "data/ppt.zip", "chapter": 1, "chapterMinutes": bad})
        with self.assertRaises(ValueError):
            jobs.build_argv("notes", {"ppt": "data/ppt.zip", "chapter": 1, "speechRate": 10})

    def test_unknown_kind_rejected(self):
        with self.assertRaises(ValueError):
            jobs.build_argv("rm-rf", {})

    def test_tts_and_video_need_existing_course(self):
        with self.assertRaises(ValueError):
            jobs.build_argv("tts", {"courseId": "不存在的课"})
        argv, course_id = jobs.build_argv("tts", {"courseId": "测试课"})
        self.assertEqual(course_id, "测试课")
        self.assertIn("--tts-only", argv)
        # 传进去的是绝对路径，但必须落在 output/ 里
        self.assertTrue(argv[argv.index("--tts-only") + 1].startswith(str(self.root / "output")))

    def test_single_page_job(self):
        argv, course_id = jobs.build_argv("page", {"courseId": "测试课", "pages": "4"})
        self.assertEqual(course_id, "测试课")
        tail = argv[argv.index("--tts-only") + 2:]
        self.assertEqual(tail, ["--pages", "4", "--then-video"])
        for bad in ({}, {"pages": ""}, {"pages": "4;rm"}, {"pages": "--no-resume"}):
            with self.assertRaises(ValueError):
                jobs.build_argv("page", {"courseId": "测试课", **bad})

    def test_course_dir_traversal_rejected(self):
        with self.assertRaises(ValueError):
            jobs.build_argv("video", {"courseId": "../.."})

    def test_remembered_source_is_used_when_ppt_missing(self):
        jobs.remember_source("测试课", "data/ppt.zip")
        argv, _ = jobs.build_argv("dry-run", {"courseId": "测试课"})
        self.assertEqual(argv[argv.index("--ppt") + 1], "data/ppt.zip")


class TestPackagedCommand(JobTestCase):
    """安装版：本机服务和 CLI 是同一个 exe（backend/sidecar.py），任务用子命令 `cli` 起。"""

    EXE = r"D:\Lectio\backend\lectio-backend.exe"

    def test_source_run_uses_python_module(self):
        with mock.patch.object(paths, "FROZEN", False):
            self.assertEqual(jobs.cli_command()[1:], ["-m", "backend.cli"])
            self.assertEqual(jobs.cli_cwd(), paths.BACKEND_DIR.parent)

    def test_packaged_uses_cli_subcommand(self):
        with mock.patch.object(paths, "FROZEN", True), mock.patch.object(jobs.sys, "executable", self.EXE):
            argv, _ = jobs.build_argv("notes", {"ppt": "data/ppt.zip", "chapter": 2})
            self.assertEqual(argv[:3], [self.EXE, "cli", "--ppt"])
            self.assertNotIn("-m", argv)
            # 安装版没有 代码/ 目录：工作目录放在数据目录
            self.assertEqual(jobs.cli_cwd(), self.root)

    def test_packaged_job_starts_in_data_dir(self):
        with mock.patch.object(paths, "FROZEN", True), mock.patch.object(jobs.sys, "executable", self.EXE):
            self.start("dry-run", {"ppt": "data/ppt.zip", "chapter": 1})
        self.assertEqual(self.processes[0].argv[:2], [self.EXE, "cli"])
        self.assertEqual(Path(self.processes[0].kwargs["cwd"]), self.root)
        self.processes[0].finish(0)
        time.sleep(0.9)

    def test_job_process_gets_no_console_window(self):
        """安装版的本机服务没有控制台：不加这个标志，每起一个任务 Windows 都会弹一个黑框。"""
        self.start("dry-run", {"ppt": "data/ppt.zip", "chapter": 1})
        self.assertEqual(self.processes[0].kwargs["creationflags"],
                         getattr(jobs.subprocess, "CREATE_NO_WINDOW", 0))
        self.processes[0].finish(0)
        time.sleep(0.9)


class TestRunnerLifecycle(JobTestCase):
    def test_start_creates_job_and_log(self):
        job = self.start("dry-run", {"ppt": "data/ppt.zip", "chapter": 1})
        self.assertEqual(job.status, "running")
        self.assertTrue(job.log_path.exists())
        self.assertIn("$ ", job.log_path.read_text(encoding="utf-8"))
        self.assertEqual(len(self.processes), 1)
        # cwd 必须是 backend 的上一级，否则 `-m backend.cli` 找不到模块
        self.assertEqual(Path(self.processes[0].kwargs["cwd"]), paths.BACKEND_DIR.parent)
        # 让监控线程看到进程结束并退出，否则它会一直轮询日志文件
        self.processes[0].finish(0)
        time.sleep(0.9)

    def test_log_handle_is_released_right_after_spawn(self):
        """父进程不能一直占着日志文件（Windows 上会锁文件、临时目录删不掉）。"""
        job = self.start("dry-run", {"ppt": "data/ppt.zip", "chapter": 1})
        self.processes[0].finish(0)
        time.sleep(0.9)  # 等监控线程收尾，它每秒会读一次日志
        job.log_path.unlink()  # 能删掉 = 句柄确实放开了
        self.assertFalse(job.log_path.exists())

    def test_progress_parsed_from_video_clips(self):
        runner, job, process = self.make_job(log_text="    片段 5/28\n    片段 6/28\n")
        process.finish(0)
        runner._monitor(job)
        self.assertEqual((job.progress["done"], job.progress["total"]), (6, 28))

    def test_progress_parsed_from_stage_runner_output(self):
        runner, job, process = self.make_job(log_text="阶段① 逐页出初稿\n    进度 3/28\n")
        process.finish(0)
        runner._monitor(job)
        self.assertEqual(job.progress["done"], 3)
        self.assertEqual(job.progress["total"], 28)
        self.assertEqual(job.progress["stage"], "阶段①")
        self.assertAlmostEqual(job.progress["percent"], 10.7, places=1)
        self.assertEqual(job.status, "done")

    def test_failed_exit_code_marks_failed(self):
        runner, job, process = self.make_job(log_text="boom\n")
        process.finish(2)
        runner._monitor(job)
        self.assertEqual(job.status, "failed")
        self.assertIn("退出码 2", job.note)

    def test_stop_is_honest_about_cache(self):
        runner, job, process = self.make_job()
        stopped = runner.stop(job.id)
        self.assertEqual(stopped.status, "stopped")
        self.assertTrue(process.terminated)
        self.assertIn("缓存", stopped.note)  # 必须告诉老师"接着跑不会重花"

    def test_stop_finished_job_is_noop(self):
        runner, job, process = self.make_job()
        process.finish(0)
        runner._monitor(job)
        again = runner.stop(job.id)
        self.assertEqual(again.status, "done")

    def test_list_sorted_newest_first_and_detail_has_log(self):
        runner = jobs.JobRunner()
        first = runner.start("dry-run", {"ppt": "data/ppt.zip", "chapter": 1})
        second = runner.start("dry-run", {"ppt": "data/ppt.zip", "chapter": 2})
        for process in self.processes:
            process.finish(0)
        time.sleep(0.9)  # 等两个监控线程收尾
        listed = runner.list()
        self.assertEqual(listed[0]["id"], second.id)
        self.assertEqual(len(listed), 2)
        first.log_path.write_text("第一行\n第二行\n", encoding="utf-8")
        self.assertEqual(runner.tail_log(first.id, 1), ["第二行"])


class TestOutputAttribution(JobTestCase):
    """跑完之后要能从日志里认出产物目录，把「课程 → 源课件」记下来。

    界面判断"导入的这个 PPT 生成过没有"靠这份映射；而导入后起的任务只给了 `--ppt`，
    所以只能在跑完之后自己从日志里的 `✅ 已写出：…\\output\\<目录>\\…` 反推。
    """

    def test_successful_run_records_course_to_source(self):
        runner, job, process = self.make_job(kind="dry-run", log_text="")
        (self.root / "output" / "第7章 网络安全").mkdir(parents=True)
        job.argv = ["python", "-m", "backend.cli", "--ppt", "D:/imported/第7章.pptx", "--dry-run"]
        job.log_path.write_text(
            "转换完成\n✅ 已写出：D:\\code\\Lectio\\output\\第7章 网络安全\\文字层.md\n",
            encoding="utf-8",
        )
        process.finish(0)
        runner._monitor(job)
        self.assertEqual(job.status, "done")
        self.assertEqual(jobs.known_source("第7章 网络安全"), "D:/imported/第7章.pptx")

    def test_failed_run_does_not_record(self):
        """失败的任务不该让"这个课件已生成过"变成真。"""
        runner, job, process = self.make_job(kind="dry-run")
        job.argv = ["python", "-m", "backend.cli", "--ppt", "D:/imported/坏课件.pptx", "--dry-run"]
        job.log_path.write_text("✅ 已写出：D:\\x\\output\\坏课件\\文字层.md\n", encoding="utf-8")
        process.finish(2)
        runner._monitor(job)
        self.assertEqual(job.status, "failed")
        self.assertIsNone(jobs.known_source("坏课件"))

    def test_no_ppt_in_argv_is_ignored(self):
        """tts / video 这种没有 --ppt 的任务：不该乱记映射。"""
        runner, job, process = self.make_job(kind="tts", log_text="output\\测试课\\video.mp4\n")
        process.finish(0)
        runner._monitor(job)
        self.assertIsNone(jobs.known_source("测试课"))


class TestFullJob(JobTestCase):
    """「一键生成到视频」= 生成讲义的全部参数 + `--tts --video`，一个进程跑完。"""

    def test_argv_is_notes_plus_tts_and_video(self):
        argv, _ = jobs.build_argv(
            "full", {"ppt": "data/ppt.zip", "chapter": 5, "chapterMinutes": 45, "qualityCheck": True})
        self.assertEqual(argv[argv.index("--ppt") + 1], "data/ppt.zip")
        self.assertEqual(argv[argv.index("--chapter") + 1], "5")
        self.assertEqual(argv[argv.index("--chapter-minutes") + 1], "45")
        self.assertIn("--quality-check", argv)
        self.assertIn("--tts", argv)
        self.assertIn("--video", argv)
        self.assertNotIn("--tts-only", argv)

    def test_notes_alone_does_not_synthesize(self):
        argv, _ = jobs.build_argv("notes", {"ppt": "data/ppt.zip", "chapter": 5})
        self.assertNotIn("--tts", argv)
        self.assertNotIn("--video", argv)

    def test_zip_needs_chapter_and_source_is_remembered(self):
        with self.assertRaises(ValueError):
            jobs.build_argv("full", {"ppt": "data/ppt.zip"})
        jobs.remember_source("测试课", "data/ppt.zip")
        argv, _ = jobs.build_argv("full", {"courseId": "测试课", "chapter": 2})
        self.assertEqual(argv[argv.index("--ppt") + 1], "data/ppt.zip")

    def test_is_paid_and_budget_reaches_the_cli(self):
        self.assertTrue(jobs.KINDS["full"]["paid"])
        job = self.start("full", {"ppt": "x.pptx"}, budget=2.0)
        argv = self.processes[-1].argv
        self.assertEqual(argv[argv.index("--run-id") + 1], job.id)
        self.assertEqual(argv[argv.index("--budget-cny") + 1], "2")
        self.processes[-1].finish(0)

    def test_stage_follows_tts_and_video(self):
        runner, job, process = self.make_job(
            log_text="阶段③ 定稿\n    进度 28/28\n\n[TTS] 逐页合成音频\n    进度 4/28\n")
        process.finish(0)
        runner._monitor(job)
        self.assertEqual(job.progress["stage"], "合成音频")
        self.assertEqual((job.progress["done"], job.progress["total"]), (4, 28))

        runner, job, process = self.make_job(log_text="[TTS] x\n    进度 28/28\n[视频] 逐页片段\n    片段 3/28\n")
        process.finish(0)
        runner._monitor(job)
        self.assertEqual(job.progress["stage"], "合成视频")

    def test_full_job_progress_is_overall_and_monotonic_across_stages(self):
        """「一键生成到视频」总进度跨阶段单调推进（不会阶段④到100%后切TTS又掉回0%）。"""
        prog: dict = {}
        history: list[float] = []
        steps = [
            "[阶段①] 逐页生成讲义初稿 ...\n    进度 26/53\n",
            "    进度 53/53\n[阶段②] 提取每页主题 ...\n    进度 53/53\n",
            "[阶段④] 改写成口播讲稿 ...\n    进度 53/53\n",
            "[TTS] 逐页合成音频 ...\n",
            "    进度 47/53\n",
            "    重试 5 页（第 1/2 轮，等 3s）\n    进度 2/5\n",
            "    进度 53/53\n[视频] 逐页片段 ...\n    片段 26/53\n",
            "    片段 53/53\n",
        ]
        for chunk in steps:
            prog = jobs._apply_progress_text("full", prog, chunk)
            history.append(prog["percent"])

        # 严格单调不降，且阶段④结束时远未到 100%，切到 TTS 后不再跌回 0%
        self.assertEqual(history, sorted(history))
        self.assertAlmostEqual(history[2], 54.0, places=1)      # 阶段④ 53/53 -> 54%（不是 100%）
        self.assertAlmostEqual(history[3], 58.0, places=1)      # 切入 TTS -> 58%，不重置为 0%
        self.assertGreater(history[4], 75.0)                    # TTS 47/53 -> ~79.3%
        self.assertEqual(history[5], history[4])                # 重试 2/5 时进度不倒退
        self.assertAlmostEqual(history[-1], 98.0, places=1)     # 视频全部片段结束 -> 98%
        self.assertEqual(prog["stage"], "合成视频")
        self.assertEqual((prog["done"], prog["total"]), (53, 53))

    def test_notes_and_media_jobs_use_overall_progress(self):
        notes_prog = jobs._apply_progress_text("notes", {}, "[阶段①] ...\n    进度 10/10\n")
        self.assertAlmostEqual(notes_prog["percent"], 42.0, places=1)
        notes_prog = jobs._apply_progress_text("notes", notes_prog, "[阶段④] ...\n    进度 10/10\n")
        self.assertAlmostEqual(notes_prog["percent"], 93.0, places=1)

        media_prog = jobs._apply_progress_text("media", {}, "[TTS] ...\n    进度 10/10\n")
        self.assertAlmostEqual(media_prog["percent"], 60.0, places=1)
        media_prog = jobs._apply_progress_text("media", media_prog, "[视频] ...\n    片段 5/10\n")
        self.assertAlmostEqual(media_prog["percent"], 79.0, places=1)


class TestCostCap(JobTestCase):
    """预算由 CLI 进程自己守（`--budget-cny`，到了退出码 4）；这一层负责传下去和认结果。"""

    def ledger(self, run_id: str, cny: float) -> None:
        from lectio import store
        store.record_call({"model": "m", "ok": True, "prompt_tokens": 10,
                           "completion_tokens": 10, "cost_cny": cny}, run_id=run_id, course="测试课")

    def test_budget_and_run_id_reach_the_cli(self):
        job = self.start("notes", {"ppt": "x.pptx"}, budget=1.5)
        argv = self.processes[-1].argv
        self.assertEqual(argv[argv.index("--run-id") + 1], job.id)
        self.assertEqual(argv[argv.index("--budget-cny") + 1], "1.5")
        self.processes[-1].finish(0)

    def test_no_budget_means_no_budget_flag(self):
        self.start("notes", {"ppt": "x.pptx"})
        self.assertNotIn("--budget-cny", self.processes[-1].argv)
        self.assertIn("--run-id", self.processes[-1].argv)
        self.processes[-1].finish(0)

    def test_free_jobs_get_neither_flag(self):
        self.start("dry-run", {"ppt": "x.pptx"}, budget=1.0)
        self.assertNotIn("--budget-cny", self.processes[-1].argv)
        self.assertNotIn("--run-id", self.processes[-1].argv)
        self.processes[-1].finish(0)

    def test_audio_jobs_are_costed_now(self):
        """DeepSeek 语音合成计费：生成音频、单页重合成也按任务编号记账、带费用上限。"""
        job = self.start("tts", {"courseId": "测试课", "voice": "stella"}, budget=1.0)
        argv = self.processes[-1].argv
        self.assertEqual(argv[argv.index("--run-id") + 1], job.id)
        self.assertEqual(argv[argv.index("--budget-cny") + 1], "1")
        self.processes[-1].finish(0)

    def test_exit_code_4_is_cost_capped_not_failed(self):
        runner, job, process = self.make_job(kind="notes", budget=0.01)
        self.ledger(job.id, 0.012)
        process.finish(jobs.EXIT_BUDGET)
        runner._monitor(job)
        self.assertEqual(job.status, "cost-capped")
        self.assertIn("上限", job.note)
        self.assertIn("缓存", job.note)
        self.assertAlmostEqual(job.cost_cny, 0.012)

    def test_cost_is_read_from_the_ledger_per_run(self):
        """账本按任务编号记：别的任务花的钱不算到这个任务头上。"""
        runner, job, process = self.make_job(kind="notes")
        self.ledger(job.id, 0.2)
        self.ledger(job.id, 0.3)
        self.ledger("another-run", 9.0)
        process.finish(0)
        runner._monitor(job)
        self.assertEqual(job.status, "done")
        self.assertAlmostEqual(job.cost_cny, 0.5)

    def test_no_ledger_means_zero_cost(self):
        self.assertEqual(jobs.run_cost("never-ran"), 0.0)


class TestPersistence(JobTestCase):
    """任务记录落库：服务重启后还查得到，残留的 running 改判成 interrupted。"""

    def test_default_runner_does_not_write_the_db(self):
        from lectio import store
        runner, job, process = self.make_job(kind="dry-run")
        process.finish(0)
        runner._monitor(job)
        self.assertEqual(store.load_jobs(), [])

    def test_finished_job_survives_a_restart(self):
        runner, job, process = self.make_job(kind="dry-run", log_text="进度 3/28\n")
        runner.persist = True
        process.finish(0)
        runner._monitor(job)

        fresh = jobs.JobRunner()
        self.assertEqual(fresh.enable_persistence(), 0)
        again = fresh.get(job.id)
        self.assertIsNotNone(again)
        self.assertEqual(again.status, "done")
        self.assertEqual(again.progress["done"], 3)
        self.assertEqual(fresh.list()[0]["id"], job.id)

    def test_running_job_becomes_interrupted_after_restart(self):
        runner, job, _ = self.make_job(kind="notes")
        runner.persist = True
        runner._save(job)                      # 还在跑的时候服务没了

        fresh = jobs.JobRunner()
        self.assertEqual(fresh.enable_persistence(), 1)
        again = fresh.get(job.id)
        self.assertEqual(again.status, "interrupted")
        self.assertIn("缓存", again.note)
        # 改判的结果也落了库：再重启一次不会重复计数
        self.assertEqual(jobs.JobRunner().enable_persistence(), 0)

    def test_stop_is_saved(self):
        runner, job, _ = self.make_job(kind="notes")
        runner.persist = True
        runner.stop(job.id)
        from lectio import store
        self.assertEqual(store.load_jobs()[0]["status"], "stopped")


class TestPagesParam(JobTestCase):
    def test_pages_are_whitelisted(self):
        argv, _ = jobs.build_argv("notes", {"ppt": "x.pptx", "pages": "3, 5-8"})
        self.assertEqual(argv[argv.index("--pages") + 1], "3,5-8")

    def test_pages_cannot_smuggle_flags(self):
        for bad in ("1 --api-key x", "1;rm", "--no-resume", "a-b"):
            with self.assertRaises(ValueError, msg=bad):
                jobs.build_argv("notes", {"ppt": "x.pptx", "pages": bad})

    def test_single_page_regen(self):
        """编辑器的「重新生成本页」：只跑这一页、丢掉它的缓存；时长参数不传，CLI 沿用这一章上次的设置。"""
        argv, _ = jobs.build_argv("notes", {"ppt": "x.pptx", "pages": "4", "regenPages": "4", "qualityCheck": True})
        self.assertEqual(argv[argv.index("--pages") + 1], "4")
        self.assertEqual(argv[argv.index("--regen-pages") + 1], "4")
        self.assertNotIn("--no-resume", argv)            # 不是整章重做：别的页照旧用缓存
        for flag in ("--chapter-minutes", "--section-minutes", "--speech-rate", "--section-level"):
            self.assertNotIn(flag, argv)

    def test_title_names_the_pages(self):
        def job(kind, argv):
            return jobs.Job(id="j", kind=kind, course_id="课", argv=argv, log_path=Path("j.log"))

        self.assertEqual(job("notes", ["cli", "--pages", "4", "--regen-pages", "4"]).title, "生成讲义与讲稿（第 4 页）")
        self.assertEqual(job("notes", ["cli", "--pages", "3,5-8"]).as_dict()["title"], "生成讲义与讲稿（第 3,5-8 页）")
        self.assertEqual(job("notes", ["cli", "--ppt", "x.pptx"]).title, "生成讲义与讲稿")
        self.assertEqual(job("notes", ["cli", "--pages"]).title, "生成讲义与讲稿")        # 参数残缺也不报错
        self.assertEqual(job("page", ["cli", "--tts-only", "d", "--pages", "4"]).title, "重新合成单页")


class TestImportedFileCourse(JobTestCase):
    """导入后起的任务只给 --ppt。单个课件文件开跑就知道是哪门课（CLI 拿文件名当课程标题）：

    以前要等跑完才从日志里反推，这段时间课已经出现在列表上，编辑器查不到它用的课件，
    点「重新生成」退回了 data/ppt.zip，安装版里必定「找不到输入文件」。
    """

    PPT = "D:/课件/第3章 图像.pptx"

    def test_single_file_belongs_to_the_course_named_after_it(self):
        for kind in ("dry-run", "notes", "full"):
            self.assertEqual(jobs.build_argv(kind, {"ppt": self.PPT})[1], "第3章 图像", kind)
        self.assertEqual(jobs.build_argv("dry-run", {"ppt": "D:/课件/旧版.PPT"})[1], "旧版")
        # 课件包要跑起来才知道是哪一章；传了 courseId 的照旧用传的
        self.assertEqual(jobs.build_argv("dry-run", {"ppt": "data/ppt.zip", "chapter": 3})[1], "")
        self.assertEqual(jobs.build_argv("dry-run", {"ppt": self.PPT, "courseId": "测试课"})[1], "测试课")

    def test_source_is_recorded_before_the_run_finishes(self):
        job = self.start("notes", {"ppt": self.PPT})
        self.assertEqual(job.course_id, "第3章 图像")
        self.assertEqual(jobs.known_source("第3章 图像"), self.PPT)  # 进程还在跑
        self.processes[-1].finish(0)

    def test_other_file_typed_into_a_course_is_not_recorded_under_it(self):
        """在「测试课」里换填一份别名的课件：产物落到「别的课件」目录，不能记到「测试课」名下。"""
        self.start("notes", {"ppt": "D:/课件/别的课件.pptx", "courseId": "测试课"})
        self.assertIsNone(jobs.known_source("测试课"))
        self.processes[-1].finish(0)

    def test_old_job_records_get_their_course_back(self):
        """旧版本导入后起的任务没记课程（任务中心显示「未关联课程」）：读记录时按文件名补上。"""
        row = {"id": "old", "kind": "notes", "course_id": "", "status": "done", "started_at": 0,
               "argv": ["lectio-backend.exe", "cli", "--ppt", self.PPT, "--run-id", "old"]}
        self.assertEqual(jobs.Job.from_row(row).course_id, "第3章 图像")
        zipped = {**row, "argv": ["lectio-backend.exe", "cli", "--ppt", "data/ppt.zip", "--chapter", "2"]}
        self.assertEqual(jobs.Job.from_row(zipped).course_id, "")
        tts = {**row, "kind": "tts", "argv": ["lectio-backend.exe", "cli", "--tts-only", "D:/out/测试课"]}
        self.assertEqual(jobs.Job.from_row(tts).course_id, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
