"""纯 Python 免 Office 解析老式二进制 `.ppt`（OLE2）与预检 `pages.json` 字段单测。

不启动任何 PowerPoint / WPS / LibreOffice 进程：凡是会碰到外部渲染器的入口全部打桩拦截。
"""

from __future__ import annotations

import json
import math
import struct
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _p in (_BACKEND / "src", _BACKEND):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import io as ta_io  # noqa: E402
from lectio import paths  # noqa: E402
from lectio import ppt as ta_ppt  # noqa: E402
from lectio.models import Slide  # noqa: E402

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ENDOFCHAIN = 0xFFFFFFFE
FREESECT = 0xFFFFFFFF
FATSECT = 0xFFFFFFFD


# ================================================================ 最小 OLE2 与 PPT 记录构造器

def ppt_rec(ver: int, inst: int, rec_type: int, payload: bytes = b"") -> bytes:
    ver_inst = ((inst & 0x0FFF) << 4) | (ver & 0x000F)
    return struct.pack("<HHI", ver_inst, rec_type, len(payload)) + payload


def text_chars_atom(text: str) -> bytes:
    return ppt_rec(0, 0, 0x0FA0, text.encode("utf-16-le"))


def text_bytes_atom(raw: bytes) -> bytes:
    return ppt_rec(0, 0, 0x0FA8, raw)


def slide_persist_atom(persist_id: int, slide_id: int = 256) -> bytes:
    return ppt_rec(0, 0, 0x03F3, struct.pack("<IIiII", persist_id, 0, 0, slide_id, 0))


def persist_dir_atom(entries: list[tuple[int, list[int]]]) -> bytes:
    chunks: list[bytes] = []
    for base_pid, offsets in entries:
        info = ((len(offsets) & 0x0FFF) << 20) | (base_pid & 0x000FFFFF)
        chunks.append(struct.pack(f"<I{len(offsets)}I", info, *offsets))
    return ppt_rec(0, 0, 0x1772, b"".join(chunks))


def user_edit_atom(last_edit_off: int, pdir_off: int, doc_pid: int = 1) -> bytes:
    payload = struct.pack("<iHBBIIIII", 256, 0, 0, 3, last_edit_off, pdir_off, doc_pid, 10, 1)
    return ppt_rec(0, 0, 0x0FF5, payload)


def current_user_stream(edit_off: int, encrypted: bool = False) -> bytes:
    token = 0xF3D1C4DF if encrypted else 0xE391C05F
    payload = struct.pack("<IIIIHBB", 20, token, edit_off, 4, 0, 0, 3) + b"user"
    return ppt_rec(0, 0, 0x0FF6, payload)


def make_slide_container(drawing_texts: list[bytes]) -> bytes:
    """构造带 `PPDrawing (0x040C)` -> `DgContainer` -> `SpgrContainer` -> `SpContainer` -> `EscherTextbox (0xF00D)` 的 Slide (0x03EE)。"""
    shapes: list[bytes] = []
    for atom in drawing_texts:
        tb = ppt_rec(0xF, 0, 0xF00D, ppt_rec(0, 0, 0x0F9F, struct.pack("<I", 4)) + atom)
        shapes.append(ppt_rec(0xF, 0, 0xF004, tb))
    spgr = ppt_rec(0xF, 0, 0xF003, b"".join(shapes))
    dg = ppt_rec(0xF, 0, 0xF002, spgr)
    ppdrawing = ppt_rec(0xF, 0, 0x040C, dg)
    return ppt_rec(0xF, 0, 0x03EE, ppdrawing)


