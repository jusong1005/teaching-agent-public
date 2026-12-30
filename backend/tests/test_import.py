"""导入课件的单元测试（`POST /api/import`）。

**不联网、不落真盘**：上传目标目录被指到临时目录（patch `server.IMPORT_DIR`）。

盯的是三件"上传接口必须守住"的事：
1. 扩展名白名单（.ppt/.pptx/.zip），别的拒掉；zip 拆成一章一份；
2. 同名不覆盖（老师重复传同一个文件很常见）；
3. 超过上限要拒，并且**把写了一半的文件删掉**（不留垃圾）。

运行：
    cd 代码
    python -m unittest backend.tests.test_import -v
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import server  # noqa: E402
from lectio import paths  # noqa: E402


def make_zip(chapters: list[str]) -> bytes:
    """造一个"一章一个 ppt"的压缩包（内容随便，只验名字）"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name in chapters:
            zf.writestr(name, b"x" * 32)
        zf.writestr("说明.txt", b"not a slide")
    return buffer.getvalue()


class ImportTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.import_dir = self.root / "imported"

        self._patches = [
            mock.patch.object(server, "IMPORT_DIR", self.import_dir),
            # 导入压缩包会新建课程（写 .work/courses.json），产物目录也要换掉，免得读到真实的课
            mock.patch.object(server.paths, "DEFAULT_WORK_DIR", self.root / ".work"),
            mock.patch.object(server.paths, "DEFAULT_OUT_DIR", self.root / "output"),
        ]
        for patch in self._patches:
            patch.start()
            self.addCleanup(patch.stop)

        server.app.config.update(TESTING=True)
        self.client = server.app.test_client()

    def tearDown(self):
        self._tmp.cleanup()

    def upload(self, filename: str, content: bytes = b"PK\x03\x04fake"):
        return self.client.post(
            "/api/import",
            data={"file": (io.BytesIO(content), filename)},
            content_type="multipart/form-data",
        )


