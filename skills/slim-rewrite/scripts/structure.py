"""What the survey says about structure: the longest function of a file, and which parts of a repository import each other in a circle.

Both are read from the text, without a compiler: they say where to look and prove nothing. A rewrite by this skill changes neither.
"""
import ast
from collections import defaultdict
import posixpath
import re
import warnings

import worth

OPENING = {")": "(", "]": "[", "}": "{"}
SCRIPT = re.compile(r"\.([cm]?[jt]s|[jt]sx)$", re.I)
C_FAMILY = {"c", "cc", "cpp", "cxx", "h", "hh", "hpp"}
RAW = r'(?P<quotes>"{3,}).*?(?:(?P=quotes)|\Z)|(?:@\$?|\$@)"(?:""|[^"])*(?:"|\Z)'  # C#
C_RAW = r'\b(?:u8|[uUL])?R"(?P<mark>[^()\\\s]*)\(.*?(?:\)(?P=mark)"|\Z)'
# a slash starts a regular expression, not a division, where a value has to follow
PATTERN = (r"(?:(?<=[(,=:\[!&|?;{])|(?<=[(,=:\[!&|?;{\n]\s)|(?<=\s\s)|(?<==>\s)|(?<=\breturn\s))/(?![/*])"
           r"(?:\\.|\[(?:\\.|[^\]\\\n]){0,300}\]|[^/\\\[\n]){1,1000}/\w*")
# finer than in worth.py, whose measure of repeated code must not change with it
WORDS = {"rs": worth.WORDS["rs"], "cs": worth.words(f"{RAW}|{worth.DOUBLE}|{worth.CHARACTER}", worth.SLASHES),
         "script": worth.words(f"{worth.DOUBLE}|{worth.SINGLE}|{worth.BACKTICK}|{PATTERN}", worth.SLASHES)} | dict.fromkeys(
    C_FAMILY, worth.words(f"{C_RAW}|{worth.DOUBLE}|{worth.CHARACTER}", worth.SLASHES))
HOLDER = {"class", "interface", "record", "struct", "enum", "union"}
CONTROL = set("if for foreach while switch catch new await requires __except".split())
CONTROL_OF = {"cs": {"using", "lock", "fixed", "extension"}}
AFTER = {"const", "noexcept", "override", "final", "volatile", "throw", "try", "__attribute__"}  # may follow the parameters
NO_NAME = set("pub public private protected internal static readonly const let var async export default override return in fn function delegate".split())
ACCESSOR = {"get", "set", "init", "add", "remove"}
# a word at the start of a line goes on with the statement when it is one of these, or follows one of these
GOES_ON = {"in", "of", "as", "is", "instanceof", "extends", "implements", "satisfies", "typeof", "keyof", "new", "await"} | NO_NAME


def language_of(path):
    ending = path.rpartition(".")[2].lower()
    return "script" if SCRIPT.search(path) else ending


def partners(code):
    """The place of the other bracket for each bracket that has one."""
    partner, opened = {}, []
    for at, word in enumerate(code):
        if word in OPENING.values():
            opened.append(at)
        elif word in OPENING:
            while opened and code[opened[-1]] != OPENING[word] and (word == "}" or code[opened[-1]] != "{"):
                opened.pop()
            if opened and code[opened[-1]] == OPENING[word]:
                partner[at] = opened.pop()
                partner[partner[at]] = at
    return partner


def new_statement(code, place):
    """Whether a script without semicolons starts a statement with the word at `place`, the first one of its line."""
    last = code[place - 1]
    return (re.match(r"[\w\"'`@#\[]", code[place]) and (len(last) > 1 or re.match(r"[\w)\]}>]", last)) and code[place - 2] + last != "=>"
            and code[place] not in GOES_ON - NO_NAME and (last not in GOES_ON or code[place - 2:place] == ["as", "const"]))


