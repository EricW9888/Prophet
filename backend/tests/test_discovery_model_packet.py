from investos.services.shadow import ShadowService


def test_the_model_reads_a_setups_judgement_but_not_the_work_of_reaching_it():
    setup = {
        "id": "synthetic-setup",
        "evidence_ref": "setup:synthetic-setup",
        "signal_name": "Order backlog",
        "outcome_status": "unscored",
        "outcome_assessment": {"assessment": "supported", "rationale": "Orders rose."},
        "outcome_assessment_attempt": {
            "assessment": "indeterminate",
            "confidence": 0.0,
            "limitations": "provider work deferred (http_429)",
            "attempt_count": 2,
        },
    }
    packet = ShadowService._packet_for_model(
        {"candidates": [{"ticker": "SYN", "market_setup_signals": [setup]}]}
    )
    [shown] = packet["candidates"][0]["market_setup_signals"]
    assert "outcome_assessment_attempt" not in shown
    assert shown["outcome_assessment"] == setup["outcome_assessment"]
    assert shown["evidence_ref"] == "setup:synthetic-setup"