class TestImport(ImportTestCase):
    def test_pptx_is_saved_and_path_returned(self):
        response = self.upload("第7章 网络安全.pptx", b"x" * 2048)
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        data = response.get_json()
        self.assertEqual(data["kind"], "ppt")
        self.assertEqual(data["name"], "第7章 网络安全.pptx")
        self.assertTrue(Path(data["path"]).exists())
        self.assertEqual(Path(data["path"]).parent, self.import_dir)
        # 2 KB 的文件按 MB 四舍五入就是 0.000，所以断言字节数（抽象单位别用来做精确判断）
        self.assertEqual(data["sizeBytes"], 2048)

    def test_wrong_extension_rejected(self):
        response = self.upload("讲义.docx")
        self.assertEqual(response.status_code, 400)
        self.assertIn(".ppt", response.get_json()["message"])
        self.assertFalse(self.import_dir.exists(), "被拒的请求不该建目录")

    def test_directory_part_of_filename_is_stripped(self):
        """客户端可能带路径（老浏览器会传完整路径），只取文件名，不能穿到别的目录去。"""
        response = self.upload(r"..\..\windows\evil.pptx")
        self.assertEqual(response.status_code, 201)
        saved = Path(response.get_json()["path"])
        self.assertEqual(saved.parent, self.import_dir)
        # 新版 werkzeug 会先把文件名里的分隔符去掉（得到 `....windowsevil.pptx`），
        # 旧版留给我们自己取 basename（得到 `evil.pptx`）。两种都没越界，别把名字写死。
        self.assertTrue(saved.name.endswith("evil.pptx"), saved.name)
        self.assertNotIn("\\", saved.name)
        self.assertNotIn("/", saved.name)

    def test_same_name_does_not_overwrite(self):
        first = self.upload("第5章.ppt", b"a" * 100).get_json()
        second = self.upload("第5章.ppt", b"b" * 200).get_json()
        self.assertNotEqual(first["path"], second["path"])
        self.assertEqual(Path(first["path"]).read_bytes(), b"a" * 100, "第一个文件被覆盖了")
        self.assertEqual(second["name"], "第5章-2.ppt")

    def test_zip_is_expanded_into_one_courseware_per_chapter(self):
        """导入课件包：每章拆成一份独立课件，压缩包本身不留（「待生成」里一章一行）。"""
        payload = make_zip(["课件/第1章 数字媒体技术基础.ppt", "课件/第2章 数字音频处理技术.pptx",
                            "~$第1章.pptx", "__MACOSX/课件/._第1章 数字媒体技术基础.ppt"])
        response = self.upload("整包课件.zip", payload)
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        data = response.get_json()
        self.assertEqual(data["kind"], "zip")
        self.assertEqual(data["name"], "整包课件.zip")
        names = [f["name"] for f in data["files"]]
        self.assertEqual(names, ["第1章 数字媒体技术基础.ppt", "第2章 数字音频处理技术.pptx"])
        self.assertTrue(all(f["kind"] == "ppt" for f in data["files"]))
        self.assertEqual(data["path"], data["files"][0]["path"])
        on_disk = sorted(p.name for p in self.import_dir.iterdir())
        self.assertEqual(on_disk, names, "目录层级不要、杂项不要、压缩包不留")
        self.assertEqual((self.import_dir / names[0]).read_bytes(), b"x" * 32)

        listed = self.client.get("/api/imported").get_json()["files"]
        self.assertEqual(sorted(f["name"] for f in listed), names)

    def test_zip_dedups_same_stem_pdfs_when_ppt_present(self):
        """同一压缩包里同时有同名 .pptx/.ppt 和 .pdf 时，优先保留 PPT、跳过同名 PDF；独立 PDF 照常保留。"""
        payload = make_zip([
            "发布版/第1讲 机器学习概述.pptx",
            "发布版/第1讲 机器学习概述.pdf",
            "发布版/第2讲 K近邻法.ppt",
            "发布版/第2讲 K近邻法.PDF",
            "发布版/第3讲 仅PDF讲义.pdf",
        ])
        response = self.upload("发布版.zip", payload)
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        data = response.get_json()
        names = [f["name"] for f in data["files"]]
        self.assertEqual(names, ["第1讲 机器学习概述.pptx", "第2讲 K近邻法.ppt", "第3讲 仅PDF讲义.pdf"])
        self.assertEqual(data["skippedDuplicatePdfs"], 2)
        self.assertEqual(sorted(p.name for p in self.import_dir.iterdir()), sorted(names))
        self.assertEqual(
            data["catalogCourse"]["chapters"],
            ["第1讲 机器学习概述", "第2讲 K近邻法", "第3讲 仅PDF讲义"],
        )

    def test_same_zip_twice_does_not_duplicate(self):
        payload = make_zip(["第1章.ppt"])
        self.upload("包.zip", payload)
        data = self.upload("包.zip", payload).get_json()
        self.assertEqual([f["name"] for f in data["files"]], ["第1章.ppt"])
        self.assertEqual(sorted(p.name for p in self.import_dir.iterdir()), ["第1章.ppt"])

    def test_zip_without_slides_is_rejected_and_removed(self):
        response = self.upload("空包.zip", make_zip([]))
        self.assertEqual(response.status_code, 400)
        self.assertIn("没有", response.get_json()["message"])
        self.assertEqual(list(self.import_dir.iterdir()), [], "压缩包不该留下")

    def test_broken_zip_is_rejected_and_removed(self):
        response = self.upload("坏的.zip", b"not a zip at all")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(self.import_dir.iterdir()), [])

    def test_chapter_already_generated_elsewhere_is_not_pending(self):
        """包里的第 5 章早就从别处（data/ppt.zip）生成过：同名的课就在，不再列进「待生成」。"""
        out = self.root / "output"
        (out / "第5章 视频").mkdir(parents=True)
        with mock.patch.object(server.paths, "DEFAULT_OUT_DIR", out):
            self.upload("包.zip", make_zip(["第5章 视频.ppt", "第6章 动画.ppt"]))
            listed = {f["name"]: f for f in self.client.get("/api/imported").get_json()["files"]}
        self.assertTrue(listed["第5章 视频.ppt"]["generated"])
        self.assertEqual(listed["第5章 视频.ppt"]["courseId"], "第5章 视频")
        self.assertFalse(listed["第6章 动画.ppt"]["generated"])

    def test_leftover_zip_from_old_version_is_expanded_at_startup(self):
        self.import_dir.mkdir()
        (self.import_dir / "ppt.zip").write_bytes(make_zip(["第1章.ppt", "第2章.ppt"]))
        used = self.import_dir / "用过的.zip"
        used.write_bytes(make_zip(["第3章.ppt"]))
        with mock.patch.object(server, "_job_sources", lambda: {"第3章": str(used)}):
            server._expand_leftover_zips()
        self.assertEqual(sorted(p.name for p in self.import_dir.iterdir()),
                         ["用过的.zip", "第1章.ppt", "第2章.ppt"], "被课程用作源文件的包不动")

    def _tar_archive(self, fmt: str) -> bytes:
        """用系统 tar 造一个 tar.gz / 7z：里面两章 PPT（一个在子目录、扩展名大写）和一份说明。"""
        import subprocess

        tar = server._tar_exe()
        if not tar:
            self.skipTest("本机没有 tar")
        src = self.root / "src"
        (src / "课件" / "下册").mkdir(parents=True)
        (src / "课件" / "第1章 媒体.ppt").write_bytes(b"a" * 10)
        (src / "课件" / "下册" / "第2章 音频.PPTX").write_bytes(b"b" * 20)
        (src / "课件" / "说明.docx").write_bytes(b"not a slide")
        out = self.root / f"pack.{fmt}"
        args = [tar, "-czf", str(out)] if fmt == "tar.gz" else [tar, "--format", "7zip", "-cf", str(out)]
        done = subprocess.run(args + ["课件"], cwd=src, capture_output=True)
        if done.returncode != 0:
            self.skipTest(f"本机 tar 造不了 {fmt}")
        return out.read_bytes()

    def test_other_archive_formats_keep_only_the_slides(self):
        for fmt in ("tar.gz", "7z"):
            with self.subTest(fmt=fmt):
                payload = self._tar_archive(fmt)
                response = self.upload(f"课件包.{fmt}", payload)
                self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
                data = response.get_json()
                self.assertEqual(data["name"], f"课件包.{fmt}")
                self.assertEqual([f["name"] for f in data["files"]], ["第1章 媒体.ppt", "第2章 音频.PPTX"])
                self.assertEqual(sorted(p.name for p in self.import_dir.iterdir()),
                                 ["第1章 媒体.ppt", "第2章 音频.PPTX"], "说明文档、临时目录、压缩包都不留")
                for f in list(self.import_dir.iterdir()):
                    f.unlink()
                import shutil
                shutil.rmtree(self.root / "src")

    def test_unknown_archive_format_is_rejected(self):
        response = self.upload("课件.cab", b"MSCF")
        self.assertEqual(response.status_code, 400)
        self.assertIn(".7z", response.get_json()["message"])

    def test_broken_7z_is_rejected_and_cleaned_up(self):
        if not server._tar_exe():
            self.skipTest("本机没有 tar")
        response = self.upload("坏的.7z", b"definitely not 7z")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(self.import_dir.iterdir()), [])

    def test_missing_file_is_400(self):
        response = self.client.post("/api/import", data={}, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 400)

    def test_oversize_is_rejected_and_cleaned_up(self):
        with mock.patch.object(server, "MAX_IMPORT_MB", 0.001):
            response = self.upload("大文件.pptx", b"x" * 5000)
        self.assertEqual(response.status_code, 413)
        leftovers = list(self.import_dir.glob("*")) if self.import_dir.exists() else []
        self.assertEqual(leftovers, [], f"超限的文件没删干净：{leftovers}")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestImportLocalPath(ImportTestCase):
    """桌面壳里把 PPT 拖进窗口：壳拿得到完整路径，按路径复制一份进来。"""

    def _post(self, path):
        return self.client.post("/api/import/local", json={"path": str(path)})

    def test_copies_without_touching_the_original(self):
        source = self.root / "老师的课件" / "第3章 图像.pptx"
        source.parent.mkdir()
        source.write_bytes(b"PK" + b"x" * 100)
        response = self._post(source)
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        data = response.get_json()
        self.assertEqual(data["name"], "第3章 图像.pptx")
        self.assertTrue((self.import_dir / "第3章 图像.pptx").is_file())
        self.assertTrue(source.is_file(), "原文件不能被移走")
        # 再拖完全相同的一份：直接复用原文件，不生成无意义的 -2 副本
        self.assertEqual(self._post(source).get_json()["name"], "第3章 图像.pptx")
        # 内容修改后再拖同名文件：不覆盖，另存为 -2
        source.write_bytes(b"PK" + b"y" * 160)
        self.assertEqual(self._post(source).get_json()["name"], "第3章 图像-2.pptx")

    def test_rejections(self):
        txt = self.root / "说明.txt"
        txt.write_text("x", encoding="utf-8")
        self.assertEqual(self._post(txt).status_code, 400)
        self.assertEqual(self._post("相对/路径.ppt").status_code, 400)
        self.assertEqual(self._post(self.root / "不存在.ppt").status_code, 404)
        self.assertEqual(self._post(self.root).status_code, 404)          # 目录不是文件

    def test_size_limit(self):
        big = self.root / "大.ppt"
        big.write_bytes(b"x" * 2048)
        with mock.patch.object(server, "MAX_IMPORT_MB", 0.001):
            self.assertEqual(self._post(big).status_code, 413)
        self.assertFalse(self.import_dir.exists() and any(self.import_dir.iterdir()))

    def test_zip_by_path_is_expanded_and_original_kept(self):
        source = self.root / "课件包.zip"
        source.write_bytes(make_zip(["第1章.ppt", "第2章.ppt"]))
        data = self._post(source).get_json()
        self.assertEqual([f["name"] for f in data["files"]], ["第1章.ppt", "第2章.ppt"])
        self.assertTrue(source.is_file(), "老师自己的压缩包不能动")
        self.assertFalse((self.import_dir / "课件包.zip").exists())