def before(code, partner, at, language, fresh):
    """The statement that ends with the brace at `at`: its words, brackets as one word and type arguments left out, where it starts, and
    the name of the call it is an argument of. `fresh`: the places of the words that start a line."""
    words, place, goes_on = [], at - 1, ">[|&{=," if language == "script" else "{=,"  # after } of a type or a value, not of a block
    while place >= 0 and len(words) < 200:
        word, start = code[place], partner.get(place)
        if word in "([{;" or word in OPENING and start is None or word == "}" and code[place + 1] not in goes_on:
            break
        if language == "script" and place + 1 in fresh and (new_statement(code, place + 1) or word + code[place + 1] == "}{"):
            break
        words.append((code[start] + word, start) if word in OPENING else (word, place))
        place = words[-1][1] - 1
    kept, angles = [], []
    for word, start in reversed(words):
        if word == ">" and kept and kept[-1][0] in "=-":
            kept[-1] = "=>", kept[-1][1]  # also for ->
        elif word == ">" and angles:
            del kept[angles.pop():]
        elif word == "," and not angles and language == "script":
            kept = []
        else:
            if word == "<":
                angles.append(len(kept))
            kept.append((word, start))
    called = code[place - 1] if place > 0 and code[place] == "(" else ""
    return [word for word, _ in kept], kept[0][1] if kept else at, called


def is_name(word):
    return re.fullmatch(r"[^\W\d]\w*", word) is not None and word not in NO_NAME


def function_name(words, called, inside, language):
    """The name of the function whose body follows `words`, or "" when that is no function, or one without any name."""
    while language in C_FAMILY and words[-1:] == ["&"]:  # T &value() & {
        words = words[:-1]
    if words[-1:] and words[-1] in "=,:?&|" and language != "rs":  # a value or a type follows; Rust: where T: Copy, {
        return ""
    if language == "cs" and "where" in words:
        words = words[:words.index("where")]
    calls = [at for at, then in enumerate(words[1:]) if then == "()" and is_name(words[at])]
    starts = {"rs": "fn", "script": "function", "cs": "delegate"}.get(language)
    start = words.index(starts) if starts in words else None
    if start is not None or words[-1:] == ["=>"] and language != "rs":
        named = [words[at] for at, then in enumerate(words[1:]) if then == "()" and start is not None and at > start and re.match(r"[^\W\d]", words[at])]
        left = words[:next((at for at, word in enumerate(words) if word in ("=", ":")), 0)]
        return next(iter(named or filter(is_name, reversed([called if called not in CONTROL - {"catch"} else "", *left]))), "")
    if language == "rs":
        return ""
    if language != "script" and "operator" in words:
        return "operator"
    holder = next((at for at, word in enumerate(words[:-1]) if word in HOLDER and is_name(words[at + 1])), None)
    if holder is not None and not (language in C_FAMILY and calls and calls[0] > holder + 1):  # struct item *find(int key) {
        return ""
    if language == "cs" and ("=>" in words or ACCESSOR & set(inside)):  # int Size => kind switch {   or   int Size { get
        words = words[:words.index("=>")] if "=>" in words else words
        calls = [at for at in calls if at < len(words)]
        if not calls and "=" not in words:
            return next(filter(is_name, reversed(words)), "")
    if language == "script":
        at = calls[-1] if calls else None
    else:  # MACRO(x) int f(int x) const {   but not   A(int x) : b(x) {
        at = next((at for at in calls if at == calls[-1] or not re.match(r"\w", words[at + 2]) or words[at + 2] in AFTER), None)
    if at is None or (CONTROL | CONTROL_OF.get(language, set())) & {words[at], words[at - 1]}:
        return ""
    return words[at]


