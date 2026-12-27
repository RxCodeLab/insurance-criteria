import ast
import subprocess
import sys
from functools import cache
from graphlib import CycleError, TopologicalSorter
from importlib.machinery import PathFinder
from importlib.util import resolve_name
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "drug_criteria"
ROOT_SHIMS = {"build_site", "ingest", "search"}
CLI_MODULES = {
    f"{PACKAGE}.cli.{name}" for name in (
        "procedure_names",
        "adjacent",
        "audit_attachment_cache",
        "audit_hira_drug",
        "audit_material_bridges",
        "audit_material_current",
        "build_material_history",
        "build_material_ledger",
        "build_material_ledger_sample",
        "build_mfds_db",
        "build_semantic_preview",
        "build_site",
        "check_site_links",
        "consolidate_benefit",
        "consolidate_drug",
        "conversion_factor",
        "copay_exception",
        "embed_items",
        "eval_search",
        "fetch_hira",
        "fetch_hira_products",
        "fetch_material_observation",
        "fetch_law",
        "fetch_law_benefit",
        "fetch_mfds",
        "fetch_qa_sources",
        "hira_drug",
        "hira_onc_notices",
        "ingest",
        "link_material_criteria",
        "measure_material_ledger",
        "onc_title_names",
        "ontology",
        "outline_export",
        "parse_benefit",
        "parse_hira_guideline",
        "parse_hira_onc",
        "rebuild_product_identity_coverage",
        "rebuild_permit_link_coverage",
        "check_permit_route_evidence",
        "relations",
        "rules",
        "replay_ledger",
        "search",
        "selective_benefit",
        "shadow_benefit",
        "verify",
    )
}
IMPLEMENTATION_ENTRIES = {
    "sources.law.drug",
}
PURE_MODULES = {
    "contracts.notice_links", "contracts.procedure_names", "contracts.criterion_codes", "contracts.hira_products", "parsing.fee_list",
    "contracts.lookup_text", "contracts.permit_names",
    "ontology.aliases", "rules.compare", "rules.evaluate", "l1.benefit_succession", "l1.ledger_schedule",
    "contracts.coverage_dates", "contracts.coverage_display", "contracts.ledger",
    "contracts.hira_records", "contracts.site_series", "contracts.onc_scope", "parsing.hira_dates",
    "contracts.drug_l1", "contracts.law_fields", "contracts.ledger_successions", "contracts.ingredient_keys",
    "contracts.criteria_constants", "contracts.criterion_text", "contracts.text_normalization", "parsing.outline",
    "contracts.table_records", "parsing.annex_titles", "parsing.hira_drug", "parsing.mfds_text",
    "parsing.table_grid", "parsing.table_ownership", "parsing.table_placement",
    "search.mfds_match", "site.data", "site.presentation.criterion", "site.presentation.tables", "contracts.table_text",
    "contracts.mfds_permits", "search.permit_links", "search.permit_crosswalk", "search.product_identity_normalize",
    "search.product_membership", "search.permit_route_audit", "contracts.moiety_synonyms",
    "contracts.reviewed_branch_records", "contracts.product_names", "contracts.public_paths", "search.names", "contracts.relations",
    "verify.site_links",
    "search.response", "contracts.code_tokens", "contracts.ontology_checks",
    "contracts.benefit_rules", "contracts.quantity_terms", "contracts.list_markers", "contracts.source_authorization", "contracts.treatment_line",
    "contracts.portable_patterns",
}
PURE_STDLIB = {"decimal", "fractions", "itertools", "json", "operator", "__future__", "bisect", "collections", "collections.abc", "copy", "dataclasses", "hashlib", "re", "typing", "unicodedata", "xml.etree.ElementTree", "html", "html.parser", "datetime", "urllib.parse", "functools"}
PURE_CONTRACT_READERS = {
    "contracts.reviewed_branch_records": {"_RECORDS_PATH", "_SCHEMA_PATH"},
    "contracts.code_tokens": {"RANKING_SPEC_PATH"},
    "contracts.ontology_checks": {"RANKING_SPEC_PATH", "RESPONSE_SCHEMA_PATH"},
    "contracts.quantity_terms": {"RANKING_SPEC_PATH", "TERMS_PATH"},
    "contracts.list_markers": {"RANKING_SPEC_PATH"},
    "contracts.procedure_names": {"CONTRACT_PATH"},
    "contracts.moiety_synonyms": {"SYNONYM_PATH", "CLASS_PATH", "CORRECTION_PATH"},
    "search.product_identity_normalize": {"CONTRACT_PATH", "REVIEWED_PATH"},
}
IO_MEMBERS = {
    "accept", "bind", "connect", "create_connection", "exec_module", "file_digest", "get_data", "get_resource_reader",
    "get_source", "glob", "iterdir", "listen", "load_module", "mkdir", "open", "open_code", "read", "read_bytes",
    "read_text", "recv", "rglob", "send", "unlink", "urlopen", "write", "write_bytes", "write_text",
}
UNSAFE_NAMES = {
    "__builtins__", "__class__", "__dict__", "__getattribute__", "__globals__", "__import__", "__loader__",
    "__spec__", "__subclasses__", "breakpoint", "builtins", "eval", "exec", "getattr", "globals",
    "importlib", "input", "io", "locals", "open", "os", "pathlib", "print", "shutil", "socket", "sqlite3",
    "subprocess", "sys", "urllib", "vars",
}

