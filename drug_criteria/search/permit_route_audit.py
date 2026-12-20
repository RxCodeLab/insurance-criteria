from collections import Counter, defaultdict

from drug_criteria.search.permit_links import (
    _ambiguous_name_markers, _chart_forms, _form, _label, _qualified_chart, _route_site_conflicts, _text,
    compile_rules, edi_codes,
)
from drug_criteria.search.product_identity_normalize import PRODUCT_FORMS, normalize_product_identity


def _rules(contract):
    return compile_rules(contract, PRODUCT_FORMS["denominator_units"], PRODUCT_FORMS["strength_policy"]["salt_markers"])


def _check_route(marker, rules):
    compatible = rules["route_site_markers"][marker]["compatible_routes"]
    routes = dict.fromkeys(entry["route"] for entry in rules["form_fixes_route"].values())
    return next((route for route in routes if route not in compatible), None)


def _marker_witnesses(permits, reference_pairs, rules):
    witnesses = {marker: {} for marker in rules["route_site_markers"]}
    ambiguous = {marker: {} for marker in rules["ambiguous_route_site_names"]}
    routes = {marker: _check_route(marker, rules) for marker in witnesses}
    for seq in sorted(permits):
        permit = permits[seq]
        fields = {"name": _text(_label(permit["item_name"])), "chart": _text(permit.get("chart"))}
        for marker, found in witnesses.items():
            for field, text in fields.items():
                if field not in found and text and routes[marker] and (match := rules["route_site_patterns"][marker].search(text)):
                    window = text[max(0, match.start() - 20):match.end() + 20]
                    found[field] = {"item_seq": seq, "field": field, "text": window, "route": routes[marker]}
        references = reference_pairs.get(seq, ())
        for marker, found in ambiguous.items():
            if "name" not in found and references and marker in _ambiguous_name_markers(
                    permit["item_name"], "oral", references, rules):
                found["name"] = {"item_seq": seq, "field": "name", "text": fields["name"], "route": "oral",
                                 "references": [list(pair) for pair in references]}
    return ({marker: list(found.values()) for marker, found in witnesses.items()},
            {marker: list(found.values()) for marker, found in ambiguous.items()})


def route_evidence(products, permits, contract):
    rules = _rules(contract)
    scope = rules["finished_form_chart_requirements"]
    identities = {}
    by_form = defaultdict(list)
    reference_counts = defaultdict(Counter)
    reference_pairs = {}
    for permit in permits.values():
        referenced = set(edi_codes(permit["edi_code"])) & products.keys()
        for code in referenced - identities.keys():
            identities[code] = normalize_product_identity(products[code]["source_fields"], catalogue_codes=products.keys())
        if referenced:
            reference_pairs[permit["item_seq"]] = tuple(sorted(
                {(identities[code]["clinical_route"], identities[code]["form"]) for code in referenced}))
        chart = permit.get("chart")
        forms = _chart_forms(chart, rules)
        supported = set(forms) & scope.keys()
        if not supported:
            continue
        references = {identities[code]["clinical_route"] for code in referenced}
        for form in supported:
            by_form[form].append((permit, references, len(forms) == 1))
            witnesses = {identities[code]["clinical_route"] for code in referenced if identities[code]["form"] == form}
            if len(forms) == 1 and _qualified_chart(form, chart, rules) and len(witnesses) == 1:
                reference_counts[form].update(witnesses - {"unknown"})

    marker_counts = {marker: {"chart": 0, "name": 0} for marker in rules["route_site_markers"]}
    marker_permits = {field: defaultdict(set) for field in ("chart", "name")}
    profiles, residual = {}, []
    for form in scope:
        modes = reference_counts[form].most_common(2)
        if not modes or (len(modes) == 2 and modes[0][1] == modes[1][1]):
            continue
        route = modes[0][0]
        admitted = Counter()
        for permit, references, single_form in by_form[form]:
            chart, name = permit.get("chart"), permit["item_name"]
            pairs = reference_pairs.get(permit["item_seq"], ())
            chart_markers = _route_site_conflicts(chart, route, rules)
            name_markers = (_route_site_conflicts(_label(name), route, rules)
                            | _ambiguous_name_markers(name, route, pairs, rules))
            if references - {route, "unknown"}:
                for field, markers in (("chart", chart_markers), ("name", name_markers)):
                    for marker in markers:
                        marker_permits[field][marker].add(permit["item_seq"])
            if not single_form or not _qualified_chart(form, chart, rules):
                continue
            if chart_markers or name_markers or _form(name, chart, rules)[1]:
                continue
            admitted[",".join(sorted(references)) or "no_reference"] += 1
            if references - {route}:
                residual.append([form, permit["item_seq"], sorted(references)])
        profiles[form] = {"route": route, "backfill_permits": dict(sorted(admitted.items()))}
    for field, by_marker in marker_permits.items():
        for marker, sequences in by_marker.items():
            marker_counts[marker][field] = len(sequences)
    witnesses, ambiguous = _marker_witnesses(permits, reference_pairs, rules)
    return {"form_fixes_route": profiles, "route_site_marker_counts": marker_counts,
            "incompatible_admitted_references": sorted(residual),
            "form_witnesses": {form: dict(sorted(counts.items())) for form, counts in sorted(reference_counts.items())},
            "route_site_marker_witnesses": witnesses, "ambiguous_route_site_name_witnesses": ambiguous}