def build_ole_cfb(streams: dict[str, bytes], *, version: int = 3, mini_cutoff: int = 4096) -> bytes:
    """用纯标准库构造最小合法 OLE2 复合文档（支持 v3 512B 与 v4 4096B 扇区、MiniStream 与常规流）。"""
    sec_shift = 9 if version == 3 else 12
    sec_size = 1 << sec_shift
    mini_shift = 6
    mini_size = 1 << mini_shift
    major_ver = 3 if version == 3 else 4

    mini_chunks: list[bytes] = []
    minifat: list[int] = []
    regular_streams: list[tuple[str, bytes, bool]] = []  # (name, data, is_mini)
    mini_starts: dict[str, int] = {}

    for name, raw in streams.items():
        if 0 < len(raw) < mini_cutoff:
            n_mini = math.ceil(len(raw) / mini_size)
            start_m = len(minifat)
            mini_starts[name] = start_m
            for i in range(n_mini):
                minifat.append(start_m + i + 1 if i + 1 < n_mini else ENDOFCHAIN)
            mini_chunks.append(raw.ljust(n_mini * mini_size, b"\x00"))
            regular_streams.append((name, raw, True))
        else:
            regular_streams.append((name, raw, False))

    mini_stream_bytes = b"".join(mini_chunks)

    sectors: list[bytes] = []
    fat: list[int] = []

    def alloc_chain(blob: bytes) -> int:
        if not blob:
            return ENDOFCHAIN
        n_sec = math.ceil(len(blob) / sec_size)
        first = len(sectors)
        padded = blob.ljust(n_sec * sec_size, b"\x00")
        for i in range(n_sec):
            sectors.append(padded[i * sec_size : (i + 1) * sec_size])
            fat.append(first + i + 1 if i + 1 < n_sec else ENDOFCHAIN)
        return first

    # 1) Root Entry 的 MiniStream 数据扇区
    root_start = alloc_chain(mini_stream_bytes) if mini_stream_bytes else ENDOFCHAIN

    # 2) MiniFAT 扇区
    if minifat:
        mf_bytes = struct.pack(f"<{len(minifat)}I", *minifat)
        first_minifat = alloc_chain(mf_bytes)
        num_minifat = math.ceil(len(mf_bytes) / sec_size)
    else:
        first_minifat = ENDOFCHAIN
        num_minifat = 0

    # 3) 常规大流扇区
    stream_starts: dict[str, int] = {}
    for name, raw, is_mini in regular_streams:
        if not raw:
            stream_starts[name] = ENDOFCHAIN
        elif is_mini:
            stream_starts[name] = mini_starts[name]
        else:
            stream_starts[name] = alloc_chain(raw)

    # 4) 目录项（128B × N）：0 = Root Entry，1..K = 各流（串成线性右子树方便红黑树遍历）
    def pack_dir_entry(name: str, obj_type: int, left_id: int, right_id: int,
                       child_id: int, start_sid: int, size: int) -> bytes:
        utf16 = name.encode("utf-16-le") + b"\x00\x00"
        buf = bytearray(128)
        buf[:len(utf16)] = utf16
        struct.pack_into("<HBBIII", buf, 64, len(utf16), obj_type, 1, left_id, right_id, child_id)
        struct.pack_into("<IQ", buf, 116, start_sid, size)
        return bytes(buf)

    dir_items: list[bytes] = [
        pack_dir_entry(
            "Root Entry", 5, FREESECT, FREESECT,
            1 if regular_streams else FREESECT,
            root_start, len(mini_stream_bytes),
        )
    ]
    for idx, (name, raw, _) in enumerate(regular_streams, start=1):
        right_sibling = idx + 1 if idx < len(regular_streams) else FREESECT
        dir_items.append(
            pack_dir_entry(name, 2, FREESECT, right_sibling, FREESECT, stream_starts[name], len(raw))
        )

    dir_bytes = b"".join(dir_items)
    first_dir = alloc_chain(dir_bytes)
    num_dir_secs = math.ceil(len(dir_bytes) / sec_size) if version == 4 else 0

    # 5) FAT 扇区本身放进末尾（支持跨多个 FAT 扇区）
    entries_per_fat = sec_size // 4
    num_fat = max(1, math.ceil((len(fat) + 8) / entries_per_fat))
    while math.ceil((len(fat) + num_fat) / entries_per_fat) > num_fat:
        num_fat += 1

    fat_sids: list[int] = []
    for _ in range(num_fat):
        sid = len(sectors)
        fat_sids.append(sid)
        fat.append(FATSECT)
        sectors.append(b"")  # 占位，下面回填

    total_fat_slots = num_fat * entries_per_fat
    fat_padded = fat + [FREESECT] * (total_fat_slots - len(fat))
    for i, sid in enumerate(fat_sids):
        chunk_vals = fat_padded[i * entries_per_fat : (i + 1) * entries_per_fat]
        sectors[sid] = struct.pack(f"<{entries_per_fat}I", *chunk_vals)

    assert len(fat_sids) <= 109, "单测构造器最多使用头内 109 个 DIFAT 槽位"
    difat_header = fat_sids + [FREESECT] * (109 - len(fat_sids))

    header = bytearray(sec_size)
    header[:8] = OLE2_MAGIC
    struct.pack_into("<HHHHHH", header, 24, 0x003E, major_ver, 0xFFFE, sec_shift, mini_shift, 0)
    struct.pack_into(
        "<IIIIIIIII",
        header,
        40,
        num_dir_secs,
        num_fat,
        first_dir,
        0,
        mini_cutoff,
        first_minifat,
        num_minifat,
        ENDOFCHAIN,
        0,
    )
    struct.pack_into("<109I", header, 76, *difat_header)
    return bytes(header) + b"".join(sectors)


