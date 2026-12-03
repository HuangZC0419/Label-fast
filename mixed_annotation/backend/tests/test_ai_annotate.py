"""AI 辅助标注（DeepSeek）服务与接口测试。

全部用例都 mock 掉 HTTP 层（``httpx.MockTransport``）与凭据读取，
**不访问真实 DeepSeek，也不读取仓库根目录的 API.txt**。

覆盖点：
1. JSON 解析：直接对象、```json 围栏、前后夹解释文字、裸数组；
2. 校验：blockId 必须存在、quote 必须在块内、label 必须在项目字典内；
3. 偏移回填：以请求 text 为准，空白差异可容忍，找不到不伪造；
4. 过滤：与已有人工 span 重叠的丢弃、建议之间去重/去重叠；
5. 错误码：无标签 400、无 blocks 400、文件不存在 404、无 key 503、
   上游 5xx 502、超时 504，detail 均为中文且不含 key；
6. 分批与限额：超过 25 块分批、达到建议上限提前停止；
7. few-shot：其它文件的已有标注会作为示例进入 prompt；
8. config：环境变量优先、API.txt 只读首行、文件缺失按未配置处理。
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

import _env  # noqa: F401  # 必须在 config/storage 之前导入

import httpx

import config
import storage
from errors import ServiceError
from services import ai_annotate_service as ai

PROJECT_LABELS = ["试验要求", "材料要求", "判定规则"]
TEST_API_KEY = "sk-test-key-for-unit-tests"

BLOCK_ONE_TEXT = "每组有效试样应不少于5个，并且在23℃±2℃环境下静置24h。"
BLOCK_TWO_TEXT = "材料牌号应采用Q355B，抗拉强度不应低于470MPa。"
# canonical text：块之间用空行分隔，前后带标题与参考文献（不参与标注）。
DOCUMENT_TEXT = f"1 试验方法\n\n{BLOCK_ONE_TEXT}\n\n{BLOCK_TWO_TEXT}\n\n参考文献\n"


def _blocks() -> list[dict]:
    """两个可标注块 + 两个应被跳过的块（heading / image）。"""

    return [
        {
            "id": "b0001",
            "index": 0,
            "type": "heading",
            "text": "试验方法",
            "markdown": "# 试验方法",
            "start": 0,
            "end": 7,
        },
        {
            "id": "b0002",
            "index": 1,
            "type": "paragraph",
            "text": BLOCK_ONE_TEXT,
            "markdown": BLOCK_ONE_TEXT,
        },
        {
            "id": "b0003",
            "index": 2,
            "type": "list",
            "text": BLOCK_TWO_TEXT,
            "markdown": f"- {BLOCK_TWO_TEXT}",
        },
        {
            "id": "b0004",
            "index": 3,
            "type": "image",
            "text": "",
            "markdown": "![](images/a.png)",
        },
    ]


class FakeDeepSeek:
    """替换 httpx 传输层：记录请求，按顺序吐出预设的 content。"""

    def __init__(self, contents: list[str], status_code: int = 200) -> None:
        self.contents = list(contents)
        self.status_code = status_code
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status_code >= 400:
            return httpx.Response(
                self.status_code,
                json={"error": {"message": f"invalid key {TEST_API_KEY}"}},
            )
        content = (
            self.contents.pop(0) if len(self.contents) > 1 else self.contents[0]
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    @property
    def payloads(self) -> list[dict]:
        return [
            json.loads(request.content.decode("utf-8")) for request in self.requests
        ]


class TimeoutDeepSeek:
    """模拟读超时。"""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        raise httpx.ReadTimeout("read timeout", request=request)


def _annotations_payload(annotations: list[dict]) -> str:
    return json.dumps({"annotations": annotations}, ensure_ascii=False)


class AiAnnotateTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="labelfast-ai-")
        root = Path(self._tmp.name)
        self.projects_dir = root / "projects"
        self.index_path = root / "projects.json"
        self._patchers = [
            mock.patch.object(storage, "PROJECTS_DIR", self.projects_dir),
            mock.patch.object(storage, "PROJECTS_INDEX_PATH", self.index_path),
            # 关键：绝不触碰真实 API.txt，凭据读取全部走 patch。
            mock.patch.object(
                ai, "get_deepseek_api_key", return_value=TEST_API_KEY
            ),
        ]
        for patcher in self._patchers:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in reversed(self._patchers):
            patcher.stop()
        self._tmp.cleanup()

    # -- 构造数据 -----------------------------------------------------

    def _project(self, labels: list[str] | None = None) -> dict:
        return storage.create_project(
            f"AI项目-{uuid.uuid4().hex[:6]}",
            list(PROJECT_LABELS if labels is None else labels),
            [],
        )

    def _file(self, project_id: str, name: str = "技术规范.pdf") -> dict:
        meta, _ = storage.create_file(
            project_id,
            name,
            ".pdf",
            source_type="pdf",
            enable_table=True,
            enable_formula=False,
            dpi=200,
        )
        return meta

    def _write_blocks(self, meta: dict, blocks: list[dict] | None = None) -> None:
        storage.atomic_write_json(
            storage.blocks_path(meta),
            {"version": 1, "blocks": _blocks() if blocks is None else blocks},
        )

    def _ready_file(
        self,
        labels: list[str] | None = None,
        blocks: list[dict] | None = None,
    ) -> tuple[dict, dict]:
        project = self._project(labels)
        meta = self._file(project["id"])
        self._write_blocks(meta, blocks)
        return project, meta

    # -- 调用 ---------------------------------------------------------

    def _annotate(self, fake, file_id: str, text: str = DOCUMENT_TEXT) -> dict:
        """以 mock 传输层跑一次 ``annotate_file``（fake 需提供 handler）。"""

        def factory() -> httpx.AsyncClient:
            return httpx.AsyncClient(
                transport=httpx.MockTransport(fake.handler), timeout=5.0
            )

        with mock.patch.object(ai, "_new_async_client", factory):
            return asyncio.run(ai.annotate_file(file_id, text))

    def _client(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:  # pragma: no cover - 依赖缺失时跳过
            self.skipTest("未安装 FastAPI TestClient")

        import app as app_module

        return TestClient(app_module.app)


class SuggestionValidationTests(AiAnnotateTestBase):
    """JSON 解析 + blockId/quote/label 校验 + 偏移回填。"""

    def test_only_valid_suggestions_are_returned_with_offsets(self) -> None:
        _, meta = self._ready_file()
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [
                        {
                            "blockId": "b0002",
                            "quote": BLOCK_ONE_TEXT,
                            "label": "试验要求",
                        },
                        # quote 不在块文本内
                        {
                            "blockId": "b0002",
                            "quote": "不存在的片段内容",
                            "label": "试验要求",
                        },
                        # blockId 不存在
                        {
                            "blockId": "b0099",
                            "quote": BLOCK_TWO_TEXT,
                            "label": "材料要求",
                        },
                        # label 不在项目字典内
                        {
                            "blockId": "b0003",
                            "quote": BLOCK_TWO_TEXT,
                            "label": "不存在的标签",
                        },
                        # heading 块不是候选块，同样按不存在处理
                        {
                            "blockId": "b0001",
                            "quote": "1 试验方法",
                            "label": "试验要求",
                        },
                        {
                            "blockId": "b0003",
                            "quote": BLOCK_TWO_TEXT,
                            "label": "材料要求",
                        },
                    ]
                )
            ]
        )

        result = self._annotate(fake, meta["id"])

        suggestions = result["suggestions"]
        self.assertEqual(len(suggestions), 2)
        self.assertEqual(
            suggestions[0],
            {
                "start": DOCUMENT_TEXT.index(BLOCK_ONE_TEXT),
                "end": DOCUMENT_TEXT.index(BLOCK_ONE_TEXT) + len(BLOCK_ONE_TEXT),
                "text": BLOCK_ONE_TEXT,
                "label": "试验要求",
                "blockId": "b0002",
            },
        )
        second_start = DOCUMENT_TEXT.index(BLOCK_TWO_TEXT)
        second_end = second_start + len(BLOCK_TWO_TEXT)
        self.assertEqual(suggestions[1]["start"], second_start)
        self.assertEqual(suggestions[1]["end"], second_end)
        # text 一律取 canonical 原文切片。
        self.assertEqual(
            suggestions[1]["text"], DOCUMENT_TEXT[second_start:second_end]
        )
        self.assertEqual(
            result["stats"],
            {
                "labels": 3,
                "blocks": 2,  # heading / image 被过滤
                "batches": 1,
                "raw": 6,
                "accepted": 2,
                "skipped_overlap": 0,
            },
        )
        self.assertEqual(result["model"], config.DEEPSEEK_MODEL)
        self.assertGreaterEqual(result["elapsed_ms"], 0)
        # 请求侧：模型、温度、token 上限、response_format、鉴权头。
        payload = fake.payloads[0]
        self.assertEqual(payload["model"], config.DEEPSEEK_MODEL)
        self.assertEqual(payload["temperature"], 0.1)
        self.assertEqual(payload["max_tokens"], 4000)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(
            fake.requests[0].headers["authorization"], f"Bearer {TEST_API_KEY}"
        )
        # prompt 必须带上标签列表与逐字要求。
        user_prompt = payload["messages"][1]["content"]
        for label in PROJECT_LABELS:
            self.assertIn(label, user_prompt)
        self.assertIn("逐字", payload["messages"][0]["content"])
        self.assertIn("[b0002]", user_prompt)

    def test_json_fence_and_prose_are_tolerated(self) -> None:
        _, meta = self._ready_file()
        fenced = (
            "好的，结果如下：\n```json\n"
            + _annotations_payload(
                [{"blockId": "b0003", "quote": BLOCK_TWO_TEXT, "label": "材料要求"}]
            )
            + "\n```\n以上。"
        )

        result = self._annotate(FakeDeepSeek([fenced]), meta["id"])

        self.assertEqual(len(result["suggestions"]), 1)
        self.assertEqual(result["suggestions"][0]["label"], "材料要求")

    def test_bare_array_response_is_accepted(self) -> None:
        _, meta = self._ready_file()
        content = json.dumps(
            [{"blockId": "b0003", "quote": BLOCK_TWO_TEXT, "label": "材料要求"}],
            ensure_ascii=False,
        )

        result = self._annotate(FakeDeepSeek([content]), meta["id"])

        self.assertEqual(len(result["suggestions"]), 1)

    def test_quoted_wrapper_is_stripped(self) -> None:
        _, meta = self._ready_file()
        # 模型给整句再包一层中文引号：去掉包裹后仍应命中。
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [
                        {
                            "blockId": "b0002",
                            "quote": f"“{BLOCK_ONE_TEXT}”",
                            "label": "试验要求",
                        }
                    ]
                )
            ]
        )

        result = self._annotate(fake, meta["id"])

        self.assertEqual(len(result["suggestions"]), 1)
        self.assertEqual(result["suggestions"][0]["text"], BLOCK_ONE_TEXT)

    def test_quote_too_short_is_skipped(self) -> None:
        # 块本身足够长（可参与候选），但模型给的 quote 只有 4 字，低于 5 字下限。
        blocks = [
            {"id": "b0001", "type": "paragraph", "text": "详见附录A中的规定。"},
        ]
        _, meta = self._ready_file(blocks=blocks)
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [{"blockId": "b0001", "quote": "详见附录", "label": "试验要求"}]
                )
            ]
        )

        result = self._annotate(fake, meta["id"], text="详见附录A中的规定。")

        self.assertEqual(result["suggestions"], [])
        self.assertEqual(result["stats"]["raw"], 1)


class OffsetLocationTests(AiAnnotateTestBase):
    """块文本与 canonical text 存在空白差异时的定位行为。"""

    def test_whitespace_difference_is_located_in_canonical_text(self) -> None:
        # 块纯文本保留换行；canonical text 里被渲染成空格/无空格。
        block_text = "材料牌号应采用 Q355B，\n抗拉强度不应低于 470MPa。"
        blocks = [{"id": "b0001", "type": "paragraph", "text": block_text}]
        _, meta = self._ready_file(blocks=blocks)
        canonical = "材料牌号应采用 Q355B，抗拉强度不应低于 470MPa。"
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [
                        {
                            "blockId": "b0001",
                            "quote": "材料牌号应采用 Q355B，\n抗拉强度不应低于 470MPa。",
                            "label": "材料要求",
                        }
                    ]
                )
            ]
        )

        result = self._annotate(fake, meta["id"], text=canonical)

        self.assertEqual(len(result["suggestions"]), 1)
        suggestion = result["suggestions"][0]
        self.assertEqual(suggestion["start"], 0)
        self.assertEqual(suggestion["end"], len(canonical))
        self.assertEqual(suggestion["text"], canonical)

    def test_quote_missing_from_canonical_text_is_dropped(self) -> None:
        _, meta = self._ready_file()
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [{"blockId": "b0002", "quote": BLOCK_ONE_TEXT, "label": "试验要求"}]
                )
            ]
        )

        # 请求文本里根本没有这句话（例如前端换了文档）：不得伪造偏移。
        result = self._annotate(fake, meta["id"], text="完全无关的另一段正文。")

        self.assertEqual(result["suggestions"], [])
        self.assertEqual(result["stats"]["accepted"], 0)


class OverlapAndDedupTests(AiAnnotateTestBase):
    """与已有 span 的重叠过滤 + 建议之间的去重/去重叠。"""

    def test_overlap_with_existing_span_and_duplicates_are_skipped(self) -> None:
        project, meta = self._ready_file()
        first_start = DOCUMENT_TEXT.index(BLOCK_ONE_TEXT)
        storage.save_annotations(
            meta["id"],
            {
                "text": DOCUMENT_TEXT,
                "spans": [
                    {
                        "id": 1,
                        "start": first_start,
                        "end": first_start + len(BLOCK_ONE_TEXT),
                        "label": "试验要求",
                        "text": BLOCK_ONE_TEXT,
                        "blockId": "b0002",
                    }
                ],
                "relations": [],
                "paragraphs": [],
            },
        )
        quote = BLOCK_TWO_TEXT
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [
                        # 与已有人工标注完全重叠
                        {
                            "blockId": "b0002",
                            "quote": BLOCK_ONE_TEXT,
                            "label": "试验要求",
                        },
                        # 同一条建议重复出现两次：只接受第一次
                        {"blockId": "b0003", "quote": quote, "label": "材料要求"},
                        {"blockId": "b0003", "quote": quote, "label": "材料要求"},
                    ]
                )
            ]
        )

        result = self._annotate(fake, meta["id"])

        self.assertEqual(len(result["suggestions"]), 1)
        self.assertEqual(result["suggestions"][0]["text"], quote)
        self.assertEqual(result["stats"]["accepted"], 1)
        self.assertEqual(result["stats"]["skipped_overlap"], 1)
        self.assertEqual(result["stats"]["skipped_duplicate"], 1)
        # 已有人工标注没有被改动。
        self.assertEqual(len(storage.load_annotations(meta["id"])["spans"]), 1)

    def test_same_quote_twice_uses_different_occurrences(self) -> None:
        repeated = "试验温度应为23℃。"
        blocks = [{"id": "b0001", "type": "paragraph", "text": f"{repeated}{repeated}"}]
        _, meta = self._ready_file(blocks=blocks)
        text = f"前言。{repeated}中间。{repeated}"
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [
                        {"blockId": "b0001", "quote": repeated, "label": "试验要求"},
                        {"blockId": "b0001", "quote": repeated, "label": "判定规则"},
                    ]
                )
            ]
        )

        with mock.patch.object(ai, "AI_ANNOTATE_GROUP_MIN_COVERAGE", 0.0), \
             mock.patch.object(ai, "AI_ANNOTATE_GROUP_MIN_CHARS", 1):
            result = self._annotate(fake, meta["id"], text=text)

        self.assertEqual(len(result["suggestions"]), 2)
        starts = [item["start"] for item in result["suggestions"]]
        self.assertEqual(starts, [text.index(repeated), text.rindex(repeated)])

    def test_incomplete_fragment_is_dropped(self) -> None:
        _, meta = self._ready_file()
        # 候选块是完整的两句，模型只截取前半句：覆盖率不足，直接丢弃。
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [
                        {
                            "blockId": "b0003",
                            "quote": "材料牌号应采用Q355B",
                            "label": "材料要求",
                        }
                    ]
                )
            ]
        )

        result = self._annotate(fake, meta["id"])

        self.assertEqual(result["suggestions"], [])
        self.assertEqual(result["stats"]["skipped_incomplete"], 1)


class FewShotTests(AiAnnotateTestBase):
    """已有人工标注会作为 few-shot 示例进入 prompt。"""

    def test_existing_spans_become_examples(self) -> None:
        project = self._project()
        source = self._file(project["id"], "已标注.pdf")
        example_text = "试样应在23℃±2℃环境下静置24h。"
        storage.save_annotations(
            source["id"],
            {
                "text": f"前言。{example_text}",
                "spans": [
                    {
                        "id": 1,
                        "start": 3,
                        "end": 3 + len(example_text),
                        "label": "试验要求",
                        "text": example_text,
                        "blockId": "",
                    }
                ],
                "relations": [],
                "paragraphs": [],
            },
        )
        meta = self._file(project["id"], "待标注.pdf")
        self._write_blocks(meta)
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [{"blockId": "b0002", "quote": BLOCK_ONE_TEXT, "label": "试验要求"}]
                )
            ]
        )

        self._annotate(fake, meta["id"])

        user_prompt = fake.payloads[0]["messages"][1]["content"]
        self.assertIn("已有人工标注示例", user_prompt)
        self.assertIn(f"标签「试验要求」：{example_text}", user_prompt)

    def test_long_example_is_truncated(self) -> None:
        project = self._project()
        source = self._file(project["id"], "超长标注.pdf")
        long_text = "试样应" + "在恒温恒湿箱中静置" * 80
        storage.save_annotations(
            source["id"],
            {
                "text": long_text,
                "spans": [
                    {
                        "id": 1,
                        "start": 0,
                        "end": len(long_text),
                        "label": "试验要求",
                        "text": long_text,
                        "blockId": "",
                    }
                ],
                "relations": [],
                "paragraphs": [],
            },
        )
        meta = self._file(project["id"], "待标注.pdf")
        self._write_blocks(meta)
        fake = FakeDeepSeek([_annotations_payload([])])

        self._annotate(fake, meta["id"])

        user_prompt = fake.payloads[0]["messages"][1]["content"]
        self.assertIn(long_text[: config.AI_ANNOTATE_FEWSHOT_MAX_CHARS], user_prompt)
        self.assertNotIn(
            long_text[: config.AI_ANNOTATE_FEWSHOT_MAX_CHARS + 1], user_prompt
        )


class BatchingTests(AiAnnotateTestBase):
    """分批与建议条数上限。"""

    def _many_blocks(self, count: int) -> list[dict]:
        return [
            {
                "id": f"b{index:04d}",
                "type": "paragraph",
                "text": f"第{index}条：试样数量不应少于{index}个，且应在23℃下静置24h。",
            }
            for index in range(1, count + 1)
        ]

    def test_blocks_are_split_into_batches_by_count(self) -> None:
        blocks = self._many_blocks(30)  # 30 块 > 25 块上限 → 2 批
        _, meta = self._ready_file(blocks=blocks)
        text = "\n\n".join(block["text"] for block in blocks)
        fake = FakeDeepSeek([_annotations_payload([]), _annotations_payload([])])

        result = self._annotate(fake, meta["id"], text=text)

        self.assertEqual(result["stats"]["blocks"], 30)
        self.assertEqual(result["stats"]["batches"], 2)
        self.assertEqual(len(fake.requests), 2)
        first_prompt = fake.payloads[0]["messages"][1]["content"]
        second_prompt = fake.payloads[1]["messages"][1]["content"]
        self.assertIn("[b0001]", first_prompt)
        self.assertNotIn("[b0030]", first_prompt)
        self.assertIn("[b0030]", second_prompt)

    def test_suggestion_limit_stops_further_batches(self) -> None:
        blocks = self._many_blocks(30)
        _, meta = self._ready_file(blocks=blocks)
        text = "\n\n".join(block["text"] for block in blocks)
        first_batch_items = [
            {
                "blockId": f"b{index:04d}",
                "quote": f"第{index}条：试样数量不应少于{index}个，且应在23℃下静置24h。",
                "label": "试验要求",
            }
            for index in range(1, 4)
        ]
        fake = FakeDeepSeek([_annotations_payload(first_batch_items)])

        with mock.patch.object(ai, "AI_ANNOTATE_MAX_SUGGESTIONS", 2):
            result = self._annotate(fake, meta["id"], text=text)

        self.assertEqual(result["stats"]["accepted"], 2)
        self.assertEqual(result["stats"]["batches"], 1)
        self.assertEqual(len(fake.requests), 1)

    def test_list_items_are_grouped_as_one_candidate(self) -> None:
        blocks = [
            {
                "id": "b0001",
                "type": "paragraph",
                "sectionTitle": "10 试验报告",
                "text": "试验报告一般包括下列内容：",
            },
            {
                "id": "b0002",
                "type": "paragraph",
                "sectionTitle": "10 试验报告",
                "text": "a）试验项目名称和执行标准号；",
            },
            {
                "id": "b0003",
                "type": "paragraph",
                "sectionTitle": "10 试验报告",
                "text": "b）试验人员、试验时间和地点；",
            },
            {
                "id": "b0004",
                "type": "paragraph",
                "sectionTitle": "10 试验报告",
                "text": "c）试验结果。",
            },
        ]

        candidates = ai._candidate_blocks(blocks)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["id"], "b0001")
        self.assertTrue(candidates[0]["grouped"])
        self.assertIn("a）试验项目名称", candidates[0]["text"])
        self.assertIn("c）试验结果", candidates[0]["text"])

    def test_front_matter_blocks_are_not_sent_to_model(self) -> None:
        blocks = [
            {
                "id": "b0001",
                "type": "paragraph",
                "sectionTitle": "前 言",
                "text": "本标准代替GB/T 3356—1999，主要修改了试验设备一章。",
            },
            {
                "id": "b0002",
                "type": "paragraph",
                "sectionTitle": "5 试验设备",
                "text": "试验机应符合GB/T 1446的规定，并定期计量检定。",
            },
        ]
        _, meta = self._ready_file(blocks=blocks)
        text = "\n\n".join(block["text"] for block in blocks)
        fake = FakeDeepSeek([_annotations_payload([])])

        result = self._annotate(fake, meta["id"], text=text)

        self.assertEqual(result["stats"]["blocks"], 1)
        prompt = fake.payloads[0]["messages"][1]["content"]
        self.assertNotIn("[b0001]", prompt)
        self.assertIn("[b0002]", prompt)

    def test_chapter_content_is_grouped_as_one_candidate(self) -> None:
        blocks = [
            {
                "id": "b0001",
                "index": 0,
                "type": "heading",
                "text": "5 试验原则",
                "sectionTitle": "5 试验原则",
            },
            {
                "id": "b0002",
                "index": 1,
                "type": "paragraph",
                "text": "试验应遵循安全、可重复和可追溯的原则。",
                "sectionTitle": "5.1 一般原则",
                "sectionId": "s51",
            },
            {
                "id": "b0003",
                "index": 2,
                "type": "paragraph",
                "text": "每组试验至少准备三个有效试样。",
                "sectionTitle": "5.2 试样数量",
                "sectionId": "s52",
            },
            {
                "id": "b0004",
                "index": 3,
                "type": "heading",
                "text": "6 试验设备",
                "sectionTitle": "6 试验设备",
            },
        ]

        candidates = ai._candidate_blocks(blocks)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["id"], "b0001")
        self.assertTrue(candidates[0]["grouped"])
        self.assertIn("5 试验原则", candidates[0]["text"])
        self.assertIn("安全、可重复", candidates[0]["text"])
        self.assertIn("三个有效试样", candidates[0]["text"])

    def test_html_table_blocks_are_not_candidates(self) -> None:
        blocks = [
            {
                "id": "b0001",
                "index": 0,
                "type": "paragraph",
                "text": "试验结果应符合表1的规定。",
            },
            {
                "id": "b0002",
                "index": 1,
                "type": "html",
                "text": "<table><tr><td>参数</td><td>数值</td></tr></table>",
            },
        ]

        candidates = ai._candidate_blocks(blocks)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["id"], "b0001")

    def test_json_parse_failure_retries_same_batch(self) -> None:
        _, meta = self._ready_file()
        fake = FakeDeepSeek(
            [
                "抱歉，我无法完成。",
                _annotations_payload(
                    [{"blockId": "b0002", "quote": BLOCK_ONE_TEXT, "label": "试验要求"}]
                ),
            ]
        )

        result = self._annotate(fake, meta["id"])

        self.assertEqual(len(fake.requests), 2)
        self.assertEqual(len(result["suggestions"]), 1)

    def test_persistent_parse_failure_returns_502(self) -> None:
        _, meta = self._ready_file()
        fake = FakeDeepSeek(["不是 JSON"])

        with self.assertRaises(ServiceError) as ctx:
            self._annotate(fake, meta["id"])

        self.assertEqual(ctx.exception.status_code, 502)
        self.assertIn("无法解析", ctx.exception.detail)
        self.assertNotIn(TEST_API_KEY, ctx.exception.detail)


class ErrorMappingTests(AiAnnotateTestBase):
    """业务错误码与中文提示。

    所有错误都以 ServiceError 表达，路由层由全局处理器转成 {"detail": ...}。
    """

    def test_missing_file_returns_404(self) -> None:
        fake = FakeDeepSeek([_annotations_payload([])])

        with self.assertRaises(ServiceError) as ctx:
            self._annotate(fake, str(uuid.uuid4()))

        self.assertEqual(ctx.exception.status_code, 404)

    def test_project_without_labels_returns_400(self) -> None:
        _, meta = self._ready_file(labels=[])
        fake = FakeDeepSeek([_annotations_payload([])])

        with self.assertRaises(ServiceError) as ctx:
            self._annotate(fake, meta["id"])

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("标签", ctx.exception.detail)
        self.assertEqual(fake.requests, [])

    def test_missing_blocks_returns_400(self) -> None:
        project = self._project()
        meta = self._file(project["id"])  # 不写 blocks.json
        fake = FakeDeepSeek([_annotations_payload([])])

        with self.assertRaises(ServiceError) as ctx:
            self._annotate(fake, meta["id"])

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("分块", ctx.exception.detail)
        self.assertEqual(fake.requests, [])

    def test_missing_api_key_returns_503(self) -> None:
        _, meta = self._ready_file()
        fake = FakeDeepSeek([_annotations_payload([])])

        with mock.patch.object(ai, "get_deepseek_api_key", return_value=""):
            with self.assertRaises(ServiceError) as ctx:
                self._annotate(fake, meta["id"])

        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("DEEPSEEK_API_KEY", ctx.exception.detail)
        self.assertEqual(fake.requests, [])

    def test_upstream_error_returns_502_without_leaking_key(self) -> None:
        _, meta = self._ready_file()
        fake = FakeDeepSeek([_annotations_payload([])], status_code=401)

        with self.assertRaises(ServiceError) as ctx:
            self._annotate(fake, meta["id"])

        self.assertEqual(ctx.exception.status_code, 502)
        self.assertIn("HTTP 401", ctx.exception.detail)
        # 上游把 key 回显在 message 里时必须脱敏。
        self.assertNotIn(TEST_API_KEY, ctx.exception.detail)
        self.assertIn("***", ctx.exception.detail)

    def test_timeout_returns_504(self) -> None:
        _, meta = self._ready_file()
        fake = TimeoutDeepSeek()

        with self.assertRaises(ServiceError) as ctx:
            self._annotate(fake, meta["id"])

        self.assertEqual(ctx.exception.status_code, 504)
        self.assertIn("超时", ctx.exception.detail)

    def test_connection_error_returns_502(self) -> None:
        _, meta = self._ready_file()

        class Broken:
            def handler(self, request: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("boom", request=request)

        with self.assertRaises(ServiceError) as ctx:
            self._annotate(Broken(), meta["id"])

        self.assertEqual(ctx.exception.status_code, 502)
        self.assertIn("DeepSeek", ctx.exception.detail)


class AiAnnotateRouteTests(AiAnnotateTestBase):
    """HTTP 层：路由注册、请求体校验与错误码透传。"""

    def test_route_returns_suggestions(self) -> None:
        _, meta = self._ready_file()
        fake = FakeDeepSeek(
            [
                _annotations_payload(
                    [{"blockId": "b0003", "quote": BLOCK_TWO_TEXT, "label": "材料要求"}]
                )
            ]
        )

        def factory() -> httpx.AsyncClient:
            return httpx.AsyncClient(
                transport=httpx.MockTransport(fake.handler), timeout=5.0
            )

        with mock.patch.object(ai, "_new_async_client", factory):
            response = self._client().post(
                f"/api/files/{meta['id']}/ai-annotate",
                json={"text": DOCUMENT_TEXT},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(len(body["suggestions"]), 1)
        self.assertEqual(body["suggestions"][0]["label"], "材料要求")
        self.assertEqual(
            set(body["stats"]),
            {"labels", "blocks", "batches", "raw", "accepted", "skipped_overlap"},
        )
        self.assertEqual(body["model"], config.DEEPSEEK_MODEL)

    def test_route_rejects_empty_text_with_422(self) -> None:
        _, meta = self._ready_file()

        response = self._client().post(
            f"/api/files/{meta['id']}/ai-annotate", json={"text": ""}
        )

        self.assertEqual(response.status_code, 422)
        self.assertIn("请求参数不合法", response.json()["detail"])

    def test_route_reports_400_for_project_without_labels(self) -> None:
        _, meta = self._ready_file(labels=[])

        response = self._client().post(
            f"/api/files/{meta['id']}/ai-annotate", json={"text": DOCUMENT_TEXT}
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("标签", response.json()["detail"])

    def test_route_reports_404_for_unknown_file(self) -> None:
        response = self._client().post(
            f"/api/files/{uuid.uuid4()}/ai-annotate", json={"text": DOCUMENT_TEXT}
        )

        self.assertEqual(response.status_code, 404)

    def test_route_reports_503_without_api_key(self) -> None:
        _, meta = self._ready_file()

        with mock.patch.object(ai, "get_deepseek_api_key", return_value=""):
            response = self._client().post(
                f"/api/files/{meta['id']}/ai-annotate", json={"text": DOCUMENT_TEXT}
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("DEEPSEEK_API_KEY", response.json()["detail"])


class ApiKeyConfigTests(unittest.TestCase):
    """凭据读取：环境变量优先、API.txt 只取首行、缺失即未配置。"""

    def test_env_has_priority_over_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "API.txt"
            key_file.write_text("sk-from-file\nsk-second-line\n", encoding="utf-8")
            with mock.patch.object(config, "API_KEY_FILE", key_file):
                with mock.patch.dict(
                    os.environ, {"DEEPSEEK_API_KEY": "  sk-from-env  "}
                ):
                    self.assertEqual(config.get_deepseek_api_key(), "sk-from-env")

    def test_file_fallback_reads_first_line_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "API.txt"
            key_file.write_text(
                "\ufeffsk-only-first-line\nsk-second-line\n", encoding="utf-8"
            )
            with mock.patch.object(config, "API_KEY_FILE", key_file):
                with mock.patch.dict(os.environ, {}):
                    os.environ.pop("DEEPSEEK_API_KEY", None)
                    self.assertEqual(
                        config.get_deepseek_api_key(), "sk-only-first-line"
                    )

    def test_missing_file_means_not_configured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                config, "API_KEY_FILE", Path(tmp) / "not-exists.txt"
            ):
                with mock.patch.dict(os.environ, {}):
                    os.environ.pop("DEEPSEEK_API_KEY", None)
                    self.assertEqual(config.get_deepseek_api_key(), "")

    def test_unreadable_file_does_not_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 用目录冒充文件：open() 必然抛 OSError，必须降级为空串。
            with mock.patch.object(config, "API_KEY_FILE", Path(tmp)):
                with mock.patch.dict(os.environ, {}):
                    os.environ.pop("DEEPSEEK_API_KEY", None)
                    self.assertEqual(config.get_deepseek_api_key(), "")


if __name__ == "__main__":
    unittest.main()
