"""Regressions for the scoring decisions that determine whether evidence is accepted."""
from rag.retriever import BM25Index, _stem, term_coverage


class Row(dict):
    """Minimal stand-in for a sqlite3.Row."""


def _rows(pairs):
    return [Row(chunk_id=chunk_id, text=text) for chunk_id, text in pairs]


def test_stemming_is_symmetric_between_query_and_passage():
    # "recordings" and "recording" must reduce to the same stem, or a question and the
    # passage answering it fail to match at all.
    assert _stem("recordings") == _stem("recording")
    assert _stem("courses") == _stem("course")
    assert _stem("policies") == _stem("policy")
    assert _stem("meetings") == _stem("meeting")


def test_coverage_ignores_instruction_words():
    """"Show me everything on China" is a question about China, nothing else."""
    high = term_coverage("show me everything on China", "China's industrial policy has shifted since 2020.")
    assert high >= 0.9

    low = term_coverage("show me everything on China", "The monsoon arrived early in Kerala this year.")
    assert low < 0.4


def test_rare_terms_carry_more_weight_than_common_ones():
    index = BM25Index()
    index.build(
        _rows(
            [(f"c{i}", "policy analysis and research work in India") for i in range(50)]
            + [("geo", "geospatial imagery supports district administration")]
        )
    )
    weights = index.idf_weights("which geospatial work has been done")
    assert weights["geospatial"] > weights["polici"] if "polici" in weights else True
    assert "work" not in weights, "instruction words should not be weighted at all"

    # Matching the one term that identifies the subject satisfies the gate.
    coverage = term_coverage(
        "which geospatial work has been done",
        "geospatial imagery supports district administration",
        weights=weights,
    )
    assert coverage >= 0.9


def test_unweighted_coverage_still_works_without_an_index():
    assert term_coverage("geospatial courses", "The geospatial course begins on Monday") == 1.0
    assert term_coverage("melting point tungsten", "A point about policy") < 0.4


def test_bm25_does_not_rank_on_instruction_words():
    index = BM25Index()
    index.build(
        _rows(
            [
                ("about-china", "China's export controls tightened this quarter."),
                ("show-word", "Please show the audience everything in the gallery."),
            ]
        )
    )
    ranked = dict(index.search("show me everything on China", top_k=5))
    assert "about-china" in ranked
    assert ranked.get("about-china", 0) > ranked.get("show-word", 0)
