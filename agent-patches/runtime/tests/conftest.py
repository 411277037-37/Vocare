"""Marks for the tests that need files this repository does not ship (2026-12-01).

They are NOT skipped or deleted: they run everywhere and fail where the files are missing. The marks only make that
explicit, so a clean-clone CI run can select -m "not legacy_page and not research_data and not production_corpus" and
report how many it left out. On the development Mac (research data, corpus and the old page's assets present) they pass.

- legacy_page: the old local page on port 5186 (app/reminiscence/server.py), replaced by the VoCare web app on
  2026-11-16; its icons (scripts/ui_showcase/assets/icons) and help text (docs/BACKUP_RESTORE.md) are not shipped.
- research_data: evaluation datasets, experiment results and paper evidence (eval/data, eval/results,
  evaluation/data, evaluation/results, data/rag/sources.json of corpus v1) kept on the development Mac only.
- production_corpus: the production 衛教 corpus v7.1 itself; 51 of its pages may not be redistributed without
  臺中榮總's permission (data/rag/README.md), so it stays on the development Mac and Agent hosts.
"""
import pytest

LEGACY_PAGE = {
    "tests/test_reminiscence.py::test_scrapbook_static_assets_are_public_but_host_guarded",
    "tests/test_local_backup.py::test_help_route_is_public_documentation_not_a_private_data_download",
}
RESEARCH_DATA = {
    "tests/test_core_eval_tools.py::test_development_router_has_six_balanced_pairs",
    "tests/test_core_eval_tools.py::test_sensory_boundary_probe_is_balanced_fresh_development",
    "tests/test_core_eval_tools.py::test_one_repeat_is_only_allowed_for_fresh_twenty_wav_development",
    "tests/test_core_barge_harness.py::test_fresh_human_schedule_has_positive_and_noise_controls",
    "tests/test_evaluation.py::test_memory_expiration_evaluator_bypasses_extraction_and_should_store",
    "tests/test_fig5_request_routing.py::test_summary_keeps_safety_blocks_separate_from_routing_errors",
    "tests/test_final_validation_harnesses.py::test_stt_manifest_has_enough_planned_items_and_policy",
    "tests/test_final_validation_harnesses.py::test_health_trend_gold_matches_the_documented_definition",
    "tests/test_final_validation_harnesses.py::test_earlier_questions_cover_existing_sets",
    "tests/test_memory_care.py::test_the_ab_script_runs_and_c_never_misuses_or_repeats",
    "tests/test_rag.py::test_v1_catalog_contains_the_20_curated_sources",
    "tests/test_rag_grounding.py::test_answer_check_is_on_in_production_after_its_confirmation",
    "tests/test_rag_grounding.py::test_rewrite_is_on_after_its_confirmation",
    "tests/test_research_result_consistency.py::test_frozen_bundle_and_paper_evidence_are_consistent",
    "tests/test_research_result_consistency.py::test_paper_checker_catches_modified_artifact",
}

PRODUCTION_CORPUS = {
    "tests/test_rag_no_evidence_reply.py::test_outdated_text_is_not_in_the_production_corpus",
}


def pytest_collection_modifyitems(items):
    for item in items:
        function = item.nodeid.split("[", 1)[0]
        if function in LEGACY_PAGE:
            item.add_marker(pytest.mark.legacy_page)
        if function in RESEARCH_DATA:
            item.add_marker(pytest.mark.research_data)
        if function in PRODUCTION_CORPUS:
            item.add_marker(pytest.mark.production_corpus)