ALLOWED_IMPORTS = {
    "contracts.benefit_rules": set(),
    "parsing.benefit_rules": {"parsing.documents", "parsing.printed_tables", "parsing.table_grid", "parsing.table_placement"},
    "parsing.printed_tables": {"contracts.table_records", "contracts.text_normalization", "parsing.table_grid"},
    "sources.law.benefit_rules": {"contracts.benefit_rules", "infra.checked_files", "infra.common", "sources.law.benefit",
                                  "sources.law.drug"},
    "l1.benefit_rules": {"contracts.benefit_rules", "contracts.notice_links", "l1.benefit_records", "parsing.benefit",
                         "parsing.benefit_rules", "sources.law.benefit", "sources.law.benefit_rules"},
    "sources.law.fee_list": {"sources.law.drug"},
    "cli.procedure_names": {"contracts.stage4b", "search.stage4b", "contracts.criterion_codes", "contracts.procedure_names", "infra.common",
                            "parsing.documents", "parsing.fee_list", "search.local", "search.query_shape",
                            "sources.law.fee_list", "storage.search_records", "storage.stage4b", "verify.coverage"},
    "cli.check_permit_route_evidence": {"search.permit_route_audit", "storage.product_identity"},
    "cli.rebuild_permit_link_coverage": {
        "infra.common", "search.permit_crosswalk", "storage.product_identity",
    },
    "cli.rebuild_product_identity_coverage": {
        "infra.common", "search.product_identity_normalize", "storage.hira_products",
    },
    "cli.fetch_material_observation": {"contracts.paths", "contracts.stage4b",
                                       "sources.hira.material_observation", "storage.material_observation"},
    "contracts.stage4b": set(),
    "verify.stage4b_links": {"contracts.coverage_dates", "contracts.stage4b", "infra.common", "storage.search_records", "storage.stage4b",
                             "verify.site_links"},
    "l1.selective_target_classes": {"l1.selective_benefit"},
    "l1.target_cost_special": {"l1.copay_exception"},
    "contracts.public_search": set(),
    "contracts.reviewed_branch_records": {"contracts.source_authorization"},
    "search.stage4b": {"contracts.coverage_dates", "contracts.stage4b", "search.query_shape", "storage.search_records", "storage.stage4b"},
    "site.stage4b": {"contracts.reviewed_branch_records", "contracts.public_search", "contracts.source_authorization", "contracts.stage4b", "site.assets", "site.coverage", "site.source_manifest"},
    "contracts.source_authorization": {"contracts.mfds_permits"},
    "contracts.mfds_permits": set(),
    "contracts.lookup_text": set(),
    "contracts.notice_links": set(),
    "contracts.omitted_clauses": set(),
    "contracts.permit_names": set(),
    "site.source_manifest": {"contracts.procedure_names", "contracts.notice_links", "contracts.criterion_codes", "contracts.criteria_constants", "contracts.criterion_text",
                             "contracts.public_paths", "contracts.source_authorization", "contracts.table_records", "contracts.mfds_permits",
                             "contracts.site_series", "contracts.onc_titles", "contracts.public_search", "contracts.reviewed_branch_records", "contracts.stage4b", "infra.common"},
    "sources.hira.material_observation": {"contracts.coverage_dates", "contracts.stage4b"},
    "storage.material_observation": {"contracts.coverage_dates", "contracts.stage4b"},
    "storage.stage4b": {"contracts.coverage_dates", "contracts.stage4b", "infra.common", "storage.material_observation"},
    "cli.audit_material_bridges": {"infra.common", "verify.material_bridges"},
    "cli.audit_material_current": {"infra.common", "verify.audit_output", "verify.material_current"},
    "cli.build_material_history": {"infra.common", "l1.material_history", "verify.audit_output",
                                   "verify.material_history", "verify.material_snapshot"},
    "cli.build_material_ledger": {"infra.common", "verify.audit_output", "verify.material_snapshot"},
    "cli.build_material_ledger_sample": {"infra.common", "l1.material_sample", "verify.audit_output"},
    "cli.conversion_factor": {"contracts.coverage_dates", "contracts.ledger", "infra.common", "l1.conversion_factor",
                              "storage.l1", "verify.conversion_factor"},
    "cli.copay_exception": {"contracts.coverage_dates", "contracts.ledger", "infra.common", "l1.copay_exception",
                            "storage.l1", "verify.copay_exception"},
    "cli.selective_benefit": {"contracts.coverage_dates", "contracts.ledger", "infra.common", "l1.selective_benefit",
                              "storage.l1", "verify.selective_benefit"},
    "cli.eval_search": {"search.evaluation"},
    "cli.link_material_criteria": {"infra.common", "parsing.documents", "site.criterion", "site.data",
                                   "verify.audit_output", "verify.material_relations", "verify.series"},
    "cli.measure_material_ledger": {"contracts.ledger", "infra.common", "verify.material_measurements"},
    "cli.replay_ledger": {"contracts.coverage_dates", "contracts.ledger", "infra.common", "storage.l1",
                          "verify.audit_output"},
    "contracts.ledger": {"contracts.coverage_dates"},
    "l1.conversion_factor": {"parsing.conversion_factor"},
    "l1.copay_exception": {"l1.copay_exception_sources", "parsing.copay_exception"},
    "l1.copay_exception_sources": set(),
    "l1.selective_benefit": {"l1.selective_benefit_sources", "parsing.selective_benefit"},
    "l1.selective_benefit_sources": set(),
    "l1.ledger_schedule": set(),
    "l1.material_history": {"l1.material_ledger", "parsing.material_full"},
    "l1.material_ledger": {"parsing.material_full", "parsing.material_fx_annex"},
    "l1.material_sample": {"l1.material_ledger", "parsing.material_sample", "parsing.material_workbook"},
    "parsing.conversion_factor": {"parsing.documents"},
    "parsing.copay_exception": {"parsing.conversion_factor", "parsing.documents"},
    "parsing.selective_benefit": {"parsing.conversion_factor", "parsing.documents"},
    "parsing.material_bridge_annex": {"parsing.material_workbook"},
    "parsing.material_december_annex": {"parsing.material_hira_reference", "parsing.material_workbook"},
    "parsing.material_full": {"parsing.material_workbook"},
    "parsing.material_fx_annex": {"parsing.material_workbook"},
    "parsing.material_hira_reference": {"parsing.material_workbook"},
    "parsing.material_sample": {"parsing.material_hira_reference", "parsing.material_workbook"},
    "parsing.material_workbook": {"contracts.coverage_dates"},
    "search.evaluation": {"contracts.coverage_dates", "search.evaluation_inputs", "search.evaluation_legacy",
                           "search.evaluation_records", "search.local", "storage.search_records"},
    "search.evaluation_inputs": {"search.evaluation_records"},
    "search.evaluation_legacy": {"search.evaluation_records", "search.local"},
    "search.evaluation_records": set(),
    "verify.audit_output": {"contracts.paths"},
    "verify.site_links": set(),
    "verify.conversion_factor": {"contracts.ledger", "l1.conversion_factor"},
    "verify.copay_exception": {"contracts.ledger", "l1.copay_exception", "l1.copay_exception_sources"},
    "verify.selective_benefit": {"contracts.ledger", "l1.selective_benefit"},
    "verify.material_bridges": {"l1.material_history", "l1.material_ledger", "parsing.material_bridge_annex",
                                "parsing.material_full", "parsing.material_hira_reference"},
    "verify.material_current": {"parsing.material_december_annex", "parsing.material_hira_reference",
                                "parsing.material_workbook", "verify.material_measurements"},
    "verify.material_history": {"contracts.ledger", "l1.ledger_schedule", "l1.material_history",
                                "l1.material_ledger", "verify.material_measurements", "verify.material_snapshot"},
    "verify.material_measurements": {"l1.ledger_schedule", "l1.material_ledger", "parsing.material_full",
                                     "parsing.material_hira_reference", "parsing.material_workbook"},
    "verify.material_relations": {"contracts.ledger", "infra.common", "l1.benefit_inputs", "l1.benefit_records",
                                  "l1.benefit_succession", "l1.ledger_schedule", "l1.material_history",
                                  "l1.material_ledger", "parsing.documents", "verify.material_history",
                                  "verify.material_snapshot"},
    "verify.material_snapshot": {"contracts.ledger", "l1.material_ledger"},
    "cli.adjacent": {"l1.adjacent", "l1.drug_price", "sources.law.adjacent"},
    "l1.drug_price": {"infra.common", "l1.adjacent", "parsing.documents", "parsing.drug_price", "sources.law.adjacent",
                      "sources.law.benefit", "storage.l1"},
    "parsing.drug_price": {"parsing.adjacent", "parsing.documents"},
    "l1.adjacent": {"infra.common", "parsing.adjacent", "parsing.documents", "sources.law.adjacent",
                    "sources.law.benefit", "storage.l1"},
    "parsing.adjacent": {"parsing.documents"},
    "sources.law.adjacent": {"infra.checked_files", "infra.common", "sources.law.benefit", "sources.law.drug"},
    "cli.audit_attachment_cache": {
        "contracts.research_paths", "infra.attachment_urls", "infra.common", "sources.hira.cache",
    },
    "cli.audit_hira_drug": {
        "contracts.paths", "infra.checked_files", "infra.common", "l1.drug_evidence", "l1.mohw_drug",
        "parsing.hira_drug", "sources.hira.drug_portal", "storage.hira_snapshot", "storage.l1",
        "storage.normalized", "verify.hira_audit", "verify.hira_snapshot",
    },
    "cli.check_site_links": {"verify.site_links", "verify.stage4b_links"},
    "cli.build_mfds_db": {"contracts.mfds_paths", "storage.mfds_db"},
    "cli.build_semantic_preview": {"contracts.paths", "site.semantic.build"},
    "cli.embed_items": {"contracts.paths", "contracts.research_paths", "infra.common", "search.semantic.build"},
    "cli.rules": {
        "contracts.paths", "contracts.research_paths", "ontology.aliases", "rules.compare", "rules.evaluate",
        "rules.ontology", "sources.law.adjacent", "storage.rule_audit", "storage.rule_review",
    },
    "cli.build_site": {
        "contracts.omitted_clauses", "contracts.reviewed_branch_records", "l1.benefit_inputs",
        "contracts.paths", "contracts.publication", "contracts.site_series", "infra.common", "ingest.publication", "site.build",
        "contracts.ledger", "contracts.stage4b", "l1.selective_target_classes", "l1.target_cost_special", "storage.stage4b",
        "site.inputs", "site.publish", "storage.criteria_db", "storage.fingerprints", "storage.normalized", "storage.qa_sources",
        "l1.drug_evidence", "parsing.documents", "storage.l1", "verify.book_text", "verify.hira_audit", "verify.hira_snapshot", "verify.series", "verify.coverage", "site.urls",
        "verify.relation_publication", "search.product_membership",
        "search.permit_crosswalk", "site.semantic.publication", "contracts.source_authorization", "site.source_manifest", "verify.hira_faq", "verify.source_release",
        "storage.search_records",
    },
    "verify.source_slices": set(),
    "verify.source_release": {"contracts.procedure_names", "contracts.reviewed_branch_records", "infra.common", "contracts.criterion_codes", "contracts.lookup_scoring", "contracts.onc_titles",
                              "contracts.site_series", "contracts.source_authorization", "contracts.lookup_text",
                              "contracts.mfds_permits", "contracts.paths", "storage.product_identity",
                              "verify.source_artifacts", "verify.source_lookup", "verify.source_shards", "verify.source_slices", "verify.source_targets"},
    "verify.source_artifacts": {"contracts.hira_products", "contracts.source_authorization"},
    "verify.source_lookup": {"contracts.lookup_scoring", "contracts.lookup_text", "contracts.onc_titles",
                             "contracts.permit_names", "contracts.product_names"},
    "verify.source_shards": {"contracts.reviewed_branch_records", "contracts.source_authorization", "contracts.stage4b"},
    "verify.source_targets": {"contracts.source_authorization", "contracts.mfds_permits"},
    "cli.consolidate_benefit": {
        "contracts.paths", "contracts.research_paths", "l1.benefit_audit", "sources.law.benefit", "storage.l1",
    },
    "cli.consolidate_drug": {
        "contracts.paths", "infra.common", "l1.drug_evidence", "l1.mohw_drug", "parsing.hira_drug", "storage.l1",
    },
    "cli.fetch_hira": {
        "infra.collection_outcome",
        "contracts.research_paths", "infra.checked_files", "infra.common", "parsing.hira_guideline_pdf",
        "parsing.hira_onc_history", "sources.hira.boards",
        "sources.hira.cache", "sources.hira.guideline", "sources.hira.onc",
    },
    "cli.fetch_hira_products": {"infra.collection_outcome", "contracts.hira_products", "contracts.paths", "infra.common", "sources.hira.products",
                                "storage.hira_products"},
    "cli.fetch_law": {"infra.collection_outcome", "sources.law.drug"},
    "cli.fetch_law_benefit": {
        "infra.collection_outcome",
        "contracts.paths", "contracts.research_paths", "infra.attachment_refresh", "infra.checked_files", "l1.benefit_rules",
        "sources.law.benefit", "sources.law.benefit_rules", "storage.l1",
    },
    "cli.fetch_qa_sources": {
        "contracts.paths", "infra.attachment_urls", "infra.checked_files", "infra.common",
        "sources.hira.qa", "sources.law.drug", "sources.law.mohw", "sources.law.renditions", "storage.qa_sources",
    },
    "cli.fetch_mfds": {"infra.collection_outcome", "infra.common", "sources.mfds.collector", "storage.mfds_state"},
    "cli.hira_drug": {
        "contracts.criteria_constants", "contracts.text_normalization", "infra.common", "l1.drug_evidence",
        "parsing.hira_drug", "sources.hira.cache", "storage.hira_snapshot", "storage.normalized",
        "verify.hira_audit", "verify.hira_snapshot",
    },
    "cli.ingest": {"contracts.publication", "ingest.drug", "l1.drug_changes", "parsing.documents", "verify.hira_snapshot"},
    "cli.ontology": {"contracts.paths", "ontology.build", "ontology.hira_snapshot", "ontology.output", "ontology.schema"},
    "cli.relations": {"contracts.ingredient_keys", "contracts.onc_titles", "contracts.paths", "contracts.relations",
                      "l1.drug_evidence", "ontology.relations", "verify.relation_publication", "verify.relations"},
    "contracts.relations": set(),
    "contracts.code_tokens": {"contracts.portable_patterns"},
    "contracts.quantity_terms": {"contracts.list_markers", "contracts.portable_patterns"},
    "contracts.list_markers": set(),
    "contracts.portable_patterns": set(),
    "contracts.ontology_checks": {
        "contracts.code_tokens", "contracts.coverage_dates", "contracts.quantity_terms",
        "contracts.relations", "contracts.source_authorization", "contracts.lookup_text",
        "contracts.portable_patterns", "contracts.treatment_line",
    },
    "contracts.treatment_line": set(),
    "ontology.relations": {"contracts.coverage_display", "contracts.ingredient_keys", "contracts.onc_titles", "contracts.relations"},
    "contracts.ingredient_keys": set(),
    "search.drug_targets": {"contracts.criterion_codes", "contracts.ingredient_keys", "contracts.moiety_synonyms",
                            "contracts.product_names",
                            "search.product_membership", "search.query_shape"},
    "search.product_membership": {"contracts.ingredient_keys", "contracts.moiety_synonyms", "contracts.product_names"},
    "search.hira_faq": {"search.drug_targets", "search.names", "search.product_identity", "search.products",
                        "search.query_shape"},
    "verify.hira_faq": {"infra.common", "parsing.documents", "sources.hira.boards", "sources.hira.cache",
                        "verify.series"},
    "contracts.moiety_synonyms": set(),
    "contracts.instruction_placements": set(),
    "site.targets": {"contracts.coverage_dates", "contracts.hira_products", "contracts.site_series", "search.drug_targets",
                     "contracts.mfds_permits",
                     "search.names", "site.assets", "site.coverage", "site.criterion", "site.data", "site.metadata", "site.urls"},
    "verify.relation_publication": {"contracts.notice_links", "contracts.paths", "contracts.relations", "contracts.site_series",
                                    "sources.hira.boards"},
    "verify.relations": {"contracts.relations", "parsing.benefit", "parsing.documents", "parsing.embedded_annex", "parsing.hira_drug", "parsing.sheet_tables"},
    "cli.outline_export": {"ingest.outline_export"},
    "cli.parse_benefit": {
        "contracts.research_paths", "infra.checked_files", "infra.common", "l1.benefit_inputs",
        "parsing.benefit", "sources.law.benefit",
    },
    "cli.parse_hira_guideline": {"contracts.research_paths", "l1.hira_guideline"},
    "cli.parse_hira_onc": {"contracts.research_paths", "l1.hira_onc"},
    "cli.hira_onc_notices": {
        "contracts.coverage_dates", "contracts.paths", "contracts.research_paths", "infra.common",
        "l1.hira_onc_notices", "parsing.documents", "verify.onc_notices",
    },
    "cli.search": {"contracts.notice_links", "contracts.everyday_names", 
        "contracts.coverage_dates", "contracts.mfds_permits", "contracts.stage4b", "search.stage4b", "contracts.source_authorization",
        "contracts.ontology_checks", "search.response", "search.permit_crosswalk", "storage.product_identity",
        "contracts.hira_products", "contracts.paths", "contracts.site_series", "contracts.criterion_codes", "search.local",
        "search.drug_targets", "search.finder", "search.mfds_indexes", "search.products", "search.query_shape",
        "site.presentation.search_report", "site.urls",
        "storage.search_records", "verify.relation_publication", "l1.drug_evidence",
        "contracts.coverage_display", "storage.hira_snapshot", "verify.hira_snapshot",
    },
    "cli.shadow_benefit": {
        "infra.checked_files", "infra.common", "l1.benefit_inputs", "l1.benefit_records",
        "l1.benefit_succession", "l1.mohw_benefit", "parsing.benefit", "parsing.documents",
        "site.build", "site.criterion", "site.data", "site.inputs", "sources.law.benefit", "verify.series",
    },
    "cli.verify": {"contracts.paths", "contracts.publication", "contracts.site_series", "site.urls",
                   "verify.coverage", "verify.runner", "verify.series"},
    "contracts.criteria_constants": set(),
    "contracts.criterion_text": {
        "contracts.criteria_constants", "contracts.table_records", "contracts.text_normalization",
    },
    "contracts.drug_l1": set(),
    "contracts.ledger_successions": set(),
    "contracts.hira_records": set(),
    "contracts.law_fields": set(),
    "contracts.hira_products": set(),
    "contracts.everyday_names": set(),
    "contracts.lookup_scoring": set(),
    "contracts.mfds_paths": {"contracts.paths"},
    "contracts.paths": set(),
    "contracts.product_names": set(),
    "contracts.carried_criteria": {"contracts.criteria_constants", "contracts.text_normalization"},
    "contracts.collection": set(),
    "contracts.coverage_dates": set(),
    "contracts.coverage_display": {"contracts.benefit_rules", "contracts.text_normalization"},
    "contracts.public_paths": set(),
    "contracts.publication": {"contracts.site_series"},
    "contracts.site_series": set(),
    "contracts.onc_scope": set(),
    "contracts.onc_titles": set(),
    "cli.onc_title_names": {"contracts.onc_titles", "contracts.paths", "storage.mfds"},
    "contracts.research_paths": {"contracts.paths"},
    "contracts.table_records": set(),
    "contracts.table_text": {"contracts.table_records"},
    "contracts.text_normalization": set(),
    "infra.attachment_refresh": {"infra.common"},
    "infra.pagination": set(),
    "infra.attachment_urls": {"infra.common"},
    "infra.checked_files": {"infra.common"},
    "infra.clock": set(),
    "infra.collection_outcome": {"infra.common"},
    "infra.common": {"contracts.paths", "infra.http"},
    "infra.http": set(),
    "ingest.drug": {
        "contracts.carried_criteria", "contracts.criteria_constants", "contracts.criterion_text",
        "contracts.text_normalization", "infra.common", "ingest.paragraphs", "parsing.criteria_annex",
        "parsing.change_tables", "parsing.documents", "parsing.embedded_annex", "parsing.shared_qa", "sources.law.renditions", "storage.fingerprints",
        "storage.normalized", "storage.qa_sources", "storage.shared_qa",
    },
    "l1.drug_changes": {"contracts.law_fields", "l1.benefit_patch", "parsing.benefit"},
    "parsing.embedded_annex": {"parsing.change_tables", "parsing.criteria_annex", "parsing.documents"},
    "parsing.change_tables": {"contracts.criteria_constants", "contracts.text_normalization"},
    "ingest.outline_export": {"contracts.notice_links", 
        "contracts.table_records", "contracts.table_text", "infra.common", "parsing.outline",
        "storage.criteria_db", "storage.fingerprints",
    },
    "ingest.paragraphs": {
        "contracts.criterion_text", "contracts.publication", "parsing.documents", "sources.law.renditions",
    },
    "ingest.publication": {
        "contracts.criterion_text", "ingest.paragraphs",
    },
    "l1.benefit_audit": {
        "infra.checked_files", "l1.benefit_inputs", "l1.benefit_portal", "l1.benefit_records",
        "l1.mohw_benefit", "sources.law.benefit", "storage.l1",
    },
    "l1.benefit_effective": {"l1.benefit_patch", "l1.benefit_records", "parsing.benefit"},
    "contracts.notice_links": set(),
    "l1.benefit_inputs": {
        "contracts.notice_links", "contracts.instruction_placements", "contracts.reviewed_branch_records", "infra.common",
        "parsing.benefit", "parsing.benefit_rulebook", "parsing.documents", "parsing.printed_tables", "sources.law.benefit",
        "sources.law.renditions",
    },
    "l1.benefit_lists": {"l1.benefit_patch"},
    "l1.benefit_patch": {"l1.benefit_records", "parsing.benefit"},
    "l1.benefit_portal": {
        "infra.common", "l1.benefit_patch", "l1.benefit_records", "parsing.benefit", "parsing.hira_drug",
    },
    "l1.benefit_records": {"contracts.text_normalization", "infra.common"},
    "l1.benefit_stays": {"contracts.notice_links", "l1.benefit_records"},
    "l1.benefit_rulebook": {"l1.benefit_patch", "l1.benefit_records", "parsing.benefit"},
    "l1.benefit_succession": set(),
    "l1.drug_evidence": {
        "contracts.criteria_constants", "contracts.drug_l1", "contracts.law_fields", "contracts.publication",
        "contracts.text_normalization", "infra.common", "l1.mohw_drug", "parsing.hira_drug",
        "sources.hira.cache", "sources.hira.drug_portal", "storage.l1",
    },
    "l1.hira_guideline": {
        "contracts.hira_records", "infra.checked_files", "l1.hira_records", "parsing.hira_dates",
        "parsing.hira_guideline", "storage.l1",
    },
    "l1.hira_onc": {
        "contracts.hira_records", "l1.hira_onc_changes", "l1.hira_onc_reconciliation", "l1.hira_records",
        "parsing.documents", "parsing.hira_onc", "parsing.hira_onc_history", "parsing.hira_onc_pdf",
        "storage.l1",
    },
    "l1.hira_onc_changes": {"contracts.hira_records", "parsing.hira_onc"},
    "l1.hira_onc_notices": {
        "contracts.ledger", "contracts.onc_scope", "contracts.onc_titles", "l1.hira_records", "parsing.documents",
        "parsing.hira_dates",
        "parsing.hira_onc", "parsing.hira_onc_notices", "sources.hira.onc", "storage.l1",
    },
    "l1.hira_onc_reconciliation": {"parsing.hira_onc"},
    "l1.hira_records": {"contracts.hira_records", "contracts.text_normalization", "infra.checked_files"},
    "l1.mohw_benefit": {
        "contracts.ledger_successions", "contracts.text_normalization", "infra.common", "l1.benefit_effective",
        "l1.benefit_lists", "l1.benefit_patch", "l1.benefit_portal", "l1.benefit_records", "l1.benefit_rulebook", "l1.benefit_stays",
        "parsing.benefit",
        "sources.law.benefit",
    },
    "l1.mohw_drug": {
        "contracts.criteria_constants", "contracts.drug_l1", "contracts.law_fields", "contracts.ledger_successions",
        "contracts.notice_links", "contracts.text_normalization", "infra.checked_files", "infra.common",
        "parsing.hira_drug", "storage.l1",
    },
    "parsing.annex_boundaries": {
        "contracts.criteria_constants", "contracts.text_normalization", "parsing.annex_titles",
        "parsing.table_ownership", "parsing.table_placement",
    },
    "parsing.annex_titles": {"contracts.criteria_constants"},
    "parsing.benefit": {"contracts.text_normalization", "parsing.documents", "parsing.sheet_tables",
                        "parsing.table_placement"},
    "parsing.benefit_rulebook": {"parsing.benefit", "parsing.documents"},
    "parsing.criteria_annex": {
        "contracts.criteria_constants", "contracts.table_records", "contracts.text_normalization",
        "parsing.annex_boundaries", "parsing.documents", "parsing.outline", "parsing.shared_qa",
        "parsing.table_placement",
    },
    "parsing.documents": {
        "contracts.table_records", "contracts.text_normalization", "parsing.table_grid",
        "parsing.table_placement",
    },
    "parsing.hira_dates": set(),
    "parsing.hira_drug": {"contracts.text_normalization"},
    "parsing.hira_guideline": {"contracts.hira_records", "parsing.documents", "parsing.hira_dates"},
    "parsing.hira_guideline_pdf": {"contracts.site_series"},
    "parsing.hira_onc": {
        "contracts.hira_records", "contracts.text_normalization", "parsing.documents", "parsing.hira_dates",
    },
    "parsing.hira_onc_history": {"contracts.site_series", "parsing.hira_dates"},
    "parsing.hira_onc_notices": {"parsing.documents", "parsing.hira_dates", "parsing.hira_onc"},
    "parsing.hira_onc_pdf": {"contracts.hira_records", "contracts.onc_titles", "parsing.hira_onc", "parsing.hira_onc_history"},
    "parsing.mfds_text": {"contracts.criteria_constants"},
    "parsing.outline": {"contracts.list_markers", "contracts.table_records", "contracts.table_text"},
    "parsing.sheet_tables": {"parsing.documents"},
    "parsing.shared_qa": {
        "contracts.table_records", "contracts.text_normalization", "parsing.outline", "parsing.table_placement",
    },
    "parsing.table_grid": {"contracts.table_records"},
    "parsing.table_ownership": {
        "contracts.criteria_constants", "contracts.text_normalization", "parsing.table_grid",
    },
    "parsing.table_placement": {
        "contracts.table_records", "contracts.table_text", "contracts.text_normalization", "parsing.table_grid",
    },
    "ontology.aliases": {"contracts.text_normalization"},
    "ontology.build": {"contracts.criterion_codes", "contracts.procedure_names", "ontology.clinical", "ontology.drugs", "ontology.schema", "ontology.vocabulary",
                       "storage.fingerprints", "storage.hira_snapshot"},
    "ontology.clinical": {"ontology.schema", "ontology.vocabulary"},
    "ontology.drugs": {"contracts.product_names", "ontology.clinical", "ontology.schema", "storage.mfds_public"},
    "ontology.hira_snapshot": set(),
    "ontology.output": {"ontology.schema"},
    "ontology.schema": set(),
    "ontology.vocabulary": {"ontology.schema"},
    "rules.evaluate": set(),
    "rules.ontology": {"ontology.schema"},
    "rules.compare": {"contracts.text_normalization", "ontology.aliases", "rules.evaluate", "storage.rule_defaults"},
    "search.semantic.build": {"contracts.lookup_scoring", "storage.semantic"},
    "site.semantic.build": {"search.semantic.build", "site.publish"},
    "site.semantic.publication": {"contracts.notice_links", "contracts.procedure_names", "contracts.criterion_text", "contracts.lookup_scoring", "contracts.onc_titles",
                                  "contracts.lookup_text", "infra.common", "search.semantic.build",
                                  "site.urls", "storage.semantic"},
    "storage.rule_audit": {"contracts.paths", "storage.rule_defaults"},
    "storage.rule_defaults": set(),
    "storage.rule_review": {"contracts.paths", "storage.rule_defaults"},
    "storage.semantic": {"infra.common"},
    "contracts.criterion_codes": {"contracts.hira_products"},
    "contracts.procedure_names": {"contracts.criterion_codes"},
    "parsing.fee_list": set(),
    "search.indexes": {"contracts.criteria_constants", "contracts.criterion_text", "contracts.site_series", "contracts.criterion_codes"},
    "search.criterion_fields": {"contracts.site_series"},
    "search.finder": {"search.mfds_indexes"},
    "search.criteria_slices": {"contracts.coverage_dates", "contracts.site_series", "contracts.text_normalization", "search.criterion_fields", "search.finder", "search.mfds_indexes", "search.query_shape"},
    "search.local": {"contracts.everyday_names", "contracts.procedure_names", "contracts.criteria_constants", "contracts.lookup_scoring", "contracts.lookup_text",
                     "contracts.criterion_codes", "contracts.source_authorization", "search.criterion_fields", "search.query_shape", "storage.search_records"},
    "search.response": {"contracts.code_tokens", "contracts.notice_links", "contracts.coverage_dates", "contracts.ontology_checks",
                        "contracts.site_series", "contracts.source_authorization", "contracts.lookup_text"},
    "search.mfds_indexes": {"contracts.mfds_permits", "contracts.product_names", "search.names", "search.query_shape"},
    "search.mfds_match": set(),
    "search.products": {"contracts.criteria_constants", "contracts.hira_products", "contracts.ingredient_keys", "contracts.product_names",
                        "contracts.coverage_dates", "contracts.criterion_codes", "search.names", "search.product_identity",
                        "search.product_membership", "search.query_shape"},
    "search.product_identity": {"contracts.criteria_constants", "contracts.hira_products", "contracts.product_names", "search.query_shape"},
    "search.product_identity_normalize": {"search.product_membership"},
    "search.permit_route_audit": {"search.permit_links", "search.product_identity_normalize"},
    "search.permit_links": {"contracts.ingredient_keys", "contracts.mfds_permits"},
    "search.permit_crosswalk": {"contracts.moiety_synonyms",
                                 "contracts.product_names", "search.permit_links", "search.permit_route_audit",
                                 "search.product_identity_normalize", "search.product_membership"},
    "search.product_shards": {"contracts.hira_products", "search.query_shape"},
    "search.query_shape": {"contracts.everyday_names", "contracts.procedure_names", "contracts.coverage_dates", "contracts.criteria_constants", "contracts.criterion_codes",
                           "contracts.stage4b", "contracts.text_normalization", "contracts.treatment_line"},
    "search.names": {"contracts.criteria_constants", "contracts.permit_names", "contracts.product_names", "search.mfds_match"},
    "site.annex": {"contracts.public_paths", "site.criterion", "site.data", "site.metadata"},
    "site.assets": set(),
    "site.build": {
        "contracts.lookup_scoring",
        "search.criteria_slices",
        "contracts.criterion_codes", "contracts.hira_products", "contracts.reviewed_branch_records", "contracts.site_series", "contracts.source_authorization",
        "search.drug_targets", "search.indexes", "search.mfds_indexes", "search.names",
        "search.products", "search.product_shards", "search.hira_faq", "site.annex", "site.assets", "site.criterion",
        "site.catalog", "site.changes", "site.coverage", "site.data", "site.home", "site.inputs", "site.metadata", "site.presentation.tables",
        "site.source_manifest", "site.stage4b", "site.targets", "site.urls",
    },
    "site.changes": {"contracts.coverage_dates", "contracts.site_series", "search.names", "site.assets", "site.urls"},
    "site.coverage": {"search.names", "site.assets"},
    "site.criterion": {"contracts.notice_links", "contracts.omitted_clauses", "contracts.coverage_dates", "contracts.site_series", "search.drug_targets", "search.names", "site.assets", "site.coverage", "site.data", "site.metadata", "site.presentation.body", "site.urls"},
    "site.data": {"contracts.criterion_text", "contracts.site_series"},
    "site.catalog": {"contracts.coverage_display", "contracts.site_series", "site.assets", "site.coverage", "site.urls"},
    "site.home": {"contracts.everyday_names", "contracts.source_authorization", "contracts.stage4b", "contracts.criteria_constants", "contracts.hira_products", "search.drug_targets", "search.names", "site.assets", "site.catalog", "site.coverage", "site.metadata", "site.urls"},
    "site.inputs": {
        "contracts.collection", "storage.collection",
        "storage.stage4b",
        "contracts.publication", "storage.class_names", "storage.hira_products", "storage.hira_snapshot", "storage.mfds_public",
        "storage.mfds_state", "storage.product_identity", "search.permit_crosswalk",
    },
    "site.metadata": {"contracts.collection", "search.names", "site.assets", "site.urls"},
    "site.presentation.body": {
        "contracts.criteria_constants", "contracts.table_records", "site.presentation.criterion",
        "site.presentation.tables",
    },
    "site.presentation.criterion": {"contracts.criterion_text"},
    "site.presentation.search_report": {"contracts.notice_links", 
        "contracts.mfds_permits",
        "contracts.stage4b",
        "contracts.criteria_constants", "contracts.hira_products", "contracts.site_series", "search.local", "site.urls",
    },
    "site.presentation.tables": {"contracts.public_paths", "contracts.table_records"},
    "site.publish": set(),
    "site.urls": set(),
    "sources.hira.boards": {"infra.collection_outcome", "infra.pagination", "parsing.hira_dates", "parsing.hira_drug", "sources.hira.cache"},
    "sources.hira.cache": {
        "contracts.criteria_constants", "contracts.research_paths", "contracts.text_normalization",
        "infra.attachment_refresh", "infra.attachment_urls", "infra.checked_files", "infra.common",
        "infra.http", "parsing.hira_drug",
    },
    "sources.hira.drug_portal": {
        "contracts.law_fields", "infra.checked_files", "infra.common", "parsing.hira_drug", "sources.law.drug",
    },
    "sources.hira.guideline": {"infra.pagination", "parsing.hira_dates", "sources.hira.boards"},
    "sources.hira.products": {"contracts.hira_products", "infra.common"},
    "sources.hira.qa": {
        "infra.checked_files", "infra.common", "parsing.documents", "parsing.hira_drug",
        "sources.hira.boards", "sources.hira.cache", "sources.law.drug",
    },
    "sources.hira.onc": {"parsing.documents", "parsing.hira_dates", "parsing.hira_onc_history"},
    "sources.law.benefit": {
        "contracts.research_paths", "infra.attachment_refresh", "infra.attachment_urls", "infra.checked_files",
        "infra.collection_outcome", "infra.common", "infra.http", "parsing.hira_drug", "sources.hira.drug_portal", "sources.law.drug",
        "contracts.notice_links", "sources.law.benefit_board",
    },
    "sources.law.benefit_board": {
        "contracts.notice_links", "infra.attachment_urls", "infra.common", "parsing.benefit", "parsing.documents",
        "parsing.hira_dates", "sources.law.drug", "sources.law.mohw",
    },
    "sources.law.drug": {"contracts.carried_criteria", "infra.collection_outcome", "infra.common", "infra.pagination"},
    "sources.law.mohw": {
        "infra.attachment_urls", "infra.checked_files", "infra.common", "parsing.documents",
        "parsing.hira_dates", "sources.law.drug", "sources.law.renditions",
    },
    "sources.law.renditions": {"infra.common"},
    "sources.mfds.client": {
        "contracts.criteria_constants", "infra.common", "parsing.mfds_text", "sources.mfds.history_html",
        "sources.mfds.merge",
    },
    "sources.mfds.collector": {
        "infra.collection_outcome",
        "contracts.criteria_constants", "contracts.mfds_paths", "infra.clock", "infra.common",
        "parsing.mfds_text", "sources.mfds.client", "sources.mfds.history_html", "sources.mfds.merge",
    },
    "sources.mfds.history_html": {"contracts.criteria_constants", "parsing.mfds_text"},
    "sources.mfds.merge": {
        "contracts.criteria_constants", "contracts.mfds_permits", "infra.clock", "infra.common", "parsing.mfds_text",
    },
    "storage.class_names": {"contracts.paths"},
    "storage.collection": {"contracts.carried_criteria", "contracts.collection", "contracts.coverage_dates", "infra.common"},
    "storage.criteria_db": {"infra.common"},
    "storage.fingerprints": {"infra.common"},
    "storage.hira_snapshot": {"infra.common"},
    "storage.l1": {"infra.checked_files", "infra.common"},
    "storage.mfds": {"contracts.criteria_constants", "contracts.mfds_paths", "infra.clock", "infra.common"},
    "storage.mfds_db": {"contracts.criteria_constants", "storage.mfds", "storage.mfds_state"},
    "storage.mfds_public": {"contracts.source_authorization", "infra.common"},
    "storage.mfds_state": {"infra.common"},
    "storage.product_identity": {"contracts.hira_products", "contracts.mfds_permits", "infra.common", "storage.hira_products"},
    "storage.normalized": {"contracts.criteria_constants", "contracts.paths"},
    "storage.qa_sources": {"contracts.carried_criteria", "contracts.criteria_constants", "infra.checked_files", "infra.common"},
    "storage.hira_products": {"contracts.hira_products", "infra.checked_files", "infra.common"},
    "storage.search_records": {
        "contracts.collection", "storage.collection",
        "contracts.source_authorization", "contracts.stage4b",
        "contracts.coverage_dates", "storage.hira_snapshot",
        "contracts.coverage_display", "contracts.criteria_constants", "contracts.hira_products", "contracts.ingredient_keys", "contracts.paths", "storage.fingerprints",
    },
    "storage.shared_qa": {"infra.common"},
    "verify.db": {"contracts.criteria_constants"},
    "verify.hira_audit": {
        "contracts.criteria_constants", "contracts.text_normalization", "l1.drug_evidence",
        "parsing.hira_drug", "sources.hira.cache", "verify.hira_snapshot",
    },
    "verify.hira_snapshot": {
        "contracts.criteria_constants", "contracts.text_normalization", "infra.common", "l1.drug_evidence",
        "parsing.hira_drug", "storage.hira_snapshot",
    },
    "verify.law": {"contracts.notice_links", "parsing.change_tables", "parsing.embedded_annex",
        "contracts.criteria_constants", "contracts.text_normalization", "infra.common", "parsing.documents",
        "parsing.shared_qa", "sources.law.renditions", "storage.class_names", "storage.qa_sources", "storage.shared_qa",
        "verify.hira_snapshot", "verify.outline", "verify.tables",
    },
    "verify.mfds": {"storage.mfds"},
    "verify.outline": {"parsing.outline"},
    "verify.runner": {
        "infra.common", "parsing.documents", "parsing.outline", "storage.mfds", "storage.normalized",
        "verify.db", "verify.law", "verify.mfds", "verify.outline", "verify.tables",
    },
    "verify.book_text": {"contracts.lookup_scoring", "contracts.table_records"},
    "verify.collection_fallbacks": {"contracts.collection", "contracts.coverage_dates", "infra.common",
                                    "sources.law.benefit", "sources.law.benefit_rules", "sources.law.drug", "verify.law"},
    "verify.coverage": {"contracts.benefit_rules", "contracts.coverage_dates", "contracts.notice_links", "contracts.omitted_clauses", "contracts.coverage_display", "contracts.hira_products", "contracts.paths",
                        "contracts.onc_titles", "contracts.site_series", "infra.common", "l1.benefit_succession",
                        "contracts.criterion_codes", "contracts.ledger_successions", "contracts.source_authorization", "verify.series"},
    "verify.onc_notices": {"storage.collection", "contracts.coverage_dates", "contracts.ledger", "contracts.onc_scope", "contracts.onc_titles",
                           "infra.common"},
    "verify.series": {
        "contracts.onc_titles", "contracts.paths", "contracts.site_series", "infra.common", "verify.onc_notices", "l1.benefit_inputs", "l1.benefit_rules", "l1.mohw_benefit",
        "parsing.hira_dates", "parsing.hira_guideline", "parsing.hira_guideline_pdf", "parsing.hira_onc", "parsing.hira_onc_history", "parsing.hira_onc_pdf", "parsing.printed_tables", "sources.hira.boards", "sources.hira.cache", "sources.law.benefit",
    },
    "verify.tables": {
        "contracts.carried_criteria", "contracts.criteria_constants", "contracts.table_records", "contracts.table_text",
        "parsing.criteria_annex", "parsing.documents",
    },
}

