import unittest
from unittest.mock import Mock

from pipelines.retrieval.rerank import CANDIDATE_LIMIT, PASSAGES_PER_DOCUMENT, PassageReranker


class RerankerTests(unittest.TestCase):
    def test_scores_only_shortlist_preserves_ties_and_keeps_fallback(self):
        model = Mock()
        model.score.side_effect = lambda question, texts: [
            1 if text.endswith("supporting passage") else 0 for text in texts
        ]
        crowded = [(0, index, "Policy", "Context", f"passage {index}") for index in range(9)]
        other = [(number, 0, "Other policy", "", "supporting passage" if number == 1 else f"body {number}")
                 for number in range(1, 48)]
        rows = crowded + other
        first_stage = list(range(1, len(rows) + 1))

        ranked = PassageReranker(model=model).rank("Policy question", first_stage, rows)
        question, texts = model.score.call_args.args
        self.assertEqual(question, "Policy question")
        self.assertEqual(len(texts), CANDIDATE_LIMIT)
        self.assertEqual(sum(text.startswith("Policy\nContext\n") for text in texts), PASSAGES_PER_DOCUMENT)
        self.assertEqual(ranked[0], 10)
        self.assertEqual(ranked[1:4], [1, 2, 3])
        self.assertGreater(ranked.index(7), CANDIDATE_LIMIT - 1)
        self.assertEqual(sorted(ranked), first_stage)

    def test_empty_candidates_are_not_scored_and_missing_scores_fail(self):
        model = Mock()
        reranker = PassageReranker(model=model)
        self.assertEqual(reranker.rank("question", [], []), [])
        model.score.assert_not_called()
        model.score.return_value = [float("nan")]
        with self.assertRaisesRegex(ValueError, "invalid passage scores"):
            reranker.rank("question", [1], [(0, 0, "title", "heading", "passage")])
