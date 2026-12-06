"""A research question that does not name its subject is searched with it."""

from investos.services.research import ResearchService


def test_the_subject_anchors_every_variant_when_the_question_omits_it():
    subject = ResearchService._search_subject(
        {"subject_type": "entity", "subject_name": "SYN · Synthco Holdings, Inc."}
    )
    assert subject == "Synthco Holdings"
    variants = ResearchService._search_query_variants(
        "What consideration will shareholders receive and at what valuation?", subject
    )
    assert all(variant.lstrip('"').startswith("Synthco") for variant in variants)


def test_a_question_naming_its_subject_is_not_changed():
    variants = ResearchService._search_query_variants(
        "What did Synthco Holdings report for Q3?", "Synthco Holdings"
    )
    assert variants[0] == "What did Synthco Holdings report for Q3"


def test_a_word_containing_part_of_the_subject_does_not_anchor_the_query():
    variants = ResearchService._search_query_variants(
        "What market access issues could affect next year's margins?", "Arc Systems"
    )
    assert variants and all("Arc Systems" in variant for variant in variants)


def test_short_variants_retain_a_subject_mentioned_late_in_the_question():
    variants = ResearchService._search_query_variants(
        "Compare revenue growth operating margins customer retention and new markets for Arc Systems",
        "Arc Systems",
    )
    assert variants[0].endswith("for Arc Systems")
    assert len(variants) > 1 and all("Arc Systems" in variant for variant in variants)


def test_question_filler_is_not_a_keyword():
    variants = ResearchService._search_query_variants(
        "What specific debt tranches are currently being refinanced"
    )
    keywords = variants[1].lower().split()
    assert "specific" not in keywords and "currently" not in keywords
    assert "being" not in keywords


def test_the_portfolio_is_not_a_search_subject():
    assert (
        ResearchService._search_subject(
            {"subject_type": "portfolio", "subject_name": "Portfolio"}
        )
        is None
    )


def test_a_ticker_names_the_subject_when_no_name_is_given():
    """Market-setup follow-ups and autonomous discovery pass only a ticker."""
    assert ResearchService._search_subject({"ticker": "SYNQ"}) == "SYNQ"
    variants = ResearchService._search_query_variants(
        "What consideration will shareholders receive",
        ResearchService._search_subject({"ticker": "SYNQ"}),
    )
    assert variants[0].startswith("SYNQ ")
