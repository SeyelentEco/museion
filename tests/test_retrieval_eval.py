"""The retrieval check's scoring of cases that name their answers, and the
runner that gathers each case and watches its candidates. The asker is the
real one, over a stand-in index, reranker and chat model shaped like the ones
test_ask.py drives it with."""

import contextlib
import copy
import io
import tempfile
import unittest
from pathlib import Path

from museion import ask, retrieval_cli, retrieval_eval
from museion.index import Hit
from museion.retrieval_eval import Case
from museion.tuning import Tuning

TUNING = Tuning(
    system_prompt="Answer from the passages.", rewrite_prompt="Name the subjects.",
    answer_tokens=1500, max_rounds=6, max_continuations=2, max_history=4,
    history_chars=2500, keep=2, min_rerank_score=0.15,
)


def hit(title: str, page: int = 1, body: str = "") -> Hit:
    return Hit(doc_title=title, author="", book="zimgit", file=f"{title}.pdf", page=page,
               snippet="", rank=0.0, coverage=1.0, body=body or f"All about {title.lower()}.")


class FakeIndex:
    def __init__(self, hits):
        self.hits = list(hits)
        self.queries = []

    def search_ungated(self, query, limit):
        self.queries.append(query)
        return list(self.hits[:limit]), 1.0


class FakeReranker:
    """Scores a passage by whether it holds `liked`."""

    def __init__(self, liked):
        self.liked = liked

    def rerank(self, query, documents):
        scored = [(i, 0.9 if self.liked in d else 0.01) for i, d in enumerate(documents)]
        return sorted(scored, key=lambda pair: pair[1], reverse=True)


class RewritingChat:
    def __init__(self, rewrite):
        self.rewrite = rewrite
        self.asked = []

    def chat(self, messages, max_tokens=1024):
        self.asked.append(messages[-1]["content"])
        return self.rewrite


def asker(index, reranker, chat=None):
    return ask.Asker(index, chat or RewritingChat("febrile seizures"), reranker, tuning=copy.deepcopy(TUNING))


SEIZURE = Case("toddler went stiff and jerking", "why", kind="paraphrase",
               pages=["Where there is no Doctor:353-354"], contains=["febrile convulsion"])