def longest(path, text):
    """The longest named function of a source file: (its tokens, its name). An estimate: only Python is parsed. Languages that WORDS does
    not have are not read."""
    found, language = [(0, "")], language_of(path)
    if language == "py":
        with warnings.catch_warnings(action="ignore"):
            try:
                nodes = list(ast.walk(ast.parse(text)))
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                nodes = []
        lines = text.split("\n")
        found += [(worth.tokens("\n".join(lines[node.lineno - 1:node.end_lineno])), node.name)
                  for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        return max(found, key=lambda item: item[0])
    parts, directive = [], 0
    for piece in WORDS[language].finditer(text) if language in WORDS else ():
        if piece[0] == "#" and language in C_FAMILY | {"cs"} and piece.start() >= directive:
            directive = re.compile(r"(?:[^\\\n]|\\[\s\S])*").match(text, piece.start()).end()
        if piece.lastgroup != "comment" and piece.start() >= directive:
            parts.append(piece)
    code = [piece[0] for piece in parts]
    fresh = {at for at in range(1, len(parts)) if "\n" in text[parts[at - 1].end():parts[at].start()]}
    partner, at = partners(code), 1
    while at < len(code):
        if code[at] == "{" and at in partner:
            words, start, called = before(code, partner, at, language, fresh)
            if name := function_name(words, called, code[at + 1:at + 3], language):
                found.append((worth.tokens(text[parts[start].start():parts[partner[at]].end()]), name))
                at = partner[at]  # what it holds is shorter
        at += 1
    return max(found, key=lambda item: item[0])


def used_modules(code):
    """The names after `crate::` in Rust code, also from a list in braces."""
    names = re.findall(r"\bcrate\s*::\s*(\w+)", code)
    for group in re.finditer(r"\bcrate\s*::\s*\{", code):
        depth, item = 1, ""
        for letter in code[group.end():]:
            depth += (letter == "{") - (letter == "}")
            if not depth or depth == 1 and letter == ",":
                names += re.findall(r"^\s*(\w+)", item)
                item = ""
            else:
                item += letter
            if not depth:
                break
    return names


def links(files):
    """Which part of the repository needs which: {part: {part it imports: a file that does so}}. A part is a namespace in C#, a module
    directly below the crate in Rust, and a folder in JavaScript and TypeScript. Other languages are not read."""
    code, paths = {}, defaultdict(list)  # the source without comments and strings; what a script imports
    for path, text in files.items():
        if path.endswith((".cs", ".rs")) or SCRIPT.search(path):
            kept, done, last = [], 0, ["", ""]
            text = worth.without_tests(text, True) if path.endswith(".rs") else text
            for piece in WORDS[language_of(path)].finditer(text):
                if piece.lastgroup in ("comment", "string"):
                    kept += [text[done:piece.start()], " "]
                    done = piece.end()
                if piece.lastgroup == "string" and (last[1] in ("from", "import") or last[1] == "(" and last[0] in ("import", "require")):
                    paths[path].append(piece[0][1:-1])
                if piece.lastgroup != "comment":
                    last = [last[1], piece[0]]
            code[path] = "".join(kept) + text[done:]
    spaces = {path: found[1] for path, text in code.items() if path.endswith(".cs") and (found := re.search(r"(?m)^\s*namespace\s+([\w.]+)", text))}
    modules = {}  # the file of a crate -> (crate, module)
    for path in code:
        if path.endswith(".rs") and (found := re.fullmatch(r"((?:.*/)?src)/([^/]+?)(?:\.rs|/.*)", path)) and found[2] not in ("lib", "main"):
            modules[path] = found[1], found[2]
    scripts = {SCRIPT.sub("", path): posixpath.dirname(path) or "." for path in code if SCRIPT.search(path)}
    known, needs = set(spaces.values()) | set(modules.values()), defaultdict(dict)
    for path, text in sorted(code.items()):
        if path in spaces:
            here, there = spaces[path], []
            for kind, name in re.findall(r"(?m)^\s*using\s+(static\s+|\w+\s*=\s*)?(?:global::)?([\w.]+)", text):
                while kind and name not in known and "." in name:  # the name of a type
                    name = name.rpartition(".")[0]
                there += [name] if name in known else []
        elif path in modules:
            crate, name = modules[path]
            here, there = f"{crate}/{name}", [f"{crate}/{used}" for used in used_modules(text) if (crate, used) in known]
        elif SCRIPT.search(path):
            here = posixpath.dirname(path) or "."
            wanted = [SCRIPT.sub("", posixpath.normpath(posixpath.join(here, name))) for name in paths[path] if name.startswith(".")]
            there = [scripts[name] for want in wanted for name in (want, posixpath.normpath(posixpath.join(want, "index"))) if name in scripts]
        else:
            continue
        for part in there:
            if part != here:
                needs[here].setdefault(part, path)
    return needs


def reached(needs, start):
    """Every part that `start` needs, directly or not, with the part before it on a shortest way."""
    before, queue = {}, [start]
    for part in queue:
        for other in needs.get(part, ()):
            if other not in before:
                before[other] = part
                queue.append(other)
    return before


def circles(needs):
    """The groups of parts that all need each other, largest first, each as (how many, a shortest circle in it as (part, file that needs
    the next part))."""
    back = defaultdict(dict)
    for part, others in needs.items():
        for other in others:
            back[other][part] = None
    done, found = set(), []
    for part in sorted(needs):
        if part not in done:
            group = reached(needs, part).keys() & reached(back, part).keys()
            done |= group
            ways = []
            for start in sorted(group):
                before, way = reached(needs, start), [start]
                while before[way[-1]] != start:
                    way.append(before[way[-1]])
                ways.append([start, *reversed(way[1:])])
            if group:
                way = min(ways, key=len)
                found.append((len(group), [(here, needs[here][there]) for here, there in zip(way, way[1:] + way[:1])]))
    return sorted(found, key=lambda item: -item[0])
