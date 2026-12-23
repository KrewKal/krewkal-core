"""Best-effort reading of shell commands for policy rules (policy.md sections 4.1 to 4.3).

What this module does with one command string:

- splits it into simple commands at ``;``, ``&&``, ``||``, ``|``, ``&`` and newlines,
  and also reads the text inside ``$( )``, backticks and ``sh -c '...'``;
- strips leading wrappers (``VAR=x``, ``env``, ``sudo``, ``doas``, ``nice``, ``nohup``,
  ``time``, ``command``, ``exec``, ``timeout``) and remembers ``sudo``-like ones as a flag;
- lists the paths each simple command reads, writes or deletes (``rm``, ``mv``, ``cp``,
  ``>``, ``>>``, ``tee``, ``sed -i``, ``truncate``, ``touch``, ``mkdir``, ``ln``, ``dd``,
  ``chmod``, ``chown``, ``cat`` and friends);
- lists the hosts it reaches (``curl``, ``wget``, ``git clone|fetch|push|pull``, ``pip
  install --index-url``, ``npm --registry``, ``ssh``, ``scp``, ``rsync``, ``nc``).

This is parsing, not sandboxing. An agent can write the same action in a form this module
does not recognise (an interpreter one-liner, an alias, a script file, variables). Rules
built on it can be evaded, and the docs say so.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

Op = Literal["read", "write", "delete"]

MAX_DEPTH = 3
MAX_SEGMENTS = 64

_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "|&", ";;", "(", ")", "{", "}"})
_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", ">&", "<", "<<", "<<<", "<>"})
PRIV_WRAPPERS = frozenset({"sudo", "doas", "su", "pkexec", "run0"})
_PLAIN_WRAPPERS = frozenset(
    {"nice", "nohup", "time", "command", "exec", "builtin", "stdbuf", "ionice", "caffeinate"}
)
_SUBST = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# A variable assignment anywhere in a command, with a single-quoted, double-quoted (no
# command substitution) or bare value.
_ASSIGN_ANY = re.compile(
    r"(?:^|(?<=[\s;&|(]))([A-Za-z_][A-Za-z0-9_]*)="
    r"(?:'([^']*)'|\"([^\"`]*)\"|([^\s;&|'\"`()<>]*))"
)
_HOSTISH = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)+(?::\d+)?$")
_SCP_TARGET = re.compile(r"^(?:[^@/\s]+@)?([A-Za-z0-9.-]+):")
_DEV_SINKS = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/fd/")

READ_COMMANDS = frozenset(
    {"cat", "less", "more", "head", "tail", "source", ".", "bat", "nl", "od", "xxd", "strings"}
)
# Options of sudo/env/timeout that take a value.
_SUDO_VALUE_OPTS = frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T"})
_CURL_VALUE_OPTS = frozenset(
    {
        "-o", "--output", "-H", "--header", "-d", "--data", "--data-raw", "--data-binary",
        "--data-urlencode", "-X", "--request", "-u", "--user", "-A", "--user-agent", "-e",
        "--referer", "-T", "--upload-file", "-F", "--form", "-b", "--cookie", "-c",
        "--cookie-jar", "-m", "--max-time", "--connect-timeout", "-w", "--write-out", "-K",
        "--config", "-x", "--proxy", "--resolve", "-r", "--range", "--retry", "-O",
        "--output-document", "-P", "--directory-prefix", "-U", "--cacert",
        "--cert", "--key", "-E",
    }
)  # fmt: skip
_SSH_VALUE_OPTS = frozenset(
    {"-p", "-P", "-i", "-o", "-l", "-F", "-J", "-L", "-R", "-D", "-W", "-b", "-c", "-e", "-m"}
)
_GIT_NET = frozenset({"clone", "fetch", "push", "pull", "ls-remote", "archive"})


@dataclass
class SimpleCommand:
    """One simple command after wrappers are stripped."""

    argv: list[str]
    redirects: list[tuple[str, str]] = field(default_factory=list)
    privileged: bool = False
    wrappers: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        """The command name without its directory (``/bin/rm`` is ``rm``)."""
        return self.argv[0].rsplit("/", 1)[-1] if self.argv else ""

    @property
    def text(self) -> str:
        """Arguments joined by single spaces (policy.md section 4.1 normalization)."""
        return " ".join(self.argv)


@dataclass(frozen=True)
class PathUse:
    """A path a command touches, as written (not resolved), and how."""

    path: str
    op: Op
    recursive: bool = False


@dataclass(frozen=True)
class HostUse:
    """A host a command reaches; ``port`` is ``None`` when not given."""

    host: str
    port: int | None
    via: str


def _tokens(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return command.replace(";", " ; ").replace("|", " | ").split()


def _strip_wrappers(argv: list[str]) -> tuple[list[str], bool, list[str]]:
    privileged = False
    wrappers: list[str] = []
    i = 0
    while i < len(argv):
        word = argv[i]
        base = word.rsplit("/", 1)[-1]
        if _ASSIGN.match(word):
            i += 1
            continue
        if base == "env":
            wrappers.append("env")
            i += 1
            while i < len(argv) and (argv[i].startswith("-") or _ASSIGN.match(argv[i])):
                i += 2 if argv[i] in ("-u", "-C", "-S") else 1
            continue
        if base in PRIV_WRAPPERS:
            privileged = True
            wrappers.append(base)
            i += 1
            while i < len(argv) and argv[i].startswith("-"):
                i += 2 if argv[i] in _SUDO_VALUE_OPTS else 1
            if base == "su":
                return argv[i:], privileged, wrappers
            continue
        if base in _PLAIN_WRAPPERS:
            wrappers.append(base)
            i += 1
            while i < len(argv) and argv[i].startswith("-"):
                i += 1
            continue
        if base == "timeout":
            wrappers.append(base)
            i += 1
            while i < len(argv) and argv[i].startswith("-"):
                i += 1
            i += 1  # the duration
            continue
        break
    return argv[i:], privileged, wrappers


def _split(tokens: list[str]) -> Iterator[list[str]]:
    current: list[str] = []
    for token in tokens:
        if token in _SEPARATORS:
            if current:
                yield current
            current = []
        else:
            current.append(token)
    if current:
        yield current


def _simple(words: list[str]) -> SimpleCommand:
    argv: list[str] = []
    redirects: list[tuple[str, str]] = []
    i = 0
    while i < len(words):
        word = words[i]
        if word in _REDIRECTS:
            target = words[i + 1] if i + 1 < len(words) else ""
            if argv and argv[-1].isdigit() and len(argv[-1]) == 1:
                argv.pop()  # the file descriptor number of '2>'
            if not (word == ">&" and target.isdigit()):
                redirects.append((word, target))
            i += 2
            continue
        argv.append(word)
        i += 1
    argv, privileged, wrappers = _strip_wrappers(argv)
    return SimpleCommand(argv, redirects, privileged, wrappers)


def parse(command: str, depth: int = 0) -> list[SimpleCommand]:
    """Every simple command in ``command``, nested ones included (best effort)."""
    if depth > MAX_DEPTH or not command.strip():
        return []
    out: list[SimpleCommand] = []
    for match in _SUBST.finditer(command):
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        out.extend(parse(inner, depth + 1))
    outer = _SUBST.sub(" SUBST ", command)
    for words in _split(_tokens(outer.replace("\n", " ; "))):
        cmd = _simple(words)
        if not cmd.argv and not cmd.redirects:
            continue
        out.append(cmd)
        if cmd.name in ("sh", "bash", "zsh", "dash", "ksh") and "-c" in cmd.argv:
            idx = cmd.argv.index("-c")
            if idx + 1 < len(cmd.argv):
                nested = parse(cmd.argv[idx + 1], depth + 1)
                for item in nested:
                    item.privileged = item.privileged or cmd.privileged
                out.extend(nested)
        if cmd.name == "xargs":
            rest = [w for w in cmd.argv[1:] if not w.startswith("-")]
            if rest:
                out.append(SimpleCommand(rest, [], cmd.privileged, ["xargs"]))
        if len(out) >= MAX_SEGMENTS:
            break
    return out[:MAX_SEGMENTS]


def normalized(command: str) -> str:
    """Simple commands without wrappers, joined by `` ; `` (for ``command`` rules)."""
    return " ; ".join(c.text for c in parse(command) if c.argv)


def _operands(argv: list[str]) -> list[str]:
    out: list[str] = []
    ended = False
    for word in argv[1:]:
        if not ended and word == "--":
            ended = True
            continue
        if not ended and word.startswith("-") and word != "-":
            continue
        out.append(word)
    return out


def _flags(argv: list[str]) -> str:
    return "".join(w[1:] for w in argv[1:] if w.startswith("-") and not w.startswith("--"))


def _recursive(argv: list[str]) -> bool:
    flags = _flags(argv)
    return "r" in flags or "R" in flags or "--recursive" in argv


def _sink(path: str) -> bool:
    return any(path == s or path.startswith(s) for s in _DEV_SINKS)


_SED_VALUE_OPTS = frozenset({"-e", "--expression", "-f", "--file", "-l", "--line-length"})
_SED_SCRIPT_OPTS = frozenset({"-e", "--expression", "-f", "--file"})
_BACKUP_SUFFIX = re.compile(r"^\.?[A-Za-z0-9_.~-]{0,16}$")


def _sed_files(argv: list[str]) -> list[str]:  # noqa: PLR0912 - one branch per sed option form
    """Files ``sed -i`` edits in place. Scripts (``-e``, ``-f`` or the first operand) and
    the backup suffix are never files. Without ``-i`` sed writes nothing."""
    in_place = False
    has_script = False
    operands: list[str] = []
    i = 1
    ended = False
    while i < len(argv):
        word = argv[i]
        if ended or word == "-" or not word.startswith("-"):
            operands.append(word)
        elif word == "--":
            ended = True
        elif word in _SED_VALUE_OPTS:
            has_script = has_script or word in _SED_SCRIPT_OPTS
            i += 1
        elif word.startswith(("--expression=", "--file=")):
            has_script = True
        elif word in {"-i", "--in-place"}:
            in_place = True
            # BSD sed takes the backup suffix as the next word (``-i ''``, ``-i .bak``).
            nxt = argv[i + 1] if i + 1 < len(argv) else None
            if (
                nxt is not None
                and word == "-i"
                and _BACKUP_SUFFIX.match(nxt)
                and (nxt == "" or nxt.startswith("."))
            ):
                i += 1
        elif word.startswith("--in-place="):
            in_place = True
        elif not word.startswith("--"):
            flags = word[1:]
            if "i" in flags:
                in_place = True
                flags = flags[: flags.index("i")]  # GNU -i.bak: the rest is the suffix
            for letter in ("e", "f"):
                if flags.endswith(letter):
                    has_script = True
                    i += 1  # -ne 'script'
                    break
                if letter in flags:
                    has_script = True  # -e'script' attached
        i += 1
    if not in_place:
        return []
    files = operands if has_script else operands[1:]
    return [f for f in files if f]


def _perl_files(argv: list[str]) -> list[str]:
    """Files ``perl -i`` edits in place. ``-e``/``-E`` code and ``-i`` suffixes are not
    files; without ``-e`` the first operand is the script, not a target."""
    in_place = False
    has_code = False
    operands: list[str] = []
    i = 1
    while i < len(argv):
        word = argv[i]
        if word == "--":
            operands += argv[i + 1 :]
            break
        if not word.startswith("-") or word == "-":
            operands.append(word)
        else:
            flags = word[1:]
            for pos, letter in enumerate(flags):
                if letter == "i":
                    in_place = True
                    break  # the rest is the backup suffix
                if letter in "eE":
                    has_code = True
                    if pos == len(flags) - 1:
                        i += 1  # code in the next word
                    break
                if letter in "IMmCdDlx0" and pos < len(flags) - 1:
                    break  # these take an attached value
        i += 1
    if not in_place:
        return []
    files = operands if has_code else operands[1:]
    return [f for f in files if f]


def path_uses(cmd: SimpleCommand) -> list[PathUse]:  # noqa: PLR0912, PLR0915
    """Paths one simple command reads, writes or deletes, as written."""
    uses: list[PathUse] = []
    for op, target in cmd.redirects:
        if not target or _sink(target):
            continue
        if op in ("<", "<<<", "<<"):
            if op == "<":
                uses.append(PathUse(target, "read"))
            continue
        uses.append(PathUse(target, "write"))
    name, argv = cmd.name, cmd.argv
    ops = _operands(argv)
    if name in ("rm", "unlink", "shred", "rmdir", "srm"):
        recursive = _recursive(argv) or name == "rmdir"
        uses += [PathUse(p, "delete", recursive) for p in ops]
    elif name == "mv" and ops:
        uses += [PathUse(p, "delete") for p in ops[:-1]]
        uses.append(PathUse(ops[-1], "write"))
    elif name in ("cp", "install", "rsync") and len(ops) >= 2:
        uses += [PathUse(p, "read", _recursive(argv)) for p in ops[:-1] if ":" not in p]
        if ":" not in ops[-1]:
            uses.append(PathUse(ops[-1], "write", _recursive(argv)))
    elif name == "ln" and ops:
        uses.append(PathUse(ops[-1], "write"))
    elif name in ("touch", "mkdir", "truncate", "tee"):
        values = {"-s", "--size", "-m", "--mode", "-r", "--reference", "-d", "--date"}
        skip = False
        for word in argv[1:]:
            if skip:
                skip = False
                continue
            if word in values:
                skip = True
                continue
            if word.startswith("-"):
                continue
            if not _sink(word):
                uses.append(PathUse(word, "write"))
    elif name in ("chmod", "chown", "chgrp", "chflags", "setfacl", "xattr") and len(ops) >= 2:
        uses += [PathUse(p, "write", _recursive(argv)) for p in ops[1:]]
    elif name == "sed":
        uses += [PathUse(p, "write") for p in _sed_files(argv)]
    elif name == "perl":
        uses += [PathUse(p, "write") for p in _perl_files(argv)]
    elif name == "dd":
        for word in argv[1:]:
            if word.startswith("of="):
                uses.append(PathUse(word[3:], "write"))
            elif word.startswith("if="):
                uses.append(PathUse(word[3:], "read"))
    elif name == "find" and ("-delete" in argv or ("-exec" in argv and "rm" in argv)):
        roots = [w for w in argv[1:] if not w.startswith("-") and not w.startswith("(")]
        uses += [PathUse(r, "delete", True) for r in roots[:1] or ["."]]
    elif name == "git" and len(argv) > 1 and argv[1] in ("rm", "clean"):
        targets = _operands(argv[1:]) or ["."]
        uses += [PathUse(p, "delete", argv[1] == "clean" or _recursive(argv)) for p in targets]
    elif name in READ_COMMANDS:
        uses += [PathUse(p, "read") for p in ops if not p.startswith("+")]
    return [u for u in uses if u.path and u.path != "SUBST"]


def url_host(url: str, via: str) -> HostUse | None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    return HostUse(host.lower(), port, via)


def _bare_host(word: str, via: str) -> HostUse | None:
    if "://" in word:
        return url_host(word, via)
    head = word.split("/", 1)[0]
    if _HOSTISH.match(head) and not head.replace(".", "").replace(":", "").isdigit():
        return url_host("http://" + head, via)
    if re.match(r"^\d{1,3}(\.\d{1,3}){3}(:\d+)?$", head):
        return url_host("http://" + head, via)
    return None


def _package_urls(argv: list[str], via: str) -> list[HostUse | None]:
    """Hosts of packages named by URL (``pip install git+https://...``, ``npm install
    https://.../x.tgz``, ``pkg @ https://...``). A package named only by its name goes to
    the default index, which is not inferred here."""
    out: list[HostUse | None] = []
    for i, word in enumerate(argv[1:], start=1):
        if "://" not in word or word.startswith("-") or argv[i - 1].startswith("-"):
            continue  # an option, or the value of one (--registry, --index-url)
        url = word
        head = url.split("://", 1)[0]
        if "@" in head:  # npm's name@https://...
            url = url[head.index("@") + 1 :]
        scheme, sep, rest = url.partition("+")
        if sep and "://" in rest and "://" not in scheme:
            url = rest  # git+https://, hg+https://
        out.append(url_host(url, via))
    return out


def expand_assignments(command: str) -> str:
    """``command`` with ``$NAME`` and ``${NAME}`` replaced by values assigned to ``NAME``
    earlier in the same command (``U=https://x; curl $U``). Best effort and only for
    literal values; a command without such an assignment is returned unchanged.
    Self-protection, ``command`` rules and egress hosts read this form as well as the raw
    one, so it can only add matches. Path rules and scope do not: a scratch folder named
    by a variable (``S=build/x; rm -rf $S``) stays unresolved, as before."""
    found: dict[str, str] = {}
    for match in _ASSIGN_ANY.finditer(command):
        name = match.group(1)
        value = next((g for g in match.group(2, 3, 4) if g is not None), "")
        found[name] = value
    if not found:
        return command
    tail = command
    for name, value in found.items():
        pattern = r"\$\{" + name + r"\}|\$" + name + r"(?![A-Za-z0-9_])"
        tail = re.sub(pattern, value.replace("\\", "\\\\"), tail)
    return tail


def _value_args(argv: list[str], value_opts: frozenset[str]) -> Iterator[str]:
    skip = False
    for word in argv[1:]:
        if skip:
            skip = False
            continue
        if word in value_opts:
            skip = True
            continue
        if word.startswith("-"):
            continue
        yield word


def host_uses(cmd: SimpleCommand) -> list[HostUse]:  # noqa: PLR0912
    """Hosts one simple command reaches, from recognised commands only."""
    name, argv = cmd.name, cmd.argv
    out: list[HostUse | None] = []
    if name in ("curl", "wget", "http", "https", "xh", "aria2c"):
        out += [_bare_host(w, name) for w in _value_args(argv, _CURL_VALUE_OPTS)]
    elif name == "git" and len(argv) > 1:
        sub = argv[1]
        if sub in _GIT_NET or (sub in ("remote", "submodule") and "add" in argv[2:3]):
            for word in argv[2:]:
                if "://" in word:
                    out.append(url_host(word, "git"))
                else:
                    scp = _SCP_TARGET.match(word)
                    if scp and "@" in word:
                        out.append(HostUse(scp.group(1).lower(), None, "git"))
    elif name in ("pip", "pip3", "uv", "poetry", "pipx") or (
        name.startswith("python") and "pip" in argv[1:3]
    ):
        for i, word in enumerate(argv):
            for opt in ("--index-url", "--extra-index-url", "-i", "--find-links", "-f"):
                if word == opt and i + 1 < len(argv):
                    out.append(url_host(argv[i + 1], "pip"))
                elif word.startswith(opt + "=") and opt.startswith("--"):
                    out.append(url_host(word.split("=", 1)[1], "pip"))
        out += _package_urls(argv, "pip")
    elif name in ("npm", "pnpm", "yarn", "npx"):
        for i, word in enumerate(argv):
            if word == "--registry" and i + 1 < len(argv):
                out.append(url_host(argv[i + 1], name))
            elif word.startswith("--registry="):
                out.append(url_host(word.split("=", 1)[1], name))
        out += _package_urls(argv, name)
    elif name in ("ssh", "mosh", "sftp", "ftp", "telnet"):
        words = list(_value_args(argv, _SSH_VALUE_OPTS))
        if words:
            target = words[0].rsplit("@", 1)[-1]
            out.append(_bare_host(target, name) or HostUse(target.lower(), None, name))
    elif name in ("scp", "rsync"):
        for word in _value_args(argv, _SSH_VALUE_OPTS):
            if "://" in word:
                out.append(url_host(word, name))
                continue
            scp = _SCP_TARGET.match(word)
            if scp:
                out.append(HostUse(scp.group(1).lower(), None, name))
    elif name in ("nc", "ncat", "netcat", "socat"):
        words = list(_value_args(argv, frozenset({"-p", "-s", "-w", "-x", "-X", "-i"})))
        if words and name != "socat":
            port = int(words[1]) if len(words) > 1 and words[1].isdigit() else None
            out.append(HostUse(words[0].lower(), port, name))
        for word in words if name == "socat" else []:
            found = re.search(r"(?:TCP|UDP|OPENSSL)[46]?:([^:,]+):(\d+)", word, re.I)
            if found:
                out.append(HostUse(found.group(1).lower(), int(found.group(2)), name))
    return [h for h in out if h is not None]