class TestCatalog(ImportTestCase):
    """课程清单：一门课程装几章课件。导入压缩包 = 新建一门课程，单个 PPT 可以指定放进哪门课。"""

    def catalog(self):
        return self.client.get("/api/catalog").get_json()

    def test_zip_import_creates_a_course_with_all_chapters(self):
        data = self.upload("数字媒体技术.zip", make_zip(["第2章 音频.ppt", "第10章 综合.ppt", "第1章 基础.pptx"])).get_json()
        self.assertEqual(data["catalogCourse"]["name"], "数字媒体技术")
        listing = self.catalog()
        self.assertEqual(len(listing["courses"]), 1)
        self.assertEqual(listing["courses"][0]["chapters"], ["第1章 基础", "第2章 音频", "第10章 综合"], "按章号排，不按字符串")
        self.assertEqual(listing["unassigned"], [])

    def test_single_ppt_goes_to_chosen_course_or_unassigned(self):
        course = self.client.post("/api/catalog/courses", json={"name": "大数据"}).get_json()["course"]
        self.upload("第3章 图像.pptx")
        self.client.post("/api/import", data={"file": (io.BytesIO(b"x"), "第4章 视频.pptx"), "courseId": course["id"]},
                         content_type="multipart/form-data")
        listing = self.catalog()
        self.assertEqual(listing["courses"][0]["chapters"], ["第4章 视频"])
        self.assertEqual(listing["unassigned"], ["第3章 图像"])

    def test_zip_into_existing_course(self):
        course = self.client.post("/api/catalog/courses", json={"name": "大数据"}).get_json()["course"]
        source = self.root / "课件包.zip"
        source.write_bytes(make_zip(["第1章.ppt", "第2章.ppt"]))
        data = self.client.post("/api/import/local", json={"path": str(source), "courseId": course["id"]}).get_json()
        self.assertEqual(data["catalogCourse"]["id"], course["id"])
        listing = self.catalog()
        self.assertEqual(len(listing["courses"]), 1, "指定了课程就不再按包名新建")
        self.assertEqual(listing["courses"][0]["chapters"], ["第1章", "第2章"])

    def test_same_courseware_imported_into_two_courses_is_isolated(self):
        first = self.client.post("/api/catalog/courses", json={"name": "课程甲"}).get_json()["course"]
        second = self.client.post("/api/catalog/courses", json={"name": "课程乙"}).get_json()["course"]
        content = b"same source bytes"

        self.client.post(
            "/api/import",
            data={"file": (io.BytesIO(content), "第1章.ppt"), "courseId": first["id"]},
            content_type="multipart/form-data",
        )
        duplicate = self.client.post(
            "/api/import",
            data={"file": (io.BytesIO(content), "第1章.ppt"), "courseId": second["id"]},
            content_type="multipart/form-data",
        )
        self.assertEqual(duplicate.status_code, 201, duplicate.get_data(as_text=True))
        self.assertEqual(duplicate.get_json()["chapterId"], "第1章-副本")

        listing = self.catalog()
        by_name = {item["name"]: item["chapters"] for item in listing["courses"]}
        self.assertEqual(by_name["课程甲"], ["第1章"])
        self.assertEqual(by_name["课程乙"], ["第1章-副本"])
        self.assertEqual(
            sorted(path.name for path in self.import_dir.iterdir()),
            ["第1章-副本.ppt", "第1章.ppt"],
        )
        self.assertEqual((self.import_dir / "第1章.ppt").read_bytes(), content)
        self.assertEqual((self.import_dir / "第1章-副本.ppt").read_bytes(), content)

    def test_assign_rename_and_delete_course(self):
        self.upload("第1章.ppt")
        self.upload("第2章.ppt")
        created = self.client.post("/api/catalog/courses", json={"name": "  多媒体  ", "chapters": ["第1章"]})
        self.assertEqual(created.status_code, 201)
        cid = created.get_json()["course"]["id"]
        self.assertEqual(created.get_json()["course"]["name"], "多媒体")
        listing = self.client.post("/api/catalog/assign", json={"chapters": ["第2章"], "courseId": cid}).get_json()
        self.assertEqual(listing["courses"][0]["chapters"], ["第1章", "第2章"])
        listing = self.client.post(f"/api/catalog/courses/{cid}", json={"name": "多媒体技术"}).get_json()
        self.assertEqual(listing["courses"][0]["name"], "多媒体技术")
        listing = self.client.post("/api/catalog/assign", json={"chapters": ["第1章"], "courseId": ""}).get_json()
        self.assertEqual(listing["unassigned"], ["第1章"])
        listing = self.client.post(f"/api/catalog/courses/{cid}/delete").get_json()
        self.assertEqual(listing["courses"], [])
        self.assertEqual(listing["unassigned"], ["第1章", "第2章"], "删课程只删分组，章还在")
        self.assertTrue((self.import_dir / "第2章.ppt").is_file())

    def test_delete_catalog_course_cascade_moves_all_chapters_and_sources(self):
        course = self.client.post("/api/catalog/courses", json={"name": "机器学习"}).get_json()["course"]
        first = self.client.post(
            "/api/import",
            data={"file": (io.BytesIO(b"first"), "第1章.pptx"), "courseId": course["id"]},
            content_type="multipart/form-data",
        ).get_json()
        second = self.client.post(
            "/api/import",
            data={"file": (io.BytesIO(b"second"), "第2章.pptx"), "courseId": course["id"]},
            content_type="multipart/form-data",
        ).get_json()
        generated = self.root / "output" / first["chapterId"]
        generated.mkdir(parents=True)
        (generated / "report.json").write_text("{}", encoding="utf-8")

        response = self.client.post(f"/api/catalog/courses/{course['id']}/delete-cascade")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["failed"], [])
        self.assertEqual({item["id"] for item in payload["deleted"]}, {first["chapterId"], second["chapterId"]})
        self.assertEqual(payload["catalog"]["courses"], [])
        self.assertEqual(payload["catalog"]["unassigned"], [])
        self.assertFalse(generated.exists())
        self.assertFalse((self.import_dir / "第1章.pptx").exists())
        self.assertFalse((self.import_dir / "第2章.pptx").exists())
        for item in payload["deleted"]:
            moved = Path(item["movedTo"])
            self.assertTrue(moved.exists())
            self.assertTrue((moved / server.IMPORTED_SOURCE_DIR).exists())

    def test_same_courseware_imported_to_unassigned_is_isolated_from_existing_course(self):
        course = self.client.post("/api/catalog/courses", json={"name": "机器学习"}).get_json()["course"]
        content = b"same slide bytes"
        self.client.post(
            "/api/import",
            data={"file": (io.BytesIO(content), "第1讲.pdf"), "courseId": course["id"]},
            content_type="multipart/form-data",
        )
        unassigned = self.upload("第1讲.pdf", content)
        self.assertEqual(unassigned.status_code, 201, unassigned.get_data(as_text=True))
        self.assertEqual(unassigned.get_json()["chapterId"], "第1讲-副本")
        listing = self.catalog()
        self.assertEqual(listing["courses"][0]["chapters"], ["第1讲"])
        self.assertEqual(listing["unassigned"], ["第1讲-副本"])

    def test_delete_cascade_on_duplicate_course_preserves_original_course(self):
        first = self.client.post("/api/catalog/courses", json={"name": "机器学习"}).get_json()["course"]
        second = self.client.post("/api/catalog/courses", json={"name": "test"}).get_json()["course"]
        content = b"shared lecture pdf"
        self.client.post(
            "/api/import",
            data={"file": (io.BytesIO(content), "第1讲.pdf"), "courseId": first["id"]},
            content_type="multipart/form-data",
        )
        dup = self.client.post(
            "/api/import",
            data={"file": (io.BytesIO(content), "第1讲.pdf"), "courseId": second["id"]},
            content_type="multipart/form-data",
        ).get_json()
        self.assertEqual(dup["chapterId"], "第1讲-副本")

        res = self.client.post(f"/api/catalog/courses/{second['id']}/delete-cascade")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        body = res.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["failed"], [])
        self.assertTrue((self.import_dir / "第1讲.pdf").is_file(), "原课程源文件不能被删")
        self.assertFalse((self.import_dir / "第1讲-副本.pdf").exists(), "被删课程副本应移入回收站")
        self.assertEqual(body["catalog"]["courses"][0]["chapters"], ["第1讲"])

    def test_delete_cascade_moves_orphan_exam_file_to_trash(self):
        from lectio import exams as exams_mod

        course = self.client.post("/api/catalog/courses", json={"name": "期末课"}).get_json()["course"]
        exam_file = exams_mod.course_exam_file(course["id"])
        exam_file.parent.mkdir(parents=True, exist_ok=True)
        exam_file.write_text('{"exams":[{"id":"e1"}]}', encoding="utf-8")

        res = self.client.post(f"/api/catalog/courses/{course['id']}/delete-cascade")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertFalse(exam_file.exists(), "删除课程后孤儿试卷文件应被移入回收目录")

    def test_unassigned_course_scope_dirs_returns_all_unassigned_chapters(self):
        out = self.root / "output"
        (out / "第1章").mkdir(parents=True)
        (out / "第2章").mkdir(parents=True)
        root_title, dirs = server._course_scope_dirs("第1章", out / "第1章", "course")
        self.assertEqual(root_title, "未归类")
        self.assertEqual([cid for cid, _ in dirs], ["第1章", "第2章"])

    def test_rejections(self):
        self.assertEqual(self.client.post("/api/catalog/courses", json={"name": " "}).status_code, 400)
        self.assertEqual(self.client.post("/api/catalog/courses/nope", json={"name": "x"}).status_code, 404)
        self.assertEqual(self.client.post("/api/catalog/courses/nope/delete").status_code, 404)
        self.assertEqual(self.client.post("/api/catalog/assign", json={"chapters": ["不存在"]}).status_code, 404)
        self.upload("第1章.ppt")
        self.assertEqual(
            self.client.post("/api/catalog/assign", json={"chapters": ["第1章"], "courseId": "nope"}).status_code, 404)

    def test_removed_chapter_leaves_the_course(self):
        self.upload("包.zip", make_zip(["第1章.ppt", "第2章.ppt"]))
        with mock.patch.object(server, "_course_busy", return_value=False), \
                mock.patch.object(server.paths, "REPO_ROOT", self.root):
            self.assertEqual(self.client.post("/api/imported/delete", json={"name": "第1章.ppt"}).status_code, 200)
        self.assertEqual(self.catalog()["courses"][0]["chapters"], ["第2章"])
        # 同名的新课件不会自动掉回旧课程
        self.upload("第1章.ppt")
        self.assertEqual(self.catalog()["unassigned"], ["第1章"])


class TestChapterNumber(unittest.TestCase):
    def test_numbers(self):
        import catalog

        self.assertEqual(catalog.chapter_number("第5章 数字视频技术"), 5)
        self.assertEqual(catalog.chapter_number("第十二章 总结"), 12)
        self.assertEqual(catalog.chapter_number("第二十章"), 20)
        self.assertEqual(catalog.chapter_number("04《大数据开发项目综合实训》汇报PPT-学生"), 4)
        self.assertIsNone(catalog.chapter_number("绪论"))