LAYER_IMPORTS = {
    "contracts": set(),
    "infra": {"contracts"},
    "sources": {"contracts", "infra", "parsing"},
    "parsing": {"contracts"},
    "storage": {"contracts", "infra"},
    "ingest": {"contracts", "infra", "parsing", "sources", "storage"},
    "l1": {"contracts", "infra", "parsing", "sources", "storage"},
    "verify": {"contracts", "infra", "l1", "parsing", "sources", "storage"},
    "ontology": {"contracts", "storage"},
    "rules": {"contracts", "l1", "ontology", "storage"},
    "search": {"contracts", "storage"},
    "site": {"contracts", "infra", "storage", "search"},
}
CROSS_LAYER_EXCEPTIONS = set()


@cache
def project_spec(module):
    parent, _, leaf = module.rpartition(".")
    if parent:
        spec = project_spec(parent)
        if spec is None or spec.submodule_search_locations is None:
            return None
        locations = spec.submodule_search_locations
    else:
        locations = [str(ROOT)]
    spec = PathFinder.find_spec(leaf, locations)
    if spec is None:
        return None
    paths = [spec.origin] if spec.origin else spec.submodule_search_locations or []
    if any(Path(path).resolve().is_relative_to(ROOT) for path in paths):
        return spec
    return None