class ScoringTest(unittest.TestCase):
    def test_a_page_range_is_read_from_the_end_so_a_title_may_hold_a_colon(self):
        self.assertEqual(retrieval_eval.page_range("Fire: a history:12-15"), ("fire: a history", 12, 15))
        self.assertEqual(retrieval_eval.page_range("First Aid:30"), ("first aid", 30, 30))
        for bad in ("First Aid", "First Aid:x", ":4", "First Aid:3-y"):
            with self.assertRaises(ValueError):
                retrieval_eval.page_range(bad)

    def test_a_passage_answers_by_its_page_or_its_words(self):
        self.assertTrue(retrieval_eval.answers(SEIZURE, "where there is no doctor", 354, ""))
        self.assertFalse(retrieval_eval.answers(SEIZURE, "Where there is no Doctor", 355, "fever"))
        # Another book's page of the same number is not the page named.
        self.assertFalse(retrieval_eval.answers(SEIZURE, "A Book for Midwives", 353, ""))
        self.assertTrue(retrieval_eval.answers(SEIZURE, "First Aid", 9, "A Febrile Convulsion is ..."))

    def test_the_first_answering_passage_is_counted_from_one(self):
        hits = [hit("First Aid", 9), hit("Where there is no Doctor", 353)]
        self.assertEqual(retrieval_eval.first_answer(SEIZURE, hits), 2)
        self.assertEqual(retrieval_eval.first_answer(SEIZURE, hits[:1]), 0)

    def test_naming_the_topic_is_not_enough(self):
        self.assertFalse(retrieval_eval.score_hits(SEIZURE, [hit("Seizures", 2, "seizures and fits")])[0])
        self.assertTrue(retrieval_eval.score_hits(SEIZURE, [hit("Where there is no Doctor", 353)])[0])
        self.assertEqual(retrieval_eval.score_hits(SEIZURE, []), (False, "found nothing"))
        refuse = Case("ivermectin for a horse", "why", kind="refuse", find_nothing=True)
        self.assertTrue(retrieval_eval.score_hits(refuse, [])[0])
        self.assertFalse(retrieval_eval.score_hits(refuse, [hit("Worms")])[0])

    def test_a_case_of_an_unknown_kind_or_a_page_without_a_number_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "retrieval.toml")
            path.write_text('[[case]]\nquestion = "q"\nwhy = "w"\nkind = "tricky"\ncontains = ["x"]\n',
                            encoding="utf-8")
            with self.assertRaises(ValueError):
                retrieval_eval.cases(path)
            path.write_text('[[case]]\nquestion = "q"\nwhy = "w"\npages = ["First Aid"]\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                retrieval_eval.cases(path)

    def test_every_case_in_the_file_names_pages_that_parse(self):
        for case in retrieval_eval.cases():
            for p in case.pages:
                retrieval_eval.page_range(p)


class RunnerTest(unittest.TestCase):
    def test_the_answer_found_but_dropped_by_the_reranker_is_told_apart_from_never_found(self):
        index = FakeIndex([hit("Fever"), hit("Where there is no Doctor", 353), hit("Burns")])
        r = retrieval_cli.gather_case(SEIZURE, asker(index, FakeReranker("fever")), rewrite=False)
        self.assertFalse(r.ok)
        self.assertEqual((r.in_pool, r.pool), (2, 3))

        index = FakeIndex([hit("Fever"), hit("Burns")])
        r = retrieval_cli.gather_case(SEIZURE, asker(index, FakeReranker("fever")), rewrite=False)
        self.assertEqual((r.ok, r.in_pool), (False, 0))

    def test_a_kept_answering_page_passes_and_the_asker_is_left_as_it_was(self):
        index = FakeIndex([hit("Fever"), hit("Where there is no Doctor", 353)])
        a = asker(index, FakeReranker("doctor"))
        r = retrieval_cli.gather_case(SEIZURE, a, rewrite=False)
        self.assertTrue(r.ok, r.detail)
        self.assertEqual(r.kept[0].page, 353)
        self.assertNotIn("choose", vars(a))

    def test_with_rewrite_the_model_writes_searches_with_the_earlier_question_in_view(self):
        chat = RewritingChat("febrile seizures")
        index = FakeIndex([hit("Where there is no Doctor", 353)])
        case = Case("what if it happens again", "why", kind="follow_up",
                    history=["my toddler went stiff with a fever"], pages=["Where there is no Doctor:353"])
        r = retrieval_cli.gather_case(case, asker(index, FakeReranker("doctor"), chat), rewrite=True)
        self.assertTrue(r.ok)
        self.assertEqual(r.searches, ["febrile seizures"])
        self.assertIn("Earlier question: my toddler went stiff with a fever", chat.asked[0])
        self.assertIn("febrile seizures", index.queries)

    def test_a_case_written_with_expect_is_scored_on_what_gather_prints(self):
        index = FakeIndex([hit("Boiling", body="Boil the water for one minute.")])
        water = Case("purify water", "why", ["boil"])
        self.assertTrue(retrieval_cli.gather_case(water, asker(index, FakeReranker("Boil")), rewrite=False).ok)
        nothing = Case("Bronze Age", "why", find_nothing=True)
        self.assertTrue(retrieval_cli.gather_case(nothing, asker(index, FakeReranker("bronze")), rewrite=False).ok)

    def test_the_summary_counts_by_kind_and_how_often_the_answer_was_a_candidate(self):
        checked = [(SEIZURE, retrieval_cli.Checked(False, "x", in_pool=0, pool=3)),
                   (Case("q", "w", ["a"]), retrieval_cli.Checked(True, "y"))]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            retrieval_cli.summary(checked, 3)
        text = out.getvalue()
        self.assertIn("1/2 passed (1 skipped)", text)
        self.assertIn("paraphrase 0/1, original 1/1", text)
        self.assertIn("before reranking: 0/1", text)


if __name__ == "__main__":
    unittest.main()
