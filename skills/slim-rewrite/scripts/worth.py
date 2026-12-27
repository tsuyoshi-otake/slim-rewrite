"""Whether a rewrite is worth having: which files cost the most reading, and which of two versions is easier to change.

The measure is the Issue Reading Volume (IRV): the code that somebody must read to understand one change, make it and
check it. Fewer tokens are not the goal. Measured on two real files: a rewrite that saved 8 % of the tokens raised the
IRV by 10 %, because it hid direct checks behind general helpers; one that saved 42 % lowered it by 47 %, because it stated
a rule once that had been written seven times. Repetition told the two apart before any model was used (14 % and 44 %).
What readers prefer is not enough: three of four preferred the first rewrite although they listed more to read for it.
"""
from collections import Counter
import json
import os
import re
import subprocess

SOURCE = re.compile(r"\.(rs|cs|c|cc|cpp|cxx|h|hh|hpp|js|jsx|mjs|cjs|ts|tsx|mts|cts|py|go|java|kt|swift)$", re.I)
RUN = 30  # tokens; shorter runs repeat in all ordinary code
LITTLE = 0.25  # less repeated code than this is not worth a rewrite; between the two measured files
ENOUGH, FEWER = 0.1, 0.25  # shares of the IRV, or of the places to edit, that make a gain more than small
SMALL = 600  # tokens; the survey leaves smaller files out
LARGE = 2_000_000  # characters; the survey leaves larger files out as generated; a file of 800,000 was written by hand, and read most
TOP = 15  # files that the survey shows
CHANGES = 3  # how many likely changes a reader works through
SLASHES = r"/\*.*?(?:\*/|\Z)|//[^\n]*"
# a string without its closing quote ends with the line: looking for the quote from every new start would take quadratic time
DOUBLE, SINGLE, BACKTICK = r'"(?:\\.|[^"\\\n])*"?', r"'(?:\\.|[^'\\\n])*'?", r"`(?:\\.|[^`\\])*(?:`|\Z)"
MANY_LINES = r'"(?:\\.|[^"\\])*(?:"|\Z)|\b[bc]?r(?P<hashes>\#*)".*?(?:"(?P=hashes)|\Z)'
CHARACTER = r"'(?:\\.[^'\n]{0,8}|[^'\\\n])'"  # may be a quote, '"', which starts no string
PYTHON = r'''"{3}.*?(?:"{3}|\Z)|'{3}.*?(?:'{3}|\Z)'''


def words(strings, comments):
    # strings before comments: "https://x" holds no comment
    return re.compile(rf"(?P<string>{strings})|(?P<comment>{comments})|(?P<number>\d\w*)|\w+|[^\w\s]", re.S)


# a single quote starts a string in these only; elsewhere it is around a character, or starts a Rust lifetime
WORDS = {"py": words(f"{PYTHON}|{DOUBLE}|{SINGLE}", r"\#[^\n]*")} | dict.fromkeys(
    ("js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts"), words(f"{DOUBLE}|{SINGLE}|{BACKTICK}", SLASHES)) | {
    "rs": words(f"{MANY_LINES}|{CHARACTER}", SLASHES)}
