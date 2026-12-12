"""T-1464 focused-unit receipt adapter for the Mistral Vibe Code label fix.

The SAIPEN focused harness copies tools/ + src/ into its sandbox, so this
oracle is expressed as unittest methods against the real shipped modules.
It mirrors the assertions in tests/test_usage_limits_mistral_vibe_code_t1464.py
that cover the defect: a Mistral account must receive the canonical vendor
label in the service and in both quota surfaces.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastprompter.core.usage_limits.service import (
    _PROVIDER_LABEL as service_labels,
)
from fastprompter.core.usage_limits.service import (  # noqa: E402
    UsageLimitService,
)
from fastprompter.ui.limit_gauges import (  # noqa: E402
    _PROVIDER_LABEL as gauge_labels,
)
from fastprompter.ui.limit_overview import (  # noqa: E402
    _PROVIDER_LABEL as overview_labels,
)


class T1464MistralLabelOracle(unittest.TestCase):
    def test_service_registers_mistral_vibe_code(self):
        from fastprompter.core.usage_limits.providers.shared_snapshot import (
            SharedSnapshotProvider,
        )
        service = UsageLimitService(discover=False)
        try:
            provider = service._providers["mistral_vibe_code"]
            self.assertIsInstance(provider, SharedSnapshotProvider)
            self.assertEqual(provider.provider_id, "mistral_vibe_code")
        finally:
            service.shutdown()

    def test_service_label_is_canonical(self):
        self.assertEqual(service_labels["mistral_vibe_code"],
                         "Mistral Vibe Code")

    def test_overview_label_is_canonical(self):
        self.assertEqual(overview_labels["mistral_vibe_code"],
                         "Mistral Vibe Code")

    def test_gauge_label_is_canonical(self):
        self.assertEqual(gauge_labels["mistral_vibe_code"],
                         "Mistral Vibe Code")


if __name__ == "__main__":
    unittest.main()
