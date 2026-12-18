import re


def expand(template, **parts):
    for name, part in parts.items():
        template = template.replace("{" + name + "}", part)
    return template


def python_pattern(pattern):
    pattern = pattern.replace("(?<", "(?P<").replace("(?P<=", "(?<=").replace("(?P<!", "(?<!")
    return re.sub(r"\\k<([A-Za-z_]\w*)>", r"(?P=\1)", pattern)


def compile_pattern(pattern, flags=0):
    return re.compile(python_pattern(pattern), flags)


def alternatives(patterns):
    return "|".join(patterns)


def literal_alternatives(terms, *, case_variants=None):
    def part(char):
        if case_variants is not None:
            if char in case_variants:
                return "[" + case_variants[char] + "]"
            if char.isascii() and char.isalpha():
                return "[" + char.lower() + char.upper() + "]"
        return "\\" + char if char in "\\^$.*+?()[]{}|" else char

    escaped = ("".join(part(char) for char in term) for term in sorted(terms, key=lambda term: (-len(term), term)))
    return alternatives(escaped)