def marker_failures(contract):
    rules = _rules(contract)
    failures = []
    for key, markers in (("route_site_marker_witnesses", rules["route_site_markers"]),
                         ("ambiguous_route_site_name_witnesses", rules["ambiguous_route_site_names"])):
        pinned = contract[key]
        failures.extend(["marker_witness_unknown", marker] for marker in sorted(pinned.keys() - markers.keys()))
        for marker in markers:
            if not pinned.get(marker):
                failures.append(["marker_without_witness", marker])
            for witness in pinned.get(marker, ()):
                if key == "route_site_marker_witnesses":
                    flagged = _route_site_conflicts(witness["text"], witness["route"], rules)
                else:
                    references = [tuple(pair) for pair in witness["references"]]
                    flagged = _ambiguous_name_markers(witness["text"], witness["route"], references, rules)
                if marker not in flagged:
                    failures.append(["marker_stopped_withholding", marker, witness["item_seq"], witness["field"]])
    return failures


def route_evidence_review(products, permits, contract):
    evidence = route_evidence(products, permits, contract)
    failures = marker_failures(contract)
    drift = []
    failures.extend(["incompatible_admitted_reference", *entry] for entry in evidence["incompatible_admitted_references"])
    for form, entry in contract["form_fixes_route"].items():
        derived = evidence["form_fixes_route"].get(form)
        if derived is None:
            if evidence["form_witnesses"].get(form):
                failures.append(["form_route_unsupported", form, entry["route"], evidence["form_witnesses"][form]])
            else:
                drift.append(["form_without_evidence", form, entry["route"]])
        elif derived["route"] != entry["route"]:
            failures.append(["form_route_changed", form, entry["route"], derived["route"]])
        elif derived["backfill_permits"] != entry["backfill_permits"]:
            drift.append(["backfill_permits", form, entry["backfill_permits"], derived["backfill_permits"]])
    for marker, counts in evidence["route_site_marker_counts"].items():
        pinned = contract["route_site_marker_counts"].get(marker)
        if counts != pinned:
            drift.append(["marker_count", marker, pinned, counts])
    for key in ("route_site_marker_witnesses", "ambiguous_route_site_name_witnesses"):
        for marker, witnesses in contract[key].items():
            for witness in witnesses:
                permit = permits.get(witness["item_seq"])
                if permit is None:
                    continue
                text = _text(_label(permit["item_name"]) if witness["field"] == "name" else permit.get("chart"))
                if text and witness["text"] not in text:
                    drift.append(["marker_witness_changed", marker, witness["item_seq"], witness["field"]])
    return {"failures": failures, "drift": drift, "evidence": evidence}
