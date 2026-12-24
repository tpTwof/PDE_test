import unittest
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.language_models.fake_chat_models import FakeListChatModel

from backend.config.business import RRF_K
from backend.infra.embedding import dashscope
from backend.infra.llm import deepseek
from backend.infra.vectorstore import chroma
from backend.services.rag import retrieval


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.doc = {
            "document_id": "sample",
            "batch": "current",
            "department": "hr",
            "published": {"allow_embedding": True},
            "vector": True,
        }
        rows = [
            {"original": "同一原文", "search": text, "chapter": "第1章"}
            for text in ["报销", "出勤", "考勤"]
        ]
        self.enterContext(patch.dict(retrieval.chunks, sample=rows))
        self.enterContext(
            patch.object(retrieval.settings, "embedding_enabled", return_value=True)
        )
        self.addCleanup(retrieval.terms.cache_clear)

    def test_rrf_by_id_with_identical_text(self):
        with patch.object(
            chroma, "vector", return_value=["sample_current_1", "sample_current_0"]
        ):
            _, hits, reasons = retrieval.rank("报销", [self.doc], ["报销"])
        self.assertEqual(reasons, [])
        self.assertEqual(
            [h["chunk_id"] for h in hits], ["sample_current_0", "sample_current_1"]
        )
        self.assertEqual(hits[0]["vector_rank"], 2)
        self.assertAlmostEqual(hits[0]["rrf"], 1 / (RRF_K + 1) + 1 / (RRF_K + 2))
        self.assertNotIn("bm25_rank", hits[1])

    def test_unpublished_permission_never_calls_provider(self):
        self.doc["published"]["allow_embedding"] = False
        with patch.object(chroma, "vector") as vector:
            _, hits, reasons = retrieval.rank("空", [self.doc], ["空"])
        vector.assert_not_called()
        self.assertEqual(hits, [])
        self.assertEqual(reasons, ["embedding_disabled"])

    def test_stale_batch_is_discarded(self):
        with patch.object(chroma, "vector", return_value=["sample_old_0"]):
            _, hits, reasons = retrieval.rank("报销", [self.doc], ["报销"])
        self.assertEqual(reasons, ["index_unavailable"])
        self.assertNotIn("vector_rank", hits[0])

    @unittest.skipUnless(
        find_spec("chromadb") and find_spec("langchain_openai"), "cloud extra"
    )
    def test_real_chroma_and_mock_embedding_endpoint(self):
        import chromadb
        from chromadb.config import Settings

        client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
        col = client.create_collection(
            "test_langchain", embedding_function=None, metadata={"hnsw:space": "cosine"}
        )
        self.addCleanup(client.delete_collection, "test_langchain")
        requests = []

        def respond(**body):
            requests.append(body)
            self.assertEqual(body["dimensions"], 2)
            data = [
                {
                    "object": "embedding",
                    "index": i,
                    "embedding": [3.0, 4.0] if "报销" in t else [-3.0, -4.0],
                }
                for i, t in enumerate(body["input"])
            ]
            return SimpleNamespace(
                data=[SimpleNamespace(**item) for item in reversed(data)]
            )

        dashscope.provider.cache_clear()
        self.addCleanup(dashscope.provider.cache_clear)
        self.enterContext(patch.object(dashscope, "DIMENSION", 2))
        self.enterContext(patch.object(dashscope, "embedding_key", return_value="test"))
        self.enterContext(patch.object(chroma, "collection", return_value=col))
        self.enterContext(patch.object(chroma, "embedding_enabled", return_value=True))
        model = dashscope.provider()
        self.assertEqual(
            model.openai_api_base, "https://dashscope.aliyuncs.com/compatible-mode/v1"
        )
        self.enterContext(
            patch.object(model.client.client, "create", side_effect=respond)
        )
        self.doc["policy"] = self.doc["published"]
        retrieval.chunks["sample"][0]["search"] = "报销 13812345678"
        self.assertTrue(chroma.build(self.doc, lambda: True))
        col.upsert(
            ids=["sample_old_0", "hidden_current_0"],
            embeddings=[[0.6, 0.8]] * 2,
            metadatas=[
                {"doc": "sample", "batch": "old"},
                {"doc": "hidden", "batch": "current"},
            ],
        )
        _, hits, reasons = retrieval.rank("报销 test@example.com", [self.doc], ["报销"])
        self.assertEqual(reasons, [])
        self.assertEqual(hits[0]["chunk_id"], "sample_current_0")
        self.assertEqual(hits[0]["vector_rank"], 1)
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["input"][0], "报销 [已隐藏]")
        self.assertEqual(requests[1]["input"], ["报销 [已隐藏]"])

    @unittest.skipUnless(find_spec("langchain_deepseek"), "cloud extra")
    def test_llm_output_must_be_contiguous_source_text(self):
        model = FakeListChatModel(responses=["保留五年", "编造的答案"])
        with patch("langchain_deepseek.ChatDeepSeek", return_value=model):
            self.assertEqual(deepseek.generate("多久", "应保留五年。"), "保留五年")
            self.assertIsNone(deepseek.generate("多久", "应保留五年。"))