def _forbid_office(*args, **kwargs):
    raise AssertionError("免 Office 路径严禁调用任何渲染引擎或 COM / LibreOffice")


def no_office_patches() -> list:
    return [
        mock.patch.object(ta_ppt, "PowerPointSession", _forbid_office),
        mock.patch.object(ta_ppt, "convert_and_render", _forbid_office),
        mock.patch.object(ta_ppt, "renderer_candidates", _forbid_office),
        mock.patch.object(ta_ppt, "_run_engine", _forbid_office),
        mock.patch.object(ta_ppt, "run_soffice", _forbid_office),
    ]


# ================================================================ 单元测试

class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def apply_patches(self, patches: list) -> None:
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class TestOlePptExtraction(TempCase):
    def _make_standard_ppt(self, path: Path, *, version: int = 3, include_current_user: bool = True) -> Path:
        """构造含母版(inst=1)、正文(inst=0, 2 页)、备注(inst=2)、UTF-16LE、GBK、Latin-1、文本框去重的 .ppt。"""
        # Slide 1 容器 (persistId=2)：含非重复文本框 + 与占位符重复的文本框
        slide1 = make_slide_container([
            text_chars_atom("第一页占位符标题"),            # 与占位符重复，应去重
            text_bytes_atom("第一页GBK文本框".encode("gbk")),
        ])
        # Slide 2 容器 (persistId=3)：含 Latin-1 回退字节 (\xd7 乘号) + 控制字符清洗
        slide2 = make_slide_container([
            text_bytes_atom(b"1024\xd7768=2.26MB"),
            text_chars_atom("行一\r行二\x0b行三\t保留制表\x07"),
        ])

        slwt_master = ppt_rec(
            0xF, 1, 0x0FF0,
            slide_persist_atom(10, 1) + text_chars_atom("母版背景装饰文字不该出现"),
        )
        slwt_slides = ppt_rec(
            0xF, 0, 0x0FF0,
            slide_persist_atom(2, 256) + text_chars_atom("第一页占位符标题")
            + slide_persist_atom(3, 257) + text_chars_atom("1.2 第二页标题"),
        )
        slwt_notes = ppt_rec(
            0xF, 2, 0x0FF0,
            slide_persist_atom(20, 2) + text_chars_atom("演讲者备注文字不该出现"),
        )
        doc_container = ppt_rec(0xF, 0, 0x03E8, slwt_master + slwt_slides + slwt_notes)

        buf = bytearray()
        doc_off = len(buf)
        buf.extend(doc_container)
        s1_off = len(buf)
        buf.extend(slide1)
        s2_off = len(buf)
        buf.extend(slide2)
        pdir_off = len(buf)
        buf.extend(persist_dir_atom([(1, [doc_off, s1_off, s2_off])]))
        ue_off = len(buf)
        buf.extend(user_edit_atom(0, pdir_off, doc_pid=1))

        # 填充到超过 4096B，使 PowerPoint Document 走常规扇区链，Current User (32B) 走 MiniStream
        streams = {"PowerPoint Document": bytes(buf) + b"\x00" * 4200}
        if include_current_user:
            streams["Current User"] = current_user_stream(ue_off)

        path.write_bytes(build_ole_cfb(streams, version=version))
        return path

    def test_is_ole_ppt_and_text_only_supported(self):
        valid_v3 = self._make_standard_ppt(self.root / "v3.ppt", version=3)
        valid_v4 = self._make_standard_ppt(self.root / "v4.PPT", version=4)
        fake_ppt = self.root / "fake.ppt"
        fake_ppt.write_bytes(b"binary ppt")
        not_ppt_ole = self.root / "word.ppt"
        not_ppt_ole.write_bytes(build_ole_cfb({"WordDocument": b"hello" * 1000}))
        truncated = self.root / "short.ppt"
        truncated.write_bytes(OLE2_MAGIC + b"\x00" * 20)

        self.assertTrue(ta_ppt.is_ole_ppt(valid_v3))
        self.assertTrue(ta_ppt.is_ole_ppt(valid_v4))
        self.assertTrue(ta_ppt.text_only_supported(valid_v3))
        self.assertTrue(ta_ppt.text_only_supported(valid_v4))

        self.assertFalse(ta_ppt.is_ole_ppt(fake_ppt))
        self.assertFalse(ta_ppt.text_only_supported(fake_ppt))
        self.assertFalse(ta_ppt.is_ole_ppt(not_ppt_ole))
        self.assertFalse(ta_ppt.is_ole_ppt(truncated))
        self.assertFalse(ta_ppt.is_ole_ppt(self.root / "missing.ppt"))

    def test_extracts_utf16_gbk_latin1_and_skips_masters_and_notes(self):
        ppt_path = self._make_standard_ppt(self.root / "deck.ppt", version=3)
        texts = ta_ppt.extract_text_via_ole_ppt(ppt_path)
        self.assertEqual(len(texts), 2)
        # 第 1 页：占位符 + PPDrawing GBK 文本框，重复文字只出现一次
        self.assertEqual(texts[0], "第一页占位符标题\n第一页GBK文本框")
        # 第 2 页：占位符 + Latin-1 回退 + 换行/控制字符规范化
        self.assertEqual(texts[1], "1.2 第二页标题\n1024×768=2.26MB\n行一\n行二\n行三\t保留制表")
        joined = "\n".join(texts)
        self.assertNotIn("母版背景装饰文字不该出现", joined)
        self.assertNotIn("演讲者备注文字不该出现", joined)

    def test_ole_v4_4096_sector_size_supported(self):
        ppt_path = self._make_standard_ppt(self.root / "deck_v4.ppt", version=4)
        texts = ta_ppt.extract_text_via_ole_ppt(ppt_path)
        self.assertEqual(texts[0], "第一页占位符标题\n第一页GBK文本框")
        self.assertEqual(len(texts), 2)

    def test_incremental_user_edit_chain_merges_persist_directory(self):
        """增量保存：Edit 2 修改第 1 页并新增第 3 页，第 2 页沿用 Edit 1 的 PersistDirectory 映射。"""
        buf = bytearray()

        # ---- Edit 1（旧版）
        s1_old = make_slide_container([text_chars_atom("旧版第一页内容")])
        s2_kept = make_slide_container([text_bytes_atom("沿用旧目录的第二页".encode("cp936"))])
        doc_old = ppt_rec(
            0xF, 0, 0x03E8,
            ppt_rec(0xF, 0, 0x0FF0, slide_persist_atom(2, 256) + slide_persist_atom(3, 257)),
        )
        off_doc_old = len(buf); buf.extend(doc_old)
        off_s1_old = len(buf); buf.extend(s1_old)
        off_s2_kept = len(buf); buf.extend(s2_kept)
        off_pdir1 = len(buf); buf.extend(persist_dir_atom([(1, [off_doc_old, off_s1_old, off_s2_kept])]))
        off_ue1 = len(buf); buf.extend(user_edit_atom(0, off_pdir1, doc_pid=1))

        # ---- Edit 2（新版增量追加：只重映射 pid=1, pid=2, 新增 pid=4；pid=3 不重发）
        s1_new = make_slide_container([text_chars_atom("增量修订后的第一页")])
        s3_added = make_slide_container([text_chars_atom("增量新增的第三页")])
        doc_new = ppt_rec(
            0xF, 0, 0x03E8,
            ppt_rec(
                0xF, 0, 0x0FF0,
                slide_persist_atom(2, 256) + slide_persist_atom(3, 257) + slide_persist_atom(4, 258),
            ),
        )
        off_doc_new = len(buf); buf.extend(doc_new)
        off_s1_new = len(buf); buf.extend(s1_new)
        off_s3_added = len(buf); buf.extend(s3_added)
        off_pdir2 = len(buf); buf.extend(persist_dir_atom([(1, [off_doc_new, off_s1_new]), (4, [off_s3_added])]))
        off_ue2 = len(buf); buf.extend(user_edit_atom(off_ue1, off_pdir2, doc_pid=1))

        ppt_path = self.root / "incremental.ppt"
        ppt_path.write_bytes(build_ole_cfb({
            "PowerPoint Document": bytes(buf),
            "Current User": current_user_stream(off_ue2),
        }))

        texts = ta_ppt.extract_text_via_ole_ppt(ppt_path)
        self.assertEqual(texts, ["增量修订后的第一页", "沿用旧目录的第二页", "增量新增的第三页"])

    def test_falls_back_when_current_user_missing_or_corrupt(self):
        no_cu = self._make_standard_ppt(self.root / "no_cu.ppt", include_current_user=False)
        self.assertEqual(len(ta_ppt.extract_text_via_ole_ppt(no_cu)), 2)

        bad_cu = self.root / "bad_cu.ppt"
        raw_ole = build_ole_cfb({
            "PowerPoint Document": ppt_rec(
                0xF, 0, 0x03E8,
                ppt_rec(0xF, 0, 0x0FF0, slide_persist_atom(2) + text_chars_atom("兜底扫描页")),
            ),
            "Current User": b"corrupted",
        })
        bad_cu.write_bytes(raw_ole)
        self.assertEqual(ta_ppt.extract_text_via_ole_ppt(bad_cu), ["兜底扫描页"])

    def test_invalid_or_corrupt_files_raise_render_error(self):
        bad = self.root / "not_ole.ppt"
        bad.write_bytes(b"plain text")
        with self.assertRaises(ta_ppt.RenderError):
            ta_ppt.extract_text_via_ole_ppt(bad)

        no_doc_container = self.root / "empty_doc.ppt"
        no_doc_container.write_bytes(build_ole_cfb({"PowerPoint Document": b"\x00" * 64}))
        with self.assertRaises(ta_ppt.RenderError):
            ta_ppt.extract_text_via_ole_ppt(no_doc_container)

        encrypted = self.root / "encrypted.ppt"
        encrypted.write_bytes(build_ole_cfb({
            "PowerPoint Document": b"\x00" * 64,
            "Current User": current_user_stream(0, encrypted=True),
        }))
        with self.assertRaises(ta_ppt.RenderError) as ctx:
            ta_ppt.extract_text_via_ole_ppt(encrypted)
        self.assertIn("加密", str(ctx.exception))


