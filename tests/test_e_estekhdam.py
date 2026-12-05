from pathlib import Path
from app.e_estekhdam import MANUAL_REVIEW, MATCH, assess, delivery_key


ROOT = Path(__file__).parent.parent


def test_configured_fixture_match_and_source_pipeline_candidate_key():
    job = {"pipeline_id": "55", "zubin_destination_unit": "HR", "required": ["Python"], "preferred": ["Redis"]}
    assert assess(job, "Python and Redis")[0] == MATCH
    assert delivery_key("55", "991") == "e-estekhdam:55:991"
    assert assess(job, "")[0] == MANUAL_REVIEW
