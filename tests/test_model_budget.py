"""A model's own token budgets (catalog Model.answer_tokens, rewrite_tokens).

Inkling reasons before it answers and cannot be told not to; at effort "high"
its reasoning used the whole 1,500-token answer and the question came back
empty. Its catalogue entry asks for more; every other model keeps the agent's.
"""

import unittest
from unittest import mock

from museion import ask, catalog, llama
from museion.agents import AgentSpec
from museion.harness import Harness, Setting
from museion.tuning import defaults

REASONER = catalog.Model(id="reasoner", title="R", role="chat", filename="Reasoner-Q4.gguf",
                         size_bytes=1, sha256="0" * 64, urls=[], answer_tokens=6000, rewrite_tokens=900)
PLAIN = catalog.Model(id="plain", title="P", role="chat", filename="Plain-Q4.gguf",
                      size_bytes=1, sha256="0" * 64, urls=[])


class Chat:
    """Records the max_tokens of every request; reports `loaded` as its model,
    the whole path, as llama-server does."""

    def __init__(self, loaded):
        self.loaded = loaded
        self.limits = []

    def model_id(self):
        if self.loaded is None:
            raise ConnectionError("no llama-server answering")
        return self.loaded

    def turn(self, messages, tools=None, max_tokens=1024, on_token=None):
        self.limits.append(max_tokens)
        t = llama.Turn()
        t.text = "An answer."
        return t

    def chat(self, messages, max_tokens=1024):
        self.limits.append(max_tokens)
        return "water purification"

    def context_size(self):
        return None


class ModelBudgetTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(catalog, "models", return_value=[REASONER, PLAIN])
        patch.start()
        self.addCleanup(patch.stop)

    def answer_limit(self, loaded, spec_tokens=1500):
        chat = Chat(loaded)
        Harness(AgentSpec(id="t", answer_tokens=spec_tokens), Setting(chat=chat)).run("how?")
        return chat.limits[-1]

    def test_a_model_that_asks_for_more_gets_it(self):
        self.assertEqual(self.answer_limit(r"C:\models\Reasoner-Q4.gguf"), 6000)
        self.assertEqual(self.answer_limit("/models/reasoner-q4.gguf"), 6000)

    def test_never_less_than_the_agent_gives(self):
        self.assertEqual(self.answer_limit(r"C:\models\Reasoner-Q4.gguf", spec_tokens=8000), 8000)

    def test_other_models_keep_the_agents_budget(self):
        self.assertEqual(self.answer_limit(r"C:\models\Plain-Q4.gguf"), 1500)
        self.assertEqual(self.answer_limit("not-in-the-catalogue.gguf"), 1500)
        self.assertEqual(self.answer_limit(None), 1500)

    def test_the_agent_spec_is_not_changed(self):
        spec = AgentSpec(id="t")
        Harness(spec, Setting(chat=Chat(r"C:\Reasoner-Q4.gguf"))).run("how?")
        self.assertEqual(spec.answer_tokens, 1500)

    def test_the_search_rewrite(self):
        for loaded, want in ((r"C:\Reasoner-Q4.gguf", 900), (r"C:\Plain-Q4.gguf", ask.REWRITE_TOKENS)):
            chat = Chat(loaded)
            queries = ask.Asker(None, chat, tuning=defaults()).seed_queries("how do I purify water?", [])
            self.assertEqual(chat.limits, [want])
            self.assertEqual(queries, ["water purification"])


class ShippedModelsTest(unittest.TestCase):
    def test_only_inkling_raises_its_budgets(self):
        raised = {m.id for m in catalog.models() if m.answer_tokens or m.rewrite_tokens}
        self.assertEqual(raised, {"inkling-2-mini-iq4"})
        inkling = next(m for m in catalog.models() if m.id == "inkling-2-mini-iq4")
        self.assertGreater(inkling.answer_tokens, 1500)
        self.assertGreater(inkling.rewrite_tokens, ask.REWRITE_TOKENS)


if __name__ == "__main__":
    unittest.main()
