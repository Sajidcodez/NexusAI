import unittest

from pipelines.retrieval.rewrite import rewrite_query


class RewriteTests(unittest.TestCase):
    def test_prospective_expense_rule_does_not_invent_the_threshold(self):
        alternate = rewrite_query("Do I need my boss to sign off before buying equipment priced at $820?",
                                  "internal_policy")
        self.assertEqual(alternate, "expense purchase written manager approval before purchase")
        self.assertNotIn("500", alternate)

    def test_record_rewrite_preserves_client_amount_and_past_event(self):
        alternate = rewrite_query("Did my boss sign off on the Aster Vale request for $820?", "internal_record")
        self.assertEqual(alternate, "Did manager approve the Aster Vale request for $820?")

    def test_specific_vocabulary_and_external_exclusion(self):
        self.assertEqual(rewrite_query("After a worker resigns, who pulls their system access?", "internal_policy"),
                         "when an employee leaves, who remove access?")
        self.assertIsNone(rewrite_query("Is the board's bossiness a concern?", "internal_policy"))
        self.assertIsNone(rewrite_query("What does the regulation say about PTO?", "regulation"))