class TestPreflightAndRenderBehavior(TempCase):
    def _write_ole_ppt(self, path: Path, slide_texts: list[str]) -> Path:
        buf = bytearray()
        slide_offs: list[int] = []
        sp_records: list[bytes] = []
        for idx, txt in enumerate(slide_texts, start=2):
            slide_offs.append(len(buf))
            buf.extend(make_slide_container([text_chars_atom(txt)]))
            sp_records.append(slide_persist_atom(idx, 255 + idx))
        doc_off = len(buf)
        buf.extend(ppt_rec(0xF, 0, 0x03E8, ppt_rec(0xF, 0, 0x0FF0, b"".join(sp_records))))
        pdir_off = len(buf)
        buf.extend(persist_dir_atom([(1, [doc_off, *slide_offs])]))
        ue_off = len(buf)
        buf.extend(user_edit_atom(0, pdir_off, doc_pid=1))
        path.write_bytes(build_ole_cfb({
            "PowerPoint Document": bytes(buf),
            "Current User": current_user_stream(ue_off),
        }))
        return path

    def test_read_for_preflight_on_ole_ppt_never_calls_convert_and_render(self):
        ppt_path = self._write_ole_ppt(self.root / "第1章.ppt", ["1.1 绪论", "1.2 架构"])
        work = self.root / "work"
        self.apply_patches(no_office_patches())

        pngs, texts = ta_ppt.read_for_preflight(ppt_path, work)
        self.assertEqual(pngs, [])
        self.assertEqual(texts, ["1.1 绪论", "1.2 架构"])
        self.assertFalse(work.exists())

        # 当已有同源且页数一致的缓存 PNG 时直接复用
        ta_ppt.reset_if_source_changed(ppt_path, work)
        (work / "png").mkdir(parents=True)
        for i in (1, 2):
            (work / "png" / f"Slide{i:03d}.png").write_bytes(b"png")
        marker = ta_ppt._read_marker(work)
        ta_ppt._write_marker(work, {**marker, "slides": 2, "renderer": "powerpoint"})

        pngs2, texts2 = ta_ppt.read_for_preflight(ppt_path, work)
        self.assertEqual([p.name for p in pngs2], ["Slide001.png", "Slide002.png"])
        self.assertEqual(texts2, ["1.1 绪论", "1.2 架构"])

    def test_convert_and_render_uses_ole_slide_count_for_timeout_and_keeps_texts_on_lo_fallback(self):
        ppt_path = self._write_ole_ppt(self.root / "第5章.ppt", ["一", "二", "三"])
        work = self.root / "work"
        seen_timeouts: list[int | None] = []

        def fake_timeout(slides):
            seen_timeouts.append(slides)
            return 1.0

        def fake_lo(src, work_dir, width, height, pptx, pngs):
            # 模拟 LibreOffice 只导出 PNG（未生成 .pptx）
            png_dir = Path(work_dir) / "png"
            png_dir.mkdir(parents=True, exist_ok=True)
            out = []
            for i in (1, 2, 3):
                p = png_dir / f"Slide{i:03d}.png"
                p.write_bytes(b"png")
                out.append(p)
            return None, out

        with mock.patch.dict("os.environ", {ta_ppt.RENDERER_ENV: ""}), \
                mock.patch.object(ta_ppt, "renderer_problems",
                                  lambda n: [] if n == "libreoffice" else ["未安装"]), \
                mock.patch.object(ta_ppt, "com_timeout", fake_timeout), \
                mock.patch.object(ta_ppt, "_render_with_libreoffice", fake_lo):
            pngs, texts = ta_ppt.convert_and_render(ppt_path, work)

        self.assertEqual(seen_timeouts, [3], "com_timeout 应拿到准确的 3 页而不是 None")
        self.assertEqual(len(pngs), 3)
        self.assertEqual(texts, ["一", "二", "三"], "即使未产出 .pptx 也保留完整 OLE 文字层")

    def test_powerpoint_session_minimizes_only_newly_launched_window(self):
        class FakeComApp:
            def __init__(self, visible: bool, count: int):
                self.Visible = visible
                self.DisplayAlerts = 0
                self.WindowState = 1
                self.Presentations = types.SimpleNamespace(Count=count)

            def Quit(self):
                pass

        pythoncom = types.SimpleNamespace(CoInitialize=mock.Mock(), CoUninitialize=mock.Mock())

        # 场景 1：新拉起的空白 PowerPoint（watch.pids 非空）→ 最小化 WindowState = 2
        fresh_app = FakeComApp(visible=False, count=0)
        client_fresh = types.SimpleNamespace(Dispatch=mock.Mock(return_value=fresh_app))
        watch = ta_ppt._ComWatch("PowerPoint")
        ta_ppt._local.watch = watch
        try:
            with mock.patch.dict(sys.modules, {
                "pythoncom": pythoncom,
                "win32com": types.SimpleNamespace(client=client_fresh),
                "win32com.client": client_fresh,
            }), mock.patch.object(ta_ppt, "_server_images", return_value={"powerpnt.exe"}), \
                    mock.patch.object(ta_ppt, "_pids_by_image", side_effect=[set(), {9527}]):
                session = ta_ppt.PowerPointSession()
                with session:
                    self.assertFalse(session._already_running)
                    self.assertEqual(fresh_app.WindowState, 2)
        finally:
            ta_ppt._local.watch = None

        # 场景 2：接上老师已经开着的 PowerPoint（watch.pids 为空）→ 不改 WindowState
        existing_app = FakeComApp(visible=True, count=1)
        client_existing = types.SimpleNamespace(Dispatch=mock.Mock(return_value=existing_app))
        watch2 = ta_ppt._ComWatch("PowerPoint")
        ta_ppt._local.watch = watch2
        try:
            with mock.patch.dict(sys.modules, {
                "pythoncom": pythoncom,
                "win32com": types.SimpleNamespace(client=client_existing),
                "win32com.client": client_existing,
            }), mock.patch.object(ta_ppt, "_server_images", return_value={"powerpnt.exe"}), \
                    mock.patch.object(ta_ppt, "_pids_by_image", return_value={1001}):
                session2 = ta_ppt.PowerPointSession()
                with session2:
                    self.assertTrue(session2._already_running)
                    self.assertEqual(existing_app.WindowState, 1)
        finally:
            ta_ppt._local.watch = None


