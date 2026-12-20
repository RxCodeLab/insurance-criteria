const responseExpand = (template, parts) => Object.entries(parts).reduce(
    (result, [name, value]) => result.replaceAll('{' + name + '}', () => value), template);
const responseAlternatives = (terms, caseVariants = null) => [...terms].sort((a, b) => b.length - a.length || (a < b ? -1 : a > b ? 1 : 0))
    .map(term => Array.from(term, char => {
        if (caseVariants && caseVariants[char]) return '[' + caseVariants[char] + ']';
        if (caseVariants && /^[a-z]$/i.test(char)) return '[' + char.toLowerCase() + char.toUpperCase() + ']';
        return '\\^$.*+?()[]{}|'.includes(char) ? '\\' + char : char;
    }).join('')).join('|');

function responseCasefold(text, normalization) {
    return Array.from(text, char =>
        normalization.casefold_overrides[char] ?? char.toLowerCase()).join('');
}

function responseCodeInterpreter({normalization, checker_tables: tables}) {
    const expandClasses = (template, parts = {}) => responseExpand(template, {...normalization.regex_classes, ...parts});
    const p = normalization.code_patterns;
    const prefix = responseExpand(p.prefix, {prefixes: normalization.code_procedure_prefixes});
    const letter = responseExpand(p.letter, {letters: normalization.code_procedure_letters});
    const particles = responseAlternatives(normalization.code_particles);
    const subitem = responseExpand(p.subitem, {letter});
    const range = responseExpand(normalization.code_procedure_range, {prefix});
    const end = expandClasses(normalization.code_token_end, {range});
    const note = responseAlternatives([normalization.code_procedure_note]);
    const hyphen_letter = responseExpand(normalization.code_procedure_hyphen_letter, {letter, subitem, note, particles, end});
    const suffix = responseExpand(p.suffix, {letter, note, subitem, hyphen_letter});
    const product = [...normalization.code_product_query_formats, ...tables.code_formats.map(entry => entry[1])]
        .map(pattern => pattern.toLowerCase()).join('|');
    const leading = expandClasses(p.leading);
    const token = new RegExp(responseExpand(p.token, {leading, prefix, suffix, product, particles, end}), 'gu');
    const compare = new RegExp(responseExpand(normalization.code_procedure_compare_hyphen, {prefix, letter}), 'u');
    const normalize = value => Array.from(responseCasefold(value.normalize('NFKC'), normalization),
        char => normalization.code_hyphens.includes(char) ? '-' : char).join('');
    const canonical = code => code.replace(compare, (...match) =>
        normalization.code_procedure_compare_groups.map(group => match[group]).join(''));
    const parse = value => Array.from(normalize(value).matchAll(token), match => match.groups.code);
    return {parse, normalize, has: (value, assignment) => parse(value).some(code => canonical(code) === canonical(normalize(assignment)))};
}

function responseListSeparator(line) {
    const dense = line.replace(/\s+/gu, '');
    return dense === '-다음-' || dense === '-아래-';
}

function responseListRank(line, markers) {
    if (!line) return null;
    const first = line[0];
    if (markers.special.includes(first) || markers.additional_bullets.includes(first))
        return responseListSeparator(line) ? null : markers.bullet_rank;
    const circled = markers.circled.find(([lower, upper]) => lower <= first && first <= upper);
    if (circled) return circled[2];
    const opening = markers.open.includes(first);
    const token = opening ? line.slice(1) : line;
    const korean = Boolean(token && markers.korean.includes(token[0]));
    const length = korean ? 1 : token.match(/^[0-9]+/u)?.[0].length;
    if (!length) return null;
    const punctuation = token[length];
    if (punctuation && markers.close.includes(punctuation))
        return (opening ? markers.open_rank : markers.close_rank) + Number(korean);
    const following = token[length + 1];
    if (punctuation && markers.dot.includes(punctuation) && !opening &&
        (korean || !following || !/^[0-9\p{Nd}]$/u.test(following.normalize('NFKC'))))
        return markers.dot_rank + Number(korean);
    return null;
}