ITEM = {"async", "const", "enum", "extern", "fn", "impl", "mod", "static", "struct", "trait", "type", "union", "unsafe", "use"}  # Rust
OTHER_WORDS = words(f"{DOUBLE}|{CHARACTER}", SLASHES)
READER = """The folders A and B hold the same source files, written in two ways. Tests have shown the same behavior for both.
Measure the Issue Reading Volume (IRV) of each: the code that somebody who does not know these files must read to understand one
change, make it, and check it. Then decide which version is better to own. Files that are not shown are the same for both.

1. Read both versions completely.
2. Choose exactly three changes that are likely to come next, each a different kind. {history}
3. For each change, list for A and for B
   - `read`: the line ranges that must be read. Include every definition that the reader has to look up on the way: a helper whose
     name and signature do not tell enough, a base function that another one is built from, a table or flag that decides a branch.
     Leave out what the reader can trust by its name. Use the same strictness for A and B.
   - `edit`: every place that must be edited, or after which lines must be added, each as a line range of its own.
   Take only changes that are made in these files: no list may be empty.
4. List comments that only A or only B has, though the code they are about is in both, and that state a design idea, a purpose, a
   reason, a unit or a safety condition. Quote their words exactly, without path or line number. Do not list comments that only repeat what the code says.
5. Compare. A lower IRV counts only when the change is not easier to get wrong: a mistake that nobody notices weighs more than some
   lines of reading. Fewer lines in total are no advantage in themselves, and neither is a familiar style. Repeating one rule in
   several places is a cost, and so is an abstraction that joins things which change for different reasons.

Do not change any file, and look at nothing outside this folder. You are not told which version is older; do not guess, it does not matter.
This task is complete in itself: skip any general process rules you were given, such as issues, memory files or commits.
End with one line of JSON and nothing after it, with paths inside the folder and line numbers as they are in the files:
{{"changes": [{{"change": "...", "A": {{"read": ["src/x.ts:10-42"], "edit": ["src/x.ts:12-14"]}}, "B": {{"read": ["src/x.ts:8-30"], "edit": ["src/x.ts:9"]}}}}],
"comments_only_in": {{"A": ["words of a comment"], "B": []}}, "better": "A" or "B" or "same", "why": "at most two sentences, naming the code that decides it"}}"""


def tokens(text):
    """An approximate size that formatting does not change: words, numbers and single symbols, comments included."""
    return len(re.findall(r"\w+|[^\w\s]", text))


def pieces(path, text):
    """The words, symbols, numbers, strings and comments of a source file, as matches with that kind in `lastgroup`."""
    return WORDS.get(path.rpartition(".")[2].lower(), OTHER_WORDS).finditer(text)


def without_tests(text, everything=False):
    """Rust source without its test modules. Other items under a test attribute stay, unless `everything` for tests has to go: most are a
    `use` or a `mod x;` near the top."""
    parts = [piece for piece in pieces("x.rs", text) if piece.lastgroup != "comment"]
    code = [piece[0] for piece in parts]

    def end(at):  # the place after the bracket that closes the one at `at`
        depth = 0
        for at in range(at, len(code)):
            depth += (code[at] in "([{") - (code[at] in ")]}")
            if not depth:
                break
        return at + 1
    kept, done, at = [], 0, 0
    while at < len(code):
        start, test = at, False
        while code[at:at + 2] == ["#", "["]:
            after = end(at + 1)
            attribute = " ".join(code[at + 1:after])
            test = test or bool(re.match(r"\[ cfg \( (all \( ([^()]* , )?)?test [,)]", attribute) or everything and re.match(r"\[ (\w+ : : )?test\b", attribute))
            at = after
        if test and code[at:at + 1] == ["pub"]:
            at = end(at + 1) if code[at + 1:at + 2] == ["("] else at + 1
        if test and (everything or code[at:at + 1] == ["mod"] and code[at + 2:at + 3] == ["{"]):
            item = code[at:at + 1] and code[at] in ITEM  # else a field, a variant or an arm
            while at < len(code) and code[at] not in (";", "{") and (item or code[at] not in (",", ")", "]", "}")):
                at = end(at)
            at = end(at) if code[at:at + 1] == ["{"] else at
            kept.append(text[done:parts[start].start()])
            done = parts[at - 1].end()
        at = max(at, start + 1)
    return "".join(kept) + text[done:]


def repeated(sources):
    """The share of code, over (path, text) pairs, in runs of RUN or more tokens that occurred before. Comments, numbers and the
    contents of strings do not count."""
    code = []
    for path, text in sources:
        code += [piece.lastgroup or piece[0] for piece in pieces(path, text) if piece.lastgroup != "comment"]
        code.append(f"end of {path}")
    first, covered = {}, bytearray(len(code))
    for start in range(len(code) - RUN + 1):
        if first.setdefault(hash(tuple(code[start:start + RUN])), start) + RUN <= start:
            covered[start:start + RUN] = b"\1" * RUN
    return sum(covered) / max(1, len(code))