class TestWritePreflightPages(TempCase):
    def test_pages_json_contains_raw_text_and_inferred_section_without_mutating_slides(self):
        slides = [
            Slide(index=1, raw_text="数字媒体技术基础\n封面"),
            Slide(index=2, raw_text="1.1.1 数字媒体的概念\n数字媒体是以二进制形式记录的信息载体。" * 3),
            Slide(index=3, raw_text="续页正文没有显式节号，应沿用上一页节号"),
            Slide(index=4, raw_text="2.3 别的内容", section="预设节号"),
        ]
        out_dir = self.root / "output" / "第1章"
        pages_file = ta_io.write_preflight_pages(slides, out_dir)
        self.assertEqual(pages_file, out_dir / "pages.json")

        # 不破坏调用方传入 Slide 实例原本为空或预设的 section
        self.assertEqual([s.section for s in slides], ["", "", "", "预设节号"])

        data = json.loads(pages_file.read_text(encoding="utf-8"))
        pages = data["pages"]
        self.assertEqual(len(pages), 4)
        self.assertEqual([p["section"] for p in pages], ["未编号", "1.1", "1.1", "预设节号"])
        self.assertEqual([p["raw_text"] for p in pages], [s.raw_text for s in slides])
        for p in pages:
            for required in ("index", "section", "topic", "chars", "needsVision", "image", "hasFigure", "raw_text"):
                self.assertIn(required, p)

        # write_text_only 也同样写出完整字段
        out_dir2 = self.root / "output" / "第1章_text_only"
        ta_io.write_text_only(slides, "第1章", out_dir2)
        data2 = json.loads((out_dir2 / "pages.json").read_text(encoding="utf-8"))
        self.assertEqual([p["section"] for p in data2["pages"]], ["未编号", "1.1", "1.1", "预设节号"])
        self.assertEqual(data2["pages"][1]["raw_text"], slides[1].raw_text)


