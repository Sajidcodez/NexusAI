import unittest

from pipelines.retrieval.evidence import requirement_for


class EvidenceRequirementTests(unittest.TestCase):
    company = {"clients": [
        {"client_id": "cli_a", "name": "Aster Vale Health"},
        {"client_id": "cli_b", "name": "Iris Beacon Health"},
    ]}

    def test_personal_balance_requires_structured_balance_evidence(self):
        requirement = requirement_for("How much vacation time do I have left?", self.company, None)
        self.assertFalse(requirement.allows_section({"text": "Full-time employees get 20 days."}))
        self.assertTrue(requirement.allows_section({"evidence_fields": ["individual_leave_balance"]}))
        policy = requirement_for("What is the annual paid leave allowance?", self.company, None)
        self.assertTrue(policy.allows_section({}))

    def test_personal_schedule_requires_individual_schedule_evidence(self):
        for question in ("What are my off days?", "When am I off next?", "Which days do I have off?"):
            with self.subTest(question=question):
                requirement = requirement_for(question, self.company, None)
                self.assertFalse(requirement.allows_section({"text": "Full-time employees get 20 days."}))
                self.assertTrue(requirement.allows_section({"evidence_fields": ["individual_time_off_schedule"]}))
        policy = requirement_for("How many paid leave days do full-time employees get?", self.company, None)
        self.assertTrue(policy.allows_section({}))

    def test_vendor_inventory_and_approval_requirements_are_distinct(self):
        inventory = requirement_for("Which external AI vendors are approved?", self.company, "internal_policy")
        self.assertFalse(inventory.allows_section({"text": "Written approval is required."}))
        self.assertTrue(inventory.allows_section({"evidence_fields": ["approved_ai_vendor_inventory"]}))
        for question in (
            "What approvals are required for an external AI service?",
            "List the approval steps for an AI vendor.",
            "What external AI service was approved in this ticket?",
        ):
            self.assertIsNone(requirement_for(question, self.company, None).evidence_field)

    def test_case_requires_matching_client_provenance(self):
        requirement = requirement_for("Did Iris Beacon receive an approval decision?", self.company, None)
        other = {"knowledge_type": "internal_record", "source_metadata": {"provenance": {
            "source_entities": [{"collection": "clients", "id": "cli_a"}],
        }}}
        same = {"knowledge_type": "internal_record", "source_metadata": {"provenance": {
            "source_entities": [{"collection": "clients", "id": "cli_b"}],
        }}}
        self.assertFalse(requirement.allows_record(other))
        self.assertTrue(requirement.allows_record(same))
        self.assertIsNone(requirement_for("What policy applies to an Aster Vale upload?", self.company, None).client_id)