function responseQuantityInterpreter({normalization, checker_tables: tables}, terms) {
    const patterns = terms.patterns;
    const classes = {...normalization.regex_classes, space: normalization.regex_classes.horizontal};
    const expandClasses = (template, parts = {}) => responseExpand(template, {...classes, ...parts});
    const leading = expandClasses(patterns.leading);
    const word_end = expandClasses(patterns.word_end);
    const decimal = terms.number_pattern;
    const number = responseExpand(patterns.number, {decimal});
    const range = expandClasses(patterns.range, {number});
    const number_start = terms.number_start;
    const exclusions = responseAlternatives(terms.comparison_exclusions);
    const markerNames = new Set([...terms.comparison_markers, ...Object.keys(terms.comparators), ...Object.keys(terms.comparator_prefixes), ...terms.unclassified_comparators]);
    const scopedForms = terms.unit_scoped_comparator_forms.map(entry => ({...entry, pattern: expandClasses(entry.pattern)}));
    const scopeOnly = expandClasses(patterns.scope_only, {scope_markers: responseAlternatives(terms.scope_only_markers)});
    const forms = [...Object.values(terms.comparator_forms).map(pattern => expandClasses(pattern)),
        ...scopedForms.map(entry => entry.pattern), scopeOnly];
    const markers = [...forms, responseAlternatives(markerNames, {})].join('|');
    const known = [...forms, responseAlternatives([...Object.keys(terms.comparators), ...terms.unclassified_comparators])].join('|');
    const comparison_prefix = responseAlternatives(Object.keys(terms.comparator_prefixes), {});
    const bracket_prefix = responseAlternatives(new Set([...Object.keys(terms.comparators), ...Object.keys(terms.comparator_prefixes)]));
    const prefix_comparator = expandClasses(patterns.prefix_comparator, {comparison_prefix, bracket_prefix});
    const comparisonPattern = group => expandClasses(
        patterns.comparator.replace('group_name', group).replace('open_name', group + '_open').replace('close_name', group + '_close'),
        {objects: responseAlternatives(terms.comparator_object_particles), known, exclusions, comparator_suffix: terms.comparator_suffix});
    const comparator = comparisonPattern('comparator');
    const comparator_after = comparisonPattern('comparator_after');
    const particle = responseExpand(patterns.particle, {particles: responseAlternatives(tables.unit_particles.filter(term => !markerNames.has(term)))});
    const units = responseAlternatives([...terms.quantity_units, terms.calendar_unit], terms.unit_case_variants);
    const per = responseAlternatives(terms.denominators, terms.unit_case_variants);
    const periodMarkers = (table, prefix) => Object.entries(table).map(([name, options]) =>
        responseExpand(patterns.period_marker, {group: prefix + '_' + name, alternatives: options.join('|')})).join('|');
    const prefix_period = periodMarkers(terms.periods, 'before');
    const periods = expandClasses(patterns.bare_period, {periods: prefix_period + '|' + expandClasses(patterns.interval, {interval_units: responseAlternatives(terms.interval_units)}), bare: periodMarkers(terms.bare_count_periods, 'bare')});
    const denominator = expandClasses(patterns.denominator, {per});
    const prefix = expandClasses(patterns.prefix, {leading, denominator, periods, modifier: responseAlternatives(terms.modifiers), prefix_comparator});
    const suffix = expandClasses(patterns.suffix, {suffix_periods: periodMarkers(terms.suffix_periods, 'after'), per, word_end});
    const quantity_end = responseExpand(patterns.quantity_end, {word_end, markers});
    const phrase = new RegExp(expandClasses(patterns.phrase, {prefix, number_start, range, number, units, comparator, particle,
        quantity_end, suffix, comparator_after}), 'dgu');
    const symbol = new RegExp(patterns.symbol_prefix, 'u');
    const symbol_prefix = responseAlternatives(Object.keys(terms.comparator_prefixes).filter(marker => symbol.test(marker)));
    const unitless = new RegExp(expandClasses(patterns.unitless, {symbol_prefix, number_start, range, number, units, word_end}), 'dgu');
    const standalone = new RegExp(expandClasses(patterns.standalone_period, {leading, prefix_period, word_end}), 'gu');
    const boundaries = new RegExp(patterns.clause_boundary, 'gu');
    const tail = new RegExp(expandClasses(patterns.comparison_tail, {markers, exclusions}), 'u');
    const intervening = expandClasses(patterns.intervening_comparator, {markers, exclusions});
    const interveningComparator = new RegExp(responseExpand(patterns.at_start, {pattern: intervening}), 'u');
    const parentheticals = new RegExp(intervening, 'gu');
    const hardBreak = new RegExp(patterns.hard_break, 'u');
    const markup = new RegExp(expandClasses(patterns.markup), 'gu');
    const calendarDate = new RegExp(expandClasses(patterns.calendar_date), 'gu');
    const calendarYear = new RegExp(patterns.calendar_year, 'u');
    const abbreviatedYear = new RegExp(patterns.abbreviated_year, 'u');
    const sentenceEnd = new RegExp(expandClasses(patterns.sentence_end), 'gu');
    const sentenceNegation = new RegExp(expandClasses(patterns.sentence_negation,
        {negation_markers: terms.negation_markers.map(marker => expandClasses(marker)).join('|')}), 'u');
    const exemptions = Object.values(terms.negation_exemptions || {});
    const negationExemption = exemptions.length
        ? new RegExp(exemptions.map(pattern => expandClasses(pattern,
            {layout: expandClasses(patterns.negation_exemption_gap)})).join('|'), 'gu') : null;
    const lineBreak = new RegExp(patterns.line_break, 'gu');
    const listLead = new RegExp(expandClasses(patterns.list_lead), 'u');
    const identifier = new RegExp(expandClasses(patterns.identifier_token), 'gu');
    const procedureIdentifier = new RegExp(expandClasses(patterns.procedure_identifier,
        {prefixes: normalization.code_procedure_prefixes}), 'gu');
    const averagePeriod = new RegExp(expandClasses(patterns.average_period), 'u');
    const leadingWhitespace = new RegExp('^(?:' + normalization.regex_classes.space + ')*', 'u');
    const continuedComparison = new RegExp(expandClasses(patterns.continued_comparison, {markers, exclusions}), 'u');
    const unitlessContinuation = new RegExp(expandClasses(patterns.unitless_continuation), 'u');
    const rangeOnly = new RegExp('^(?:' + expandClasses(patterns.range,
        {number: responseExpand(patterns.range_bound, {number})}) + ')$', 'u');
    const ordinalPrefix = new RegExp(expandClasses(patterns.ordinal_prefix), 'u');
    const sourceReference = new RegExp(patterns.source_reference, 'u');
    const numberOnly = new RegExp('^(?:' + decimal + ')$', 'u');
    const formPatterns = Object.entries(terms.comparator_forms).map(([value, pattern]) =>
        [value, new RegExp('^(?:' + expandClasses(pattern) + ')$', 'u')]);
    const scopedPatterns = scopedForms.map(entry => ({...entry, pattern: new RegExp('^(?:' + entry.pattern + ')$', 'u')}));
    const period = (groups, position) => Object.keys(terms.periods).find(name => groups[position + '_' + name]) || null;
    const denom = value => terms.denominator_aliases[value] || value || null;
    return text => {
        const withUnits = Array.from(text.matchAll(phrase));
        const positions = new Set(withUnits.map(m => m.indices.groups.count[0]));
        const matches = [...withUnits, ...Array.from(text.matchAll(unitless)).filter(m => !positions.has(m.indices.groups.count[0]))]
            .sort((a,b) => a.index - b.index);
        const excluded = [...text.matchAll(calendarDate), ...text.matchAll(parentheticals),
            ...text.matchAll(identifier), ...text.matchAll(procedureIdentifier)].map(match =>
            [match.index, match.index + match[0].length]);
        const scoped = negationExemption
            ? text.replace(negationExemption, found => found.replace(/[^\r\n\u2028\u2029]/g, ' ')) : text;
        let sentenceStart = 0;
        for (const end of [...Array.from(text.matchAll(sentenceEnd), match => match.index + match[0].length), text.length]) {
            if (sentenceNegation.test(scoped.slice(sentenceStart, end))) excluded.push([sentenceStart, end]);
            sentenceStart = end;
        }
        const stack = [];
        let lineStart = 0, pending = false, blank = false, headers = [];
        for (const separator of [...text.matchAll(lineBreak), null]) {
            const end = separator?.index ?? text.length;
            const line = text.slice(lineStart, end);
            const indent = line.match(leadingWhitespace)[0].length;
            const stripped = line.slice(indent);
            if (responseListSeparator(stripped)) {
                lineStart = separator ? end + separator[0].length : end;
                continue;
            }
            const rank = responseListRank(stripped, normalization.list_markers);
            const marked = sentenceNegation.test(scoped.slice(lineStart + indent, end)), lead = listLead.test(stripped);
            if (rank !== null) {
                while (stack.length && indent <= stack.at(-1).indent && rank <= stack.at(-1).rank) stack.pop();
                const note = terms.list_note_bullets.includes(stripped[0]);
                headers = headers.filter(header => !(indent <= header.indent && rank < header.rank));
                if (pending && !note) headers.push({indent, rank});
                const inherited = Boolean(headers.length || stack.at(-1)?.marked || pending);
                if (inherited || marked && lead) excluded.push([lineStart, end]);
                stack.push({indent, rank, marked: inherited || marked});
                pending = pending && note || marked && lead;
                blank = false;
            } else if (stripped) {
                if (blank && (!stack.length || indent <= stack.at(-1).indent)) {
                    headers = [];
                    stack.length = 0;
                    pending = false;
                }
                if (headers.length || stack.at(-1)?.marked || pending || marked && lead) excluded.push([lineStart, end]);
                pending = marked || pending;
                blank = false;
            } else blank = true;
            lineStart = separator ? end + separator[0].length : end;
        }
        const tags = Array.from(text.matchAll(markup), match => [match.index, match.index + match[0].length]);
        let used = 0;
        const results = [];
        function addPeriods(end) {
            for (const found of text.matchAll(standalone)) {
                if (found.index >= used && found.index + found[0].length <= end)
                    results.push([found[0], {count: null, unit: null, per: null, period: period(found.groups, 'before')}]);
            }
        }
        for (const [index, m] of matches.entries()) {
            addPeriods(m.index);
            used = m.index + m[0].length;
            const group = m.groups;
            const before = group.interval_unit ? group.interval_count + group.interval_unit
                : period(group, 'before') || period(group, 'bare');
            const after = period(group, 'after');
            const perBefore = denom(group.per);
            const perAfter = denom(group.per_after);
            const candidates = ['comparator_prefix', 'comparator_prefix_bracket', 'comparator', 'comparator_after'].filter(key => group[key]);
            const qualifiers = candidates.map(name => {
                const marker = group[name], opener = group[name + '_open'];
                if (opener && terms.comparator_brackets[opener] !== group[name + '_close']) return null;
                if (name === 'comparator_prefix') return terms.comparator_prefixes[marker.toLowerCase()];
                if (name === 'comparator_prefix_bracket') return terms.comparator_prefixes[marker] || terms.comparators[marker];
                if (symbol.test(marker)) return null;
                return formPatterns.find(([,pattern]) => pattern.test(marker))?.[0] || terms.comparators[marker]
                    || scopedPatterns.find(entry => entry.units.includes(group.unit) && entry.pattern.test(marker))?.comparator;
            });
            const names = candidates.map(name => group[name].toLowerCase());
            const redundant = terms.redundant_comparator_pairs.some(pair =>
                names.length === pair.length && pair.every((marker, index) => names[index] === marker));
            const remainder = text.slice(used, matches[index + 1]?.index ?? text.length);
            const boundary = remainder.search(boundaries);
            const governed = boundary < 0 ? remainder : remainder.slice(0, boundary);
            const countStart = m.indices.groups.count[0];
            const left = text.slice(Math.max(0, countStart - 24), countStart);
            const rest = text.slice(used);
            const classified = qualifiers.every(Boolean) && (qualifiers.length <= 1 || redundant)
                && (group.unit || !qualifiers.some(value => terms.unitless_disallowed_comparators.includes(value)))
                && !excluded.some(([start, end]) => start <= countStart && countStart < end)
                && !tags.some(([start, end]) => start <= m.index && m.index < end)
                && !hardBreak.test(m[0])
                && (group.unit !== terms.calendar_year_unit || !calendarYear.test(group.count) && !abbreviatedYear.test(left))
                && !ordinalPrefix.test(left) && !averagePeriod.test(left) && !sourceReference.test(m[0])
                && !interveningComparator.test(rest) && !continuedComparison.test(rest)
                && (group.unit || !unitlessContinuation.test(rest))
                && !tail.test(governed);
            const rangeBounds = !group.unit && rangeOnly.exec(group.count);
            let parts = null;
            if (classified && group.unit !== terms.calendar_unit && (rangeBounds || numberOnly.test(group.count))
                && (!group.interval_unit || terms.interval_count_units.includes(group.unit))
                && !(before && after && before !== after) && !(perBefore && perAfter && perBefore !== perAfter)) {
                parts = {count: group.count.replaceAll(',', ''), unit: responseCasefold(group.unit, normalization),
                    per: perBefore || perAfter, period: before || after};
                if (rangeBounds) {
                    parts.count = null;
                    parts.range = rangeBounds.slice(1).map(bound => bound.replaceAll(',', ''));
                }
                if (qualifiers.length) parts.comparator = qualifiers[0];
            }
            results.push([m[0].trim(), parts]);
        }
        addPeriods(text.length);
        return results;
    };
}