_REAL_COURSEWARE_ZIP = paths.COURSEWARE_ZIP


@unittest.skipUnless(_REAL_COURSEWARE_ZIP.is_file(), "data/ppt.zip 不存在，跳过真实课件实测")
class TestRealCoursewareZip(TempCase):
    EXPECTED_COUNTS = {
        1: 28,
        2: 37,
        3: 69,
        4: 78,
        5: 39,
        6: 45,
    }

    def test_all_six_chapters_extract_in_milliseconds_without_office(self):
        self.apply_patches(no_office_patches())
        extract_dir = self.root / "extracted"
        total_pages = 0

        for chapter, expected_pages in self.EXPECTED_COUNTS.items():
            ppt_file = ta_io.extract_chapter_from_zip(_REAL_COURSEWARE_ZIP, chapter, extract_dir)
            self.assertTrue(ta_ppt.is_ole_ppt(ppt_file), ppt_file.name)
            self.assertTrue(ta_ppt.text_only_supported(ppt_file), ppt_file.name)

            t0 = time.perf_counter()
            pngs, texts = ta_ppt.read_for_preflight(ppt_file, self.root / f"work_{chapter}")
            elapsed = time.perf_counter() - t0

            self.assertEqual(pngs, [])
            self.assertEqual(len(texts), expected_pages, f"第 {chapter} 章页数应为 {expected_pages}")
            self.assertTrue(all(t.strip() for t in texts), f"第 {chapter} 章所有页面均应提取出非空文字")
            self.assertLess(elapsed, 1.0, f"第 {chapter} 章解析耗时 {elapsed:.3f}s 过慢")
            total_pages += len(texts)

        self.assertEqual(total_pages, 296)


if __name__ == "__main__":
    unittest.main()
