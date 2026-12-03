import importlib.util
import sys
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / ".agents/skills/seo-machine/data_sources/modules/passage_readiness.py"
SPEC = importlib.util.spec_from_file_location("run_optimize", SCRIPT)
assert SPEC and SPEC.loader
optimize = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = optimize
SPEC.loader.exec_module(optimize)


class PassageReadinessTests(unittest.TestCase):
    def test_direct_contextual_answer_passes(self) -> None:
        body = """
## What is Inventory allocation?

Inventory allocation is the process of reserving available stock for specific orders or sales channels. It helps teams fulfill orders without promising the same unit to multiple customers. For example, a warehouse can reserve ten units for a retailer before making the remaining stock available online. Unlike forecasting, allocation assigns existing stock to current needs and records each reservation.
"""

        result = optimize._passage_readiness(body, "Inventory allocation")

        self.assertTrue(result["strong"])
        self.assertTrue(result["direct_answer"])
        self.assertTrue(result["self_contained"])

    def test_context_dependent_opening_fails(self) -> None:
        body = """
## A useful distinction

This is important. It can be difficult at first, but it becomes easier with practice.
"""

        result = optimize._passage_readiness(body, "Inventory allocation")

        self.assertFalse(result["strong"])
        self.assertFalse(result["self_contained"])


if __name__ == "__main__":
    unittest.main()