def log(repo, *arguments):
    """git log of the current commit; an empty text when the repository has no history to show."""
    done = subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), "-c", "core.quotepath=false", "-c", "log.showSignature=false",
                           "-c", "log.showRoot=true", "-c", "i18n.logOutputEncoding=utf-8", "log", *arguments],
                          capture_output=True)
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


def survey(repo, files):
    """The files that cost the most reading: (tokens x changes in a year, share repeated, tokens, changes, path), highest first, without
    files that did not change. `files` maps the path of each production file to its text. This estimates what is read again for every
    change. Repeated code does not: it only tells whether a rewrite can help."""
    changed = Counter(log(repo, "--since=1.year", "--name-only", "--relative", "--format=").splitlines())
    found = []
    for path, text in files.items():
        if changed[path] and SOURCE.search(path) and len(text) <= LARGE and (size := tokens(text)) >= SMALL:
            found.append((size * changed[path], repeated([(path, text)]), size, changed[path], path))
    return sorted(found, reverse=True)


def history(repo, paths):
    """The sentence that tells author and readers which changes to expect."""
    subjects = log(repo, "-20", "--no-merges", "--format=%s", "--", *paths).splitlines()
    if not subjects:
        return "Judge by the purpose of the files; they have no history."
    return "Take them from the kind of changes these files had before (newest first):\n" + "\n".join(
        "   - " + subject[:200] for subject in subjects)


def named(files, ranges):
    """The lines that ranges such as `src/x.ts:10-42` name, as {path: numbers}. ValueError when there are none, or when one is not a place
    in `files`: an answer that cannot be right must not count as little work."""
    lines, ranges = {}, ranges if isinstance(ranges, list) else [ranges]
    if len(ranges) > 1000:
        raise ValueError("too many places")
    for item in ranges:
        found = re.fullmatch(r"(.+?):(\d{1,9})(?:-(\d{1,9}))?", str(item).strip().replace("\\", "/"))
        path = found and (found[1] if found[1] in files else re.sub(r"^[AB]/", "", found[1]))
        if path not in files:
            raise ValueError(f"no such place: {str(item)[:200]}")
        start, end = int(found[2]), min(int(found[3] or found[2]), files[path].count("\n") + 1)
        if not 1 <= start <= end:
            raise ValueError(f"no such lines: {str(item)[:200]}")
        lines.setdefault(path, set()).update(range(start, end + 1))
    if not lines:
        raise ValueError("no place named")
    return lines


def volume(files, ranges):
    """The tokens in line ranges, each line once."""
    total = 0
    for path, numbers in named(files, ranges).items():
        text = files[path].split("\n")
        total += sum(tokens(text[number - 1]) for number in numbers)
    if not total:
        raise ValueError("nothing to read")
    return total


def places(files, ranges):
    """How many separate places line ranges name; lines that touch are one place, however they were listed."""
    return sum(number - 1 not in numbers for numbers in named(files, ranges).values() for number in numbers)


def answer(text):
    """The JSON object that a reader ends with."""
    for found in reversed(list(re.finditer(r'\{\s*"', text))[-100:]):
        try:
            said = json.JSONDecoder().raw_decode(text[found.start():])[0]
            said = json.loads(json.dumps(said, ensure_ascii=False).encode("utf-8", "replace"))  # half a character could not be sent on
        except (ValueError, RecursionError):
            continue
        if "changes" in said:
            return said
    raise ValueError("no JSON at the end")


