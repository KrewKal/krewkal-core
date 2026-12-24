"""Telling written text from run commands in a shell command (ADR 0027, ADR 0028).

Self-protection checks a shell command by the names in its text. Agents search docs, write
commit messages and echo text that mention ``krewkal approve`` or ``$KREWKAL_HOME``, and
those calls were denied although nothing ran. ``code_view`` returns the command with the
text the shell only prints, searches for or writes replaced by a placeholder, so the name
checks see what would run. Data is:

- the arguments of ``echo`` and ``printf``;
- the search pattern of ``grep`` and ``rg`` (the first operand, or each ``-e`` value).
  The files they read stay visible. ``rg`` with ``--pre``, ``--hostname-bin`` or
  ``--search-zip`` (options that start other programs) is not read;
- the message of ``git commit -m``/``--message`` and a heredoc fed to ``git commit -F -``
  (not with ``-e``, which opens an editor on it);
- a heredoc body fed to ``cat`` or ``tee``;
- a ``sed`` script made only of ``s`` commands whose flags are among ``g p i I m M`` and
  digits (no ``e``, ``w`` or ``r``).

Command substitutions inside data are read the same way, so ``echo "$(krewkal ...)"`` is
still seen. A parameter expansion inside printed or written text (``echo $KREWKAL_HOME``)
only prints its value and is dropped with the text. A printed word that holds a glob
character could list a directory (``echo ~/.krewkal/*``), so it stays as written. In
search patterns parameter expansions stay visible. Redirect targets, file operands and
every other word stay as written, so a write to a protected path is still seen.

The view changes nothing unless the reader understands the whole command and every simple
command in it, nested ones included, is on a short list of commands that never execute
their input or arguments (``cat``, ``tee``, ``echo``, ``printf``, ``grep``, ``rg``, some
``git`` subcommands, ``sed`` as above, ``cd``, ``ls``, ``head`` and a few more). Anything
else (``bash -c``, ``sh``, ``eval``, ``xargs``, ``python``, ``base64``, any other command,
a variable assignment, a command name held in a variable, backquotes, a comment, a
subshell, process substitution, ``$'...'``, arithmetic, an unterminated quote or heredoc)
returns the command unchanged, so the checks behave as they did before. Python code is
never treated as data: a program is not text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PLACEHOLDER = "DATA"
MAX_DEPTH = 3

# Commands that never execute their arguments or their input.
_PLAIN = frozenset(
    {
        "cat",
        "tee",
        "echo",
        "printf",
        "cd",
        "ls",
        "pwd",
        "head",
        "tail",
        "wc",
        "cut",
        "tr",
        "mkdir",
        "touch",
        "cp",
        "mv",
        "rm",
        "true",
        "false",
    }
)
# grep and rg options that take a value in the next word (or attached to a short option).
_GREP_SHORT_VALUE = frozenset("efmABCdD")
_GREP_LONG_VALUE = frozenset(
    {
        "--regexp",
        "--file",
        "--max-count",
        "--after-context",
        "--before-context",
        "--context",
        "--include",
        "--exclude",
        "--exclude-from",
        "--exclude-dir",
        "--directories",
        "--devices",
        "--label",
        "--binary-files",
        "--group-separator",
    }
)
_RG_SHORT_VALUE = frozenset("efgtTABCmMjErd")
_RG_LONG_VALUE = frozenset(
    {
        "--regexp",
        "--file",
        "--glob",
        "--iglob",
        "--type",
        "--type-not",
        "--type-add",
        "--type-clear",
        "--max-count",
        "--max-columns",
        "--context",
        "--after-context",
        "--before-context",
        "--threads",
        "--encoding",
        "--sort",
        "--sortr",
        "--replace",
        "--max-depth",
        "--max-filesize",
        "--path-separator",
        "--ignore-file",
        "--engine",
        "--color",
        "--colors",
        "--context-separator",
        "--field-match-separator",
        "--field-context-separator",
        "--dfa-size-limit",
        "--regex-size-limit",
        "--pre-glob",
        "--hyperlink-format",
    }
)
# rg options that start another program: a command using one is not read.
_RG_RUNS = ("--pre", "--hostname-bin", "--search-zip")
_GIT_SAFE = frozenset({"commit", "add", "status", "log", "diff", "show", "rev-parse", "branch"})
_GIT_COMMIT_SHORT = frozenset("aqvsnm")
_SED_PLAIN_OPTS = frozenset(
    {
        "-n",
        "-E",
        "-r",
        "-s",
        "-u",
        "-z",
        "--quiet",
        "--silent",
        "--posix",
        "--regexp-extended",
        "--separate",
        "--unbuffered",
        "--null-data",
        "--sandbox",
    }
)
_SED_FLAGS = frozenset("gpiIMm0123456789")
_REDIRECT = re.compile(r"\d*(?:&>>|&>|>>|>&|>\||<<<|<<-|<<|<>|<&|>|<)")
_OPERATOR = re.compile(r"&&|\|\||\|&|;;|[|;&]")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]")
_BRACED = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
_WORD_END = frozenset(" \t\n;&|()<>")
# Quoted text and escaped characters, which never glob.
_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.", re.DOTALL)


class _UnsureError(Exception):
    """The command uses something this reader does not handle."""


@dataclass
class _Word:
    raw: str
    value: str | None  # after quote removal; None when the word expands anything
    substs: list[_Seq] = field(default_factory=list)
    params: list[str] = field(default_factory=list)


@dataclass
class _Heredoc:
    raw: str  # the operator and delimiter as written
    delim: str
    quoted: bool
    strip_tabs: bool
    body: str = ""
    value: str | None = None  # the text the command reads, when it expands nothing
    substs: list[_Seq] = field(default_factory=list)
    params: list[str] = field(default_factory=list)


@dataclass
class _Redirect:
    raw: str
    heredoc: _Heredoc | None = None


@dataclass
class _Simple:
    parts: list[_Word | _Redirect] = field(default_factory=list)

    @property
    def words(self) -> list[_Word]:
        return [p for p in self.parts if isinstance(p, _Word)]

    @property
    def heredocs(self) -> list[_Heredoc]:
        return [p.heredoc for p in self.parts if isinstance(p, _Redirect) and p.heredoc]


_Seq = list[_Simple | str]


@dataclass
class _Plan:
    data_words: set[int] = field(default_factory=set)  # ids of words that are data
    data_heredocs: set[int] = field(default_factory=set)
    # Search patterns: data, but parameter expansions in them stay visible.
    pattern_words: set[int] = field(default_factory=set)


def code_view(command: str) -> str:
    """``command`` with printed or written text replaced, or ``command`` unchanged."""
    try:
        seq = _Lexer(command, 0, 0).parse(nested=False)
        plans: dict[int, _Plan] = {}
        _plan_all(seq, plans)
        return _view(seq, plans)
    except (_UnsureError, RecursionError):
        return command


# -- reading ----------------------------------------------------------------------------


class _Lexer:
    def __init__(self, text: str, start: int, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise _UnsureError
        self.s = text
        self.i = start
        self.depth = depth

    def parse(self, *, nested: bool) -> _Seq:  # noqa: PLR0912 - one branch per token kind
        s, n = self.s, len(self.s)
        items: _Seq = []
        current = _Simple()
        pending: list[_Heredoc] = []

        def flush() -> None:
            nonlocal current
            if current.parts:
                items.append(current)
            current = _Simple()

        while True:
            if self.i >= n:
                if nested or pending:
                    raise _UnsureError
                flush()
                return items
            c = s[self.i]
            if c in " \t":
                self.i += 1
            elif s.startswith("\\\n", self.i):
                self.i += 2
            elif c == "\n":
                self.i += 1
                self._bodies(pending)
                pending = []
                flush()
                items.append("\n")
            elif c == ")":
                if not nested or pending:
                    raise _UnsureError
                self.i += 1
                flush()
                return items
            elif c in "(#":
                raise _UnsureError  # subshells, groups and comments are not read
            elif m := _REDIRECT.match(s, self.i):
                current.parts.append(self._redirect(m.group(0), pending))
            elif m := _OPERATOR.match(s, self.i):
                if m.group(0) == ";;":
                    raise _UnsureError
                self.i = m.end()
                flush()
                items.append(m.group(0))
            else:
                current.parts.append(self._word())

    def _redirect(self, op: str, pending: list[_Heredoc]) -> _Redirect:
        start = self.i
        self.i += len(op)
        if self.i < len(self.s) and self.s[self.i] == "(":
            raise _UnsureError  # process substitution
        while self.i < len(self.s) and self.s[self.i] in " \t":
            self.i += 1
        if self.i >= len(self.s) or self.s[self.i] in _WORD_END:
            raise _UnsureError
        target = self._word()
        raw = self.s[start : self.i]
        if op.lstrip("0123456789") in ("<<", "<<-"):
            if target.value is None or not target.value:
                raise _UnsureError
            quoted = any(ch in target.raw for ch in "'\"\\")
            doc = _Heredoc(raw, target.value, quoted, op.endswith("-"))
            pending.append(doc)
            return _Redirect(raw, doc)
        return _Redirect(raw)

    def _bodies(self, pending: list[_Heredoc]) -> None:
        s, n = self.s, len(self.s)
        for doc in pending:
            lines: list[str] = []
            while True:
                if self.i >= n:
                    raise _UnsureError
                end = s.find("\n", self.i)
                line = s[self.i : n if end < 0 else end]
                self.i = n if end < 0 else end + 1
                check = line.lstrip("\t") if doc.strip_tabs else line
                if check == doc.delim:
                    break
                lines.append(check)
            doc.body = "".join(line + "\n" for line in lines)
            if doc.quoted:
                doc.value = doc.body
            else:
                sub = _Lexer(doc.body, 0, self.depth)
                parts: list[str] = []
                sub.expanding(None, parts, doc.substs, doc.params)
                if not doc.substs and not doc.params:
                    doc.value = "".join(parts)

    def _word(self) -> _Word:
        s, n = self.s, len(self.s)
        start = self.i
        parts: list[str] = []
        substs: list[_Seq] = []
        params: list[str] = []
        while self.i < n and s[self.i] not in _WORD_END:
            c = s[self.i]
            if c == "\\":
                if self.i + 1 >= n:
                    raise _UnsureError
                if s[self.i + 1] != "\n":
                    parts.append(s[self.i + 1])
                self.i += 2
            elif c == "'":
                end = s.find("'", self.i + 1)
                if end < 0:
                    raise _UnsureError
                parts.append(s[self.i + 1 : end])
                self.i = end + 1
            elif c == '"':
                self.i += 1
                self.expanding('"', parts, substs, params)
            elif c in "$`":
                if not self._dollar(substs, params):
                    parts.append(c)
                    self.i += 1
            else:
                parts.append(c)
                self.i += 1
        if self.i == start:
            raise _UnsureError
        value = None if substs or params else "".join(parts)
        return _Word(s[start : self.i], value, substs, params)

    def expanding(
        self, end: str | None, parts: list[str], substs: list[_Seq], params: list[str]
    ) -> None:
        """Read double-quoted text (``end='"'``) or an unquoted heredoc body (``None``)."""
        s, n = self.s, len(self.s)
        escapable = '$`"\\\n' if end else "$`\\\n"
        while True:
            if self.i >= n:
                if end:
                    raise _UnsureError
                return
            c = s[self.i]
            if end and c == end:
                self.i += 1
                return
            if c == "\\" and self.i + 1 < n and s[self.i + 1] in escapable:
                if s[self.i + 1] != "\n":
                    parts.append(s[self.i + 1])
                self.i += 2
            elif c in "$`":
                if not self._dollar(substs, params):
                    parts.append(c)
                    self.i += 1
            else:
                parts.append(c)
                self.i += 1

    def _dollar(self, substs: list[_Seq], params: list[str]) -> bool:
        """Read an expansion at ``self.i``; False when the ``$`` is a plain character."""
        s, n, i = self.s, len(self.s), self.i
        if s[i] == "`":
            raise _UnsureError  # backquotes have their own escaping rules
        nxt = s[i + 1] if i + 1 < n else ""
        if nxt == "(":
            if s.startswith("$((", i):
                raise _UnsureError
            sub = _Lexer(s, i + 2, self.depth + 1)
            substs.append(sub.parse(nested=True))
            self.i = sub.i
            return True
        if nxt == "{":
            m = _BRACED.match(s, i)
            if not m:
                raise _UnsureError
            params.append(m.group(0))
            self.i = m.end()
            return True
        if nxt in "'\"[":
            raise _UnsureError  # $'...', $"..." and $[...]
        m = _NAME.match(s, i + 1)
        if m:
            params.append("$" + m.group(0))
            self.i = m.end()
            return True
        return False


# -- deciding what is data ------------------------------------------------------------------


def _plan_all(seq: _Seq, plans: dict[int, _Plan]) -> None:
    for item in seq:
        if isinstance(item, str):
            continue
        plans[id(item)] = _plan(item)
        for word in item.words:
            for sub in word.substs:
                _plan_all(sub, plans)
        for doc in item.heredocs:
            for sub in doc.substs:
                _plan_all(sub, plans)


def _plan(cmd: _Simple) -> _Plan:  # noqa: PLR0911
    words = cmd.words
    if not words:
        return _Plan()
    name = words[0].value
    if name is None or "/" in name or _ASSIGN.match(name):
        raise _UnsureError
    if name in ("echo", "printf"):
        return _Plan(data_words={id(w) for w in words[1:]})
    if name in ("cat", "tee"):
        return _Plan(data_heredocs={id(d) for d in cmd.heredocs})
    if name in _PLAIN:
        return _Plan()
    if name == "git":
        return _plan_git(cmd)
    if name == "sed":
        return _plan_sed(words)
    if name == "grep":
        return _plan_search(words, _GREP_SHORT_VALUE, _GREP_LONG_VALUE, rg=False)
    if name == "rg":
        return _plan_search(words, _RG_SHORT_VALUE, _RG_LONG_VALUE, rg=True)
    raise _UnsureError


def _plan_search(  # noqa: PLR0912
    words: list[_Word], short_value: frozenset[str], long_value: frozenset[str], *, rg: bool
) -> _Plan:
    """The pattern words of a ``grep`` or ``rg`` call. Files and option values stay."""
    patterns: set[int] = set()
    positional: list[_Word] = []
    explicit = False  # -e or -f given, so every operand is a file
    k = 1
    while k < len(words):
        word = words[k]
        value = word.value
        if value is None:
            positional.append(word)
        elif value == "--":
            positional.extend(words[k + 1 :])
            break
        elif value.startswith("--"):
            name = value.split("=", 1)[0]
            if rg and (name in _RG_RUNS or name.startswith("--pre")):
                raise _UnsureError
            if name in ("--regexp", "--file"):
                explicit = True
            if name == "--regexp":
                if "=" in value:
                    patterns.add(id(word))
                elif k + 1 < len(words):
                    patterns.add(id(words[k + 1]))
            if "=" not in value and name in long_value:
                k += 1
        elif value.startswith("-") and value != "-":
            letters = value[1:]
            if rg and "z" in letters:
                raise _UnsureError  # --search-zip starts decompressors
            for j, letter in enumerate(letters):
                if letter not in short_value:
                    continue
                attached = j + 1 < len(letters)
                if letter in "ef":
                    explicit = True
                if letter == "e":
                    if attached:
                        patterns.add(id(word))
                    elif k + 1 < len(words):
                        patterns.add(id(words[k + 1]))
                if not attached:
                    k += 1
                break
        else:
            positional.append(word)
        k += 1
    if not explicit and positional:
        patterns.add(id(positional[0]))
    return _Plan(pattern_words=patterns)


def _plan_git(cmd: _Simple) -> _Plan:  # noqa: PLR0912
    words = cmd.words
    k = 1
    while k < len(words) and words[k].value in ("-C", "--no-pager"):
        k += 2 if words[k].value == "-C" else 1
    if k >= len(words) or words[k].value not in _GIT_SAFE:
        raise _UnsureError
    plan = _Plan()
    if words[k].value != "commit":
        return plan
    k += 1
    while k < len(words):
        value = words[k].value
        if value is None:
            k += 1
            continue
        if value in ("-e", "--edit"):
            raise _UnsureError
        if value in ("-m", "--message") and k + 1 < len(words):
            plan.data_words.add(id(words[k + 1]))
            k += 2
            continue
        if value.startswith("--message="):
            plan.data_words.add(id(words[k]))
        elif value in ("-F", "--file") and k + 1 < len(words) and words[k + 1].value == "-":
            plan.data_heredocs = {id(d) for d in cmd.heredocs}
            k += 2
            continue
        elif value == "--file=-":
            plan.data_heredocs = {id(d) for d in cmd.heredocs}
        elif value.startswith("-") and not value.startswith("--") and len(value) > 1:
            letters = value[1:]
            if "e" in letters:
                raise _UnsureError
            head = letters.split("m", 1)[0]
            if "m" in letters and set(head) <= _GIT_COMMIT_SHORT:
                if letters.endswith("m") and letters.index("m") == len(letters) - 1:
                    if k + 1 < len(words):
                        plan.data_words.add(id(words[k + 1]))
                    k += 2
                    continue
                plan.data_words.add(id(words[k]))  # -m'message' attached
        k += 1
    return plan


def _plan_sed(words: list[_Word]) -> _Plan:  # noqa: PLR0912
    scripts: list[int] = []
    operands: list[int] = []
    explicit = False
    k = 1
    while k < len(words):
        value = words[k].value
        if value is None:
            operands.append(k)
        elif value in ("-e", "--expression"):
            scripts.append(k + 1)
            explicit = True
            k += 1
        elif value == "-i":
            nxt = words[k + 1].value if k + 1 < len(words) else None
            if nxt is not None and (nxt == "" or (nxt.startswith(".") and len(nxt) <= 16)):
                k += 1
        elif value.startswith(("-i", "--in-place")) or value in _SED_PLAIN_OPTS:
            pass
        elif value == "--":
            operands.extend(range(k + 1, len(words)))
            break
        elif value.startswith("-") and value != "-":
            letters = value[1:]
            if set(letters) <= set("nErsuz"):
                pass
            elif letters.endswith("e") and set(letters[:-1]) <= set("nErsuz"):
                scripts.append(k + 1)
                explicit = True
                k += 1
            else:
                raise _UnsureError  # -f, --file, --expression= and the rest
        else:
            operands.append(k)
        k += 1
    if not explicit:
        if not operands:
            raise _UnsureError
        scripts = [operands[0]]
    ids: set[int] = set()
    for idx in scripts:
        if idx >= len(words):
            raise _UnsureError
        script = words[idx].value
        if script is None or not substitutions_only(script):
            raise _UnsureError
        ids.add(id(words[idx]))
    return _Plan(data_words=ids)


def substitutions_only(script: str) -> bool:  # noqa: PLR0912
    """True when a sed script is only ``s`` commands that print or edit text."""
    n = len(script)
    i = 0
    seen = False
    while True:
        while i < n and script[i] in " \t\n;":
            i += 1
        if i >= n:
            return seen
        for _ in range(2):
            i = _sed_address(script, i)
            if i < 0:
                return False
            if i < n and script[i] == ",":
                i += 1
            else:
                break
        while i < n and script[i] in " \t!":
            i += 1
        if i + 1 >= n or script[i] != "s":
            return False
        delim = script[i + 1]
        if delim in "\\\n" or delim.isalnum() or delim.isspace():
            return False
        i += 2
        for _ in range(2):
            while True:
                if i >= n:
                    return False
                if script[i] == "\\":
                    i += 2
                    continue
                if script[i] == delim:
                    i += 1
                    break
                i += 1
        while i < n and script[i] in _SED_FLAGS:
            i += 1
        if i < n and script[i] not in " \t\n;":
            return False
        seen = True


def _sed_address(script: str, i: int) -> int:
    n = len(script)
    if i < n and script[i] == "$":
        return i + 1
    if i < n and script[i].isdigit():
        while i < n and script[i].isdigit():
            i += 1
        return i
    if i < n and script[i] == "/":
        i += 1
        while i < n and script[i] != "/":
            if script[i] == "\n":
                return -1
            i += 2 if script[i] == "\\" else 1
        return i + 1 if i < n else -1
    return i


# -- writing the view -------------------------------------------------------------------


def _view(seq: _Seq, plans: dict[int, _Plan]) -> str:
    out: list[str] = []
    for item in seq:
        if isinstance(item, str):
            out.append("\n" if item == "\n" else f" {item} ")
            continue
        out.append(_view_simple(item, plans))
    return "".join(out)


def _view_simple(cmd: _Simple, plans: dict[int, _Plan]) -> str:
    plan = plans[id(cmd)]
    out: list[str] = []
    tail: list[str] = []
    for part in cmd.parts:
        if isinstance(part, _Word):
            if id(part) in plan.pattern_words:
                out.append(_data(part.substs, part.params, plans))
            elif id(part) in plan.data_words:
                # A parameter in printed text only prints its value. A word that can glob
                # could list a directory, so it stays as written.
                if _can_glob(part.raw):
                    out.append(part.raw)
                else:
                    out.append(_data(part.substs, [], plans))
            else:
                out.append(part.raw)
            continue
        out.append(part.raw)
        doc = part.heredoc
        if doc is None:
            continue
        if id(doc) in plan.data_heredocs:
            if doc.substs:
                out.append(_data(doc.substs, [], plans))
        else:
            tail.append(doc.body)
    text = " ".join(out)
    if tail:
        text += "\n" + "".join(tail)
    return text


def _can_glob(raw: str) -> bool:
    """True when a word as written holds a glob character outside quotes."""
    return any(ch in _QUOTED.sub("", raw) for ch in "*?[")


def _data(substs: list[_Seq], params: list[str], plans: dict[int, _Plan]) -> str:
    pieces = [PLACEHOLDER]
    pieces += [f"$({_view(sub, plans)})" for sub in substs]
    pieces += params
    return " ".join(pieces)
