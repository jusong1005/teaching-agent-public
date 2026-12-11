"""测试新版习题判重（2-gram / 答案联合 / 跨题型 / 云端 Embedding 缓存与降级）以及 AI 历史目录与批量删除接口。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from lectio import exercises as ex  # noqa: E402
from lectio import paths as paths_mod  # noqa: E402
from lectio import store as store_mod  # noqa: E402

try:
    from test_server import HAS_FLASK, ServerTestCase, server
except ImportError:  # pragma: no cover
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]


class TestExerciseDedupUpgrade(unittest.TestCase):
    def test_boilerplate_stripped_bigram_catches_reordered_stem(self):
        a = "下列关于Python列表和元组可变性差异的说法正确的是？"
        b = "关于Python元组和列表的可变性差异，以下说法正确的是？"
        self.assertTrue(ex.is_near_duplicate_stem(a, b, same_kind=True))

    def test_negation_and_code_signature_still_protected(self):
        a = "下列关于Python列表和元组可变性差异的说法正确的是？"
        b = "下列关于Python列表和元组可变性差异的说法错误的是？"
        self.assertFalse(ex.is_near_duplicate_stem(a, b, same_kind=True))

        c1 = "执行以下代码 x = [1, 2, 3]; print(x[1]) 的输出结果是什么？"
        c2 = "执行以下代码 x = [1, 2, 3]; print(x[2]) 的输出结果是什么？"
        self.assertFalse(ex.is_near_duplicate_stem(c1, c2, same_kind=True))

    def test_cross_kind_catches_same_answer_but_protects_distinct_answers(self):
        # 单选与填空考同一句话且答案相同 → 拦截
        s_stem = "在Python数据结构中，属于不可变有序序列容器类型的是哪一项？"
        b_stem = "在Python数据结构中，属于不可变有序序列容器类型的是____。"
        self.assertTrue(
            ex.is_near_duplicate_stem(
                s_stem, b_stem, same_kind=False, candidate_answer="元组tuple", existing_answer="元组tuple"
            )
        )
        # 单选与多选题干接近但答案完全不同 → 保护不误杀
        m1 = "围绕采样定理考查的单选题第1题是什么？"
        m2 = "围绕采样定理考查的多选题第1题是什么？"
        self.assertFalse(
            ex.is_near_duplicate_stem(
                m1, m2, same_kind=False, candidate_answer="选项乙", existing_answer="选项甲 选项丙"
            )
        )

    def test_semantic_dedup_pool_uses_cache_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(paths_mod, "STATE_DIR", Path(tmp)):
                store_mod._INIT_CACHE.clear()
                existing = [
                    {
                        "type": "single",
                        "question": "递归函数必须具备什么条件才能避免无限递归？",
                        "options": {"a": "终止条件", "b": "全局变量"},
                        "answer": "a",
                    }
                ]
                candidates = [
                    {
                        "type": "single",
                        "question": "编写递归程序时防止死循环的核心要素是什么？",
                        "options": {"a": "递归出口", "b": "循环计数器"},
                        "answer": "a",
                    },
                    {
                        "type": "single",
                        "question": "字典底层通常采用什么数据结构实现快速查找？",
                        "options": {"a": "哈希表", "b": "链表"},
                        "answer": "a",
                    },
                ]

                def fake_fetch(texts, api_key, base_url, model, timeout=12.0):
                    out = []
                    for t in texts:
                        if "递归" in t:
                            out.append([1.0, 0.0, 0.0])
                        else:
                            out.append([0.0, 1.0, 0.0])
                    return out

                with (
                    mock.patch.object(
                        ex._providers,
                        "resolve_embedding",
                        return_value=("sk-test", "https://dashscope.aliyuncs.com/compatible-mode/v1", "text-embedding-v3"),
                    ),
                    mock.patch.object(ex, "_fetch_embeddings", side_effect=fake_fetch) as mocked_fetch,
                ):
                    pool = ex._SemanticDedupPool(existing, enabled=True)
                    kept = pool.filter_unique(candidates)
                    self.assertEqual(len(kept), 1)
                    self.assertIn("字典", kept[0]["question"])
                    first_calls = mocked_fetch.call_count

                    # 第二次相同题干应直接命中本地 SQLite 向量缓存，不再发网络请求
                    pool2 = ex._SemanticDedupPool(existing, enabled=True)
                    kept2 = pool2.filter_unique(candidates)
                    self.assertEqual(len(kept2), 1)
                    self.assertEqual(mocked_fetch.call_count, first_calls)

                # 无支持向量接口的服务商时静默降级，不丢题不报错
                with mock.patch.object(ex._providers, "resolve_embedding", return_value=None):
                    pool_off = ex._SemanticDedupPool(existing, enabled=True)
                    self.assertFalse(pool_off.active)
                    self.assertEqual(len(pool_off.filter_unique(candidates)), 2)


@unittest.skipUnless(HAS_FLASK, "Flask 未安装")
class TestSessionsAndBatchDeleteApi(ServerTestCase):
    def test_assistant_sessions_list_and_batch_delete(self):
        store_mod.add_assistant_message("ch:第1章::s1", "user", "解释列表与元组的区别", mode="ask")
        store_mod.add_assistant_message("ch:第1章::s1", "assistant", "列表可变，元组不可变", mode="ask")
        store_mod.add_assistant_message("ch:第1章::s2", "user", "给研究生补一个前沿案例", mode="ask")
        store_mod.add_assistant_message("ch:第2章::s3", "user", "帮我改写第2页讲稿", mode="rewrite")

        r1 = self.client.get("/api/assistant/sessions?chapter=第1章&mode=ask")
        self.assertEqual(r1.status_code, 200)
        sessions = r1.get_json()["sessions"]
        self.assertEqual(len(sessions), 2)
        self.assertTrue(all(s["chapterId"] == "第1章" for s in sessions))

        r_del = self.client.post(
            "/api/assistant/sessions/delete",
            json={"scopes": ["ch:第1章::s1", "ch:第1章::s2"]},
        )
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(r_del.get_json()["deleted"], 3)

        r_after = self.client.get("/api/assistant/sessions?chapter=第1章&mode=ask")
        self.assertEqual(r_after.get_json()["sessions"], [])

        # 第2章的记录互不干扰
        r_ch2 = self.client.get("/api/assistant/sessions?chapter=第2章")
        self.assertEqual(len(r_ch2.get_json()["sessions"]), 1)

    def test_assistant_session_rename_pin_and_export(self):
        store_mod.add_assistant_message("ch:第1章::a", "user", "旧问题", mode="ask")
        store_mod.add_assistant_message("ch:第1章::a", "assistant", "旧回答", mode="ask")
        store_mod.add_assistant_message("ch:第1章::b", "user", "新问题", mode="ask")

        r_meta = self.client.post(
            "/api/assistant/sessions/meta",
            json={"scope": "ch:第1章::a", "title": "重点延伸笔记", "pinned": True},
        )
        self.assertEqual(r_meta.status_code, 200)

        sessions = self.client.get("/api/assistant/sessions?chapter=第1章&mode=ask").get_json()["sessions"]
        self.assertEqual(sessions[0]["scope"], "ch:第1章::a")
        self.assertEqual(sessions[0]["title"], "重点延伸笔记")
        self.assertTrue(sessions[0]["pinned"])

        r_exp = self.client.get("/api/assistant/sessions/export?scope=ch:第1章::a")
        self.assertEqual(r_exp.status_code, 200)
        body = r_exp.get_data(as_text=True)
        self.assertIn("# 重点延伸笔记", body)
        self.assertIn("旧问题", body)
        self.assertIn("旧回答", body)

    def test_exercises_batch_delete_across_chapters(self):
        c1 = self.out_root / "第1章"
        c2 = self.out_root / "第2章"
        c1.mkdir(parents=True, exist_ok=True)
        c2.mkdir(parents=True, exist_ok=True)
        ex.save(
            c1,
            {
                "summary": "",
                "questions": [
                    {"id": "q1", "type": "single", "question": "题1", "options": {"a": "A", "b": "B"}, "answer": "a", "reviewed": False},
                    {"id": "q2", "type": "single", "question": "题2", "options": {"a": "A", "b": "B"}, "answer": "b", "reviewed": True},
                ],
            },
        )
        ex.save(
            c2,
            {
                "summary": "",
                "questions": [
                    {"id": "q3", "type": "judge", "question": "题3", "options": {"a": "正确", "b": "错误"}, "answer": "a", "reviewed": False},
                ],
            },
        )

        resp = self.client.post(
            "/api/exercises/batch-delete",
            json={"items": [{"chapterId": "第1章", "id": "q1"}, {"chapterId": "第2章", "id": "q3"}]},
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.get_json()["deleted"], 2)
        self.assertEqual([q["id"] for q in ex.load(c1)["questions"]], ["q2"])
        self.assertEqual(ex.load(c2)["questions"], [])


if __name__ == "__main__":
    unittest.main()