@pytest.fixture(scope="module")
def modules():
    paths = set((ROOT / PACKAGE).rglob("*.py")) | set(ROOT.glob("*.py"))
    modules = {}
    for path in sorted(paths):
        parts = path.relative_to(ROOT).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        name = ".".join(parts)
        assert name not in modules, name
        spec = project_spec(name)
        assert spec is not None and Path(spec.origin) == path, name
        modules[name] = ast.parse(path.read_bytes(), filename=str(path))
    return modules


def imported_modules(module, tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                spec = project_spec(module)
                package = module if spec.submodule_search_locations is not None else module.rpartition(".")[0]
                assert package, f"{module}:{node.lineno}에 잘못된 상대 import가 있습니다"
                source = resolve_name("." * node.level + source, package)
            yield source
            for alias in node.names:
                candidate = f"{source}.{alias.name}"
                if project_spec(candidate) is not None:
                    yield candidate


def project_imports(imports):
    for name in imports:
        parts = name.split(".")
        for length in range(1, len(parts) + 1):
            candidate = ".".join(parts[:length])
            if project_spec(candidate) is not None:
                yield candidate


def has_main_entry(module, tree):
    if module.rsplit(".", 1)[-1] == "__main__":
        return True
    for statement in tree.body:
        if isinstance(statement, ast.If):
            for condition in ast.walk(statement.test):
                match condition:
                    case (ast.Compare(left=ast.Name(id="__name__"), ops=[ast.Eq()],
                                      comparators=[ast.Constant(value="__main__")])
                          | ast.Compare(left=ast.Constant(value="__main__"), ops=[ast.Eq()],
                                        comparators=[ast.Name(id="__name__")])):
                        return True
    return False


def implementation_name(module):
    return module.removeprefix(f"{PACKAGE}.")


@pytest.fixture(scope="module")
def import_graph(modules):
    graph = {}
    for module, tree in modules.items():
        imports = set(imported_modules(module, tree))
        assert not any(name.partition(".")[0] == "importlib" for name in imports), module
        assert not any(name.partition(".")[0] == "scripts" for name in imports), module
        assert all(not isinstance(node, ast.Name) or node.id != "__import__" for node in ast.walk(tree)), module
        graph[module] = (set(project_imports(imports)) & modules.keys()) - {module}

        assert "runpy" not in imports, module
    return graph


def test_project_import_graph(import_graph):
    expected = {f"{PACKAGE}.{name}": {f"{PACKAGE}.{target}" for target in targets}
                for name, targets in ALLOWED_IMPORTS.items()}
    expected[PACKAGE] = set()
    expected.update({
        "build_site": {f"{PACKAGE}.cli.build_site"},
        "ingest": {f"{PACKAGE}.cli.ingest"},
        "search": {f"{PACKAGE}.cli.search"},
    })
    assert import_graph.keys() == expected.keys(), sorted(import_graph.keys() ^ expected.keys())
    for module, targets in import_graph.items():
        dependencies = targets - {PACKAGE}
        assert dependencies == expected[module], (module, dependencies ^ expected[module])
        if module not in ROOT_SHIMS:
            assert targets.isdisjoint(CLI_MODULES | ROOT_SHIMS), (module, targets)
    try:
        tuple(TopologicalSorter(import_graph).static_order())
    except CycleError as exc:
        pytest.fail("순환 import: " + " → ".join(exc.args[1]))


def test_site_metadata_does_not_import_collection_storage():
    subprocess.run([
        sys.executable, "-c",
        "import sys; import drug_criteria.site.metadata; "
        "assert 'drug_criteria.storage.collection' not in sys.modules; "
        "assert 'drug_criteria.infra.common' not in sys.modules",
    ], cwd=ROOT, check=True)


def test_cross_layer_imports(import_graph):
    exceptions = set()
    for module, targets in import_graph.items():
        if module == PACKAGE or module in CLI_MODULES | ROOT_SHIMS:
            continue
        source = implementation_name(module)
        layer = source.partition(".")[0]
        allowed = LAYER_IMPORTS[layer] | {layer}
        for target in targets - {PACKAGE}:
            dependency = implementation_name(target)
            if dependency.partition(".")[0] not in allowed:
                exceptions.add((source, dependency))
    assert exceptions == CROSS_LAYER_EXCEPTIONS, sorted(exceptions ^ CROSS_LAYER_EXCEPTIONS)


def test_main_entries_are_classified(modules):
    entries = {name for name, tree in modules.items() if has_main_entry(name, tree)}
    implementations = {f"{PACKAGE}.{name}" for name in IMPLEMENTATION_ENTRIES}
    expected = CLI_MODULES | implementations | ROOT_SHIMS
    assert entries == expected, sorted(entries ^ expected)


@pytest.mark.parametrize("path", sorted((ROOT / "scripts").glob("*.py")), ids=lambda path: path.name)
def test_script_delegates_to_one_cli(path):
    target = f"{PACKAGE}.cli.{path.stem}"
    assert target in CLI_MODULES
    expected = ast.parse(f'from {target} import main\nif __name__ == "__main__":\n    main()')
    assert ast.dump(ast.parse(path.read_text())) == ast.dump(expected)


def test_pure_modules_have_no_io(modules):
    pure = {f"{PACKAGE}.{name}" for name in PURE_MODULES}
    for module in sorted(pure):
        tree = modules[module]
        imports = set(imported_modules(module, tree))
        standard = {name for name in imports if project_spec(name) is None}
        name = implementation_name(module)
        contract_paths = PURE_CONTRACT_READERS.get(name, set())
        permitted_stdlib = PURE_STDLIB | ({"pathlib"} if contract_paths else set())
        if name == "search.product_membership":
            permitted_stdlib |= {"difflib"}
        if name in {"contracts.ontology_checks", "contracts.reviewed_branch_records"}:
            permitted_stdlib |= {"jsonschema"}
        assert standard <= permitted_stdlib, (module, standard - permitted_stdlib)
        project = set(project_imports(imports)) & modules.keys()
        resources = f"{PACKAGE}.storage.rule_defaults"
        if module == f"{PACKAGE}.rules.compare":
            declarations = [node for node in tree.body if isinstance(node, ast.ImportFrom) and node.module == resources]
            assert len(declarations) == 1
            assert {alias.name for alias in declarations[0].names} == {"l2_mappings", "rule_schema"}
            project.discard(resources)
        assert project <= pure | {PACKAGE}, (module, project - pure - {PACKAGE})
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                assert node.id not in UNSAFE_NAMES, (module, node.lineno, node.id)
            elif isinstance(node, ast.Attribute):
                if (node.attr == "read_text" and isinstance(node.value, ast.Name)
                        and node.value.id in contract_paths):
                    continue
                assert node.attr not in IO_MEMBERS | UNSAFE_NAMES, (module, node.lineno, node.attr)
            elif isinstance(node, ast.alias):
                assert node.name not in IO_MEMBERS | UNSAFE_NAMES | {"*"}, (module, node.lineno, node.name)


def test_pure_crosswalk_import_reads_package_contracts_only():
    subprocess.run(
        [sys.executable, "-c", '''
from pathlib import Path
root = (Path.cwd() / "drug_criteria/contracts").resolve()
def scoped_read(read):
    def checked(path, *args, **kwargs):
        assert path.resolve().is_relative_to(root) and path.suffix == ".json", path
        return read(path, *args, **kwargs)
    return checked
Path.read_text = scoped_read(Path.read_text)
Path.read_bytes = scoped_read(Path.read_bytes)
from drug_criteria.search.permit_crosswalk import ProductCrosswalk
'''],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )


def test_build_site_import_does_not_load_other_cli_dependencies():
    subprocess.run(
        [sys.executable, "-c", "import sys; import drug_criteria.site.build; "
         "assert {'drug_criteria.sources.mfds.collector', 'drug_criteria.search.local', "
         "'drug_criteria.parsing.documents', 'pypdf', 'sqlite3', 'webbrowser'}.isdisjoint(sys.modules), "
         "sys.modules.keys(); "
         "assert all(not name.startswith('drug_criteria.cli.') for name in sys.modules)"],
        cwd=ROOT,
        check=True,
    )


@pytest.mark.parametrize("name", ["build_mfds_db", "build_site", "fetch_law", "fetch_mfds", "hira_drug", "search"])
def test_public_cli_help_uses_public_module_name(name):
    module = f"{PACKAGE}.cli.{name}"
    result = subprocess.run(
        [sys.executable, "-m", module, "--help"], cwd=ROOT, capture_output=True, text=True, check=True,
    )
    assert result.stdout.splitlines()[0].removeprefix("사용법: ").removeprefix("usage: ").startswith(
        f"python -m {module} "
    )


def test_site_build_import_stays_within_publication_layers():
    subprocess.run(
        [sys.executable, "-c", """
import sys
import drug_criteria.site.build

forbidden = (
    "drug_criteria.parsing", "drug_criteria.sources", "drug_criteria.ingest",
    "drug_criteria.l1", "drug_criteria.verify", "drug_criteria.ontology", "drug_criteria.rules",
    "drug_criteria.site.semantic", "drug_criteria.search.semantic", "onnxruntime", "tokenizers", "numpy",
    "rhwp", "pypdf",
)
loaded = sorted(name for name in sys.modules
                if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden))
assert not loaded, loaded
"""],
        cwd=ROOT,
        check=True,
    )


def test_publication_cannot_import_rules_or_semantic_preview(import_graph):
    roots = {f"{PACKAGE}.cli.{name}" for name in (
        "ingest", "verify", "build_site", "build_mfds_db", "outline_export",
    )}
    roots.update(name for name in import_graph if name.startswith(f"{PACKAGE}.site.")
                 and not name.startswith(f"{PACKAGE}.site.semantic."))
    seen = set()
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name not in seen:
            pending.extend(import_graph[name])
            seen.add(name)
    forbidden = ("ontology.", "rules.", "storage.rule_", "site.semantic.build")
    assert not sorted(name for name in seen if implementation_name(name).startswith(forbidden))