def lost(quotes, before, after):
    """The quotes that are from comments of `before` and in no comment of `after`, and all others. A reader can misquote, can take code for
    a comment, and can mean one of several equal comments, so only the first are an objection; somebody has to look at the others."""
    def squeezed(texts):
        return f" {re.sub(r'\W+', ' ', ' '.join(texts)).strip()} "
    old, new = (squeezed(piece[0] for path, text in files.items() for piece in pieces(path, text)
                         if piece.lastgroup == "comment" or piece[0].startswith(('"""', "'''"))) for files in (before, after))
    said = [(quote, squeezed([quote])) for quote in quotes if squeezed([quote]).strip()]
    gone = [quote for quote, words in said if words in old and words not in new]
    return gone, [quote[:300] for quote, _ in said if quote not in gone]


def read_once(ask, folder, before, after, expected, new):
    """One reader's opinion, with the new version under the letter `new`. ValueError when the answer cannot be used. Nothing that the
    reader can see may tell which version is new: not the name of the folder, the order of writing or the time stamps."""
    shown = {"AB".replace(new, ""): before, new: after}
    for side in "AB":
        for path, text in sorted(shown[side].items()):
            target = folder / side / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
            os.utime(target, (0, 0))
    said = answer(ask(READER.format(history=expected), folder))
    old = "AB".replace(new, "")
    try:
        if len(said["changes"]) != CHANGES or said["better"] not in ("A", "B", "same"):
            raise ValueError("incomplete")
        changes = [{"change": str(item["change"])[:200],
                    "read": [volume(before, item[old]["read"]), volume(after, item[new]["read"])],
                    "places": [places(before, item[old]["edit"]), places(after, item[new]["edit"])]} for item in said["changes"]]
        quotes = said["comments_only_in"][old]
        if not isinstance(quotes, list) or not all(isinstance(quote, str) for quote in quotes):
            raise ValueError("the comments are not a list of quotes")
        return {"prefers": {old: "original", new: "rewrite"}.get(said["better"], "neither"), "changes": changes, "quotes": quotes,
                "why": str(said["why"])[:600]}
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"incomplete: {error!r}") from None


def enough(irv, edits):
    """Whether the gain is more than small: clearly less to read, or less to read and clearly fewer places to edit."""
    return irv[1] <= irv[0] * (1 - ENOUGH) or (irv[1] < irv[0] and edits[1] <= edits[0] * (1 - FEWER))


def compare(ask, folder, before, after, expected, quotes=()):
    """Two readers see both versions in opposite order and are not told which is new; what they list to read depends on the order
    (measured), so only the sum counts. `quotes` are the comments that readers of an earlier attempt missed: a new reader may overlook them.
    Returns the opinions, the IRV of both versions, the places to edit, and the objections: none means worth having."""
    opinions, sessions = [], 0
    for new in "BA":
        for attempt in (1, 2):
            try:
                sessions += 1
                opinions.append(read_once(ask, folder / str(sessions), before, after, expected, new))
                break
            except ValueError as error:
                if attempt == 2:
                    raise ValueError(f"a reader gave no usable answer twice: {error}") from None
        if opinions[-1]["prefers"] != "rewrite":
            break  # one refusal decides
    irv, edits = ([sum(change[what][side] for opinion in opinions for change in opinion["changes"]) for side in (0, 1)]
                   for what in ("read", "places"))
    objections = [f"A reader would rather own the original: {opinion['why']}" for opinion in opinions if opinion["prefers"] == "original"]
    objections += [f"A reader sees no difference that matters: {opinion['why']}" for opinion in opinions if opinion["prefers"] == "neither"]
    if not objections and irv[1] >= irv[0]:
        objections.append(f"The likely next changes need as much reading as before or more ({irv[0]} -> {irv[1]} tokens).")
    quotes = sorted({*quotes, *(quote for opinion in opinions for quote in opinion["quotes"])})
    gone, unconfirmed = lost(quotes, before, after)
    objections += [f"This comment states an intent and is gone: {comment}" for comment in gone]
    return {"irv": irv, "places": edits, "opinions": opinions, "objections": objections, "quotes": quotes, "unconfirmed": unconfirmed}
