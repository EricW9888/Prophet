import importlib.util
from pathlib import Path

SCRIPT_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "compare_extraction_models.py"
)
SPEC = importlib.util.spec_from_file_location("compare_extraction_models", SCRIPT_PATH)
compare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compare)


def test_answers_are_scored_by_whether_each_quote_is_in_the_source():
    text = "Revenue rose 12% in the quarter. The company named a new chief executive."
    answer = {
        "facts": [
            {"statement": "Revenue rose", "supporting_quote": "Revenue rose 12%"},
            {"statement": "Margins fell", "supporting_quote": "margins fell sharply"},
        ],
        "events": [{"statement": "New chief executive", "supporting_quote": ""}],
        "relationships": [
            {"description": "names", "supporting_quote": "named a new  chief executive"}
        ],
    }
    checks = compare.score(answer, text)
    assert checks["facts"] == {"found": 1, "missing": 1, "unquoted": 0}
    assert checks["events"] == {"found": 0, "missing": 0, "unquoted": 1}
    # Only whitespace may differ, as when Prophet binds a quote.
    assert checks["relationships"] == {"found": 1, "missing": 0, "unquoted": 0}
    assert checks["claims"] == {"found": 0, "missing": 0, "unquoted": 0}
