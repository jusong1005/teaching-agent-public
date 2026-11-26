请基于以下讲义内容生成试题。
{blocks}
{knowledge}返回 JSON 对象格式：
{{
  "questions": [
    {{
      "type": "single|multiple|judge|blank|short",
      "question": "...",
      "page_number": "...",
      "options": {{"a": "...", "b": "...", "c": "...", "d": "..."}},
      "answer": "a" 或 ["a", "c"] 或 ["空1", "空2"] 或 "参考答案要点...",
      "explanation": "...",
      "knowledge_points": ["...", "..."]
    }}
  ],
  "summary": "本章核心要点简要总结"
}}
仅输出 JSON。

讲义内容：
{notes}