#!/usr/bin/env python3
"""zld: batch resolve-and-download front end for the heartleo/zlib CLI.

    zld.py doctor             check the zlib CLI (install it with Homebrew if
                              missing), credentials, a healthy domain, and the
                              login session
    zld.py resolve  < list    report the best match for each `Title :: Author`
                              line on stdin; downloads nothing
    zld.py download < list    resolve, then download every match into --dir

Policy lives here rather than in the calling model: one healthy EAPI domain,
one authenticated session, a fixed conservative fuzzy gate per request,
sequential downloads with a pause between them, and a complete report with one
row per requested line.  Standard library only.
"""

from __future__ import annotations

import argparse
import dataclasses
import difflib
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import urlsplit


FORMAT_PREFERENCE = ("epub", "mobi", "pdf")
MIN_CONFIDENCE = 0.60
AMBIGUITY_DELTA = 0.04
SAME_WORK_TITLE_RATIO = 0.90  # below this two close-scoring titles are different works
SAME_WORK_AUTHOR_RATIO = 0.80
DOWNLOAD_PAUSE = (2.0, 5.0)  # seconds, uniform random, between consecutive downloads
SEARCH_RESULTS = "20"
DEFAULT_DIR = "~/zld-books"
ENV_FILE = Path("~/.config/zlib/.env").expanduser()
DOMAIN_CACHE = Path("~/.cache/zld/domain.json").expanduser()
DOMAIN_CACHE_TTL = 45 * 60
BREW_TAP = "heartleo/tap"
BREW_FORMULA = "heartleo/tap/zlib"
DERIVATIVE_MARKERS = (
    "abridged",
    "analysis",
    "anthology",
    "collection",
    "companion",
    "digest",
    "guide",
    "notes",
    "retelling",
    "study guide",
    "summary",
    "workbook",
)
CONFIG_KEYS = {"EMAIL", "PASSWORD", "ZLIB_PROXY", "ZLIB_DOMAIN", "ZLIB_DOWNLOAD_RETRIES"}
SAFE_RUNTIME_ENV_KEYS = {
    # Enough to locate executables, user-level zlib state, temp files, locale
    # data, and TLS roots.  Never EMAIL/PASSWORD or unrelated tokens.
    "HOME",
    "PATH",
    "USER",
    "LOGNAME",
    "SHELL",
    "TMPDIR",
    "TMP",
    "TEMP",
    "LANG",
    "TZ",
    "TERM",
    "COLORTERM",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "XDG_CONFIG_HOME",
}
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
PARENTHESES_RE = re.compile(r"[(（][^()（）]*[)）]")
STEM_EDGE_CHARS = " -–—_,;"


class ZldError(RuntimeError):
    """A sanitized, user-displayable error."""


# --------------------------------------------------------------------------- data


@dataclasses.dataclass(frozen=True)
class Request:
    title: str
    author: str = ""

    def __str__(self) -> str:
        return f"{self.title} :: {self.author}" if self.author else self.title


@dataclasses.dataclass(frozen=True)
class Candidate:
    book_id: str
    name: str
    authors: tuple[str, ...]
    extension: str
    size: str
    size_bytes: int | None
    confidence: float

    @property
    def author_text(self) -> str:
        return "; ".join(self.authors)


@dataclasses.dataclass
class Outcome:
    request: Request
    status: str
    candidate: Candidate | None = None
    detail: str = ""


@dataclasses.dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def output(self) -> str:
        return self.stderr or self.stdout


class CommandRunner:
    """Run argv lists without a shell and without rendering sensitive argv."""

    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> CommandResult:
        executable = Path(argv[0]).name if argv else "command"
        try:
            completed = subprocess.run(
                list(argv),
                shell=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=dict(env) if env is not None else None,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ZldError(f"Required executable not found: {executable}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ZldError(f"{executable} timed out") from exc
        return CommandResult(completed.returncode, completed.stdout, completed.stderr)


@dataclasses.dataclass(frozen=True)
class Session:
    """How to run the zlib CLI, and which strings to redact from its output."""

    runner: CommandRunner
    env: Mapping[str, str]
    secrets: tuple[str, ...] = ()

    def run(self, *args: str, timeout: float | None) -> CommandResult:
        return self.runner.run(["zlib", *args], env=self.env, timeout=timeout)

    def json(self, *args: str, label: str, timeout: float | None) -> Any:
        result = self.run(*args, timeout=timeout)
        if result.returncode != 0:
            raise ZldError(_with_detail(f"{label} failed", result.output, self.secrets))
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise ZldError(
                _with_detail(f"{label} returned invalid JSON", result.stdout[:300], self.secrets)
            ) from exc


# ------------------------------------------------------------------------ parsing


def normalize_text(value: Any) -> str:
    """Normalize human metadata without dropping non-Latin letters."""

    text = unicodedata.normalize("NFKC", str(value or "")).casefold().replace("&", " and ")
    chars = [" " if unicodedata.category(char)[0] in {"P", "S", "Z"} else char for char in text]
    return " ".join("".join(chars).split())


def parse_entry(value: str) -> Request:
    """Parse one `Title :: Author` line; the author is optional."""

    raw = value.strip()
    if not raw:
        raise ValueError("Empty title entry")
    title, separator, author = raw.partition("::")
    title = title.strip()
    if not title:
        raise ValueError(f"Missing title in entry: {raw!r}")
    return Request(title=title, author=author.strip() if separator else "")


def parse_requests(text: str) -> list[Request]:
    """Parse one request per non-blank line of stdin text; a leading BOM is ignored."""

    entries = [line.strip() for line in text.lstrip("\ufeff").splitlines() if line.strip()]
    if not entries:
        raise ZldError("No title entries were provided on stdin")
    try:
        return [parse_entry(entry) for entry in entries]
    except ValueError as exc:
        raise ZldError(str(exc)) from exc


def parse_size(value: Any) -> int | None:
    """Convert human byte strings to bytes; missing/unknown values sort last."""

    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    match = re.fullmatch(
        r"(?i)\s*(\d+(?:\.\d+)?)\s*(b|bytes?|kb|kib|mb|mib|gb|gib|tb|tib)?\s*", text
    )
    if not match:
        return None
    unit = (match.group(2) or "b").lower()
    power = {"b": 0, "byte": 0, "bytes": 0, "kb": 1, "kib": 1, "mb": 2, "mib": 2,
             "gb": 3, "gib": 3, "tb": 4, "tib": 4}[unit]
    return int(float(match.group(1)) * (1024**power))


def _authors(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        parts = re.split(r"\s*;\s*", value)
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        parts = [str(part) for part in value]
    else:
        parts = []
    return tuple(part.strip() for part in parts if part.strip())


def _rows(payload: Any, key: str, label: str) -> list[Mapping[str, Any]]:
    """Return payload[key] as a list of objects, or fail loudly on any other shape."""

    rows = payload.get(key) if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        raise ZldError(f"{label} returned an unexpected JSON shape (no {key!r} list)")
    return [row for row in rows if isinstance(row, Mapping)]


# ------------------------------------------------------------------------ matching


def _has_unrequested_derivative_marker(request_title: str, candidate_title: str) -> bool:
    requested = normalize_text(request_title)
    candidate = normalize_text(candidate_title)
    return any(marker in candidate and marker not in requested for marker in DERIVATIVE_MARKERS)


def score_candidate(request: Request, raw: Mapping[str, Any]) -> Candidate | None:
    """Return a gated candidate, or None when the metadata is too dissimilar."""

    name = str(raw.get("name") or "").strip()
    book_id = str(raw.get("id") or "").strip()
    extension = str(raw.get("extension") or "").strip().lower().lstrip(".")
    authors = _authors(raw.get("authors"))
    if not name or not book_id or not extension:
        return None
    if _has_unrequested_derivative_marker(request.title, name):
        return None

    title_ratio = difflib.SequenceMatcher(
        None, normalize_text(request.title), normalize_text(name)
    ).ratio()
    if request.author:
        requested_author = normalize_text(request.author)
        author_ratio = max(
            (
                difflib.SequenceMatcher(None, requested_author, normalize_text(author)).ratio()
                for author in authors
            ),
            default=0.0,
        )
        # A high title score must not hide a clearly wrong or missing author.
        if author_ratio < 0.45:
            return None
        confidence = (0.80 * title_ratio) + (0.20 * author_ratio)
    else:
        confidence = title_ratio
    if title_ratio < MIN_CONFIDENCE - 0.10 or confidence < MIN_CONFIDENCE:
        return None

    size = str(raw.get("size") or "").strip()
    return Candidate(
        book_id=book_id,
        name=name,
        authors=authors,
        extension=extension,
        size=size,
        size_bytes=parse_size(size),
        confidence=confidence,
    )


def _number_signature(title: str) -> tuple[str, ...]:
    """Digit runs in a title: what separates volume 1, volume 2 and a 3rd edition."""

    return tuple(re.findall(r"\d+", title))


def _author_signature(candidate: Candidate) -> tuple[str, ...]:
    """Author names with each name's word order normalized, so `Last, First` == `First Last`."""

    names = (" ".join(sorted(normalize_text(author).split())) for author in candidate.authors)
    return tuple(sorted(name for name in names if name))


def _same_work(first: Candidate, second: Candidate) -> bool:
    """Whether two listings are the same book, tolerating typos in uploaded metadata."""

    left, right = normalize_text(first.name), normalize_text(second.name)
    # A differing number is a real distinction, however similar the rest of the title reads.
    if _number_signature(left) != _number_signature(right):
        return False
    if difflib.SequenceMatcher(None, left, right).ratio() < SAME_WORK_TITLE_RATIO:
        return False
    left_authors, right_authors = _author_signature(first), _author_signature(second)
    if left_authors == right_authors:
        return True
    # Absent author metadata is not evidence of a match; say ambiguous instead of guessing.
    if not left_authors or not right_authors:
        return False
    return (
        difflib.SequenceMatcher(None, " ".join(left_authors), " ".join(right_authors)).ratio()
        >= SAME_WORK_AUTHOR_RATIO
    )


def choose_candidate(candidates: Sequence[Candidate]) -> tuple[str, Candidate | None, str]:
    """Choose one work, flagging close but materially different hits as ambiguous."""

    if not candidates:
        return "no-match", None, ""
    ranked = sorted(
        candidates,
        key=lambda item: (
            -item.confidence,
            item.size_bytes if item.size_bytes is not None else math.inf,
            item.book_id,
        ),
    )
    top = ranked[0].confidence
    works: list[list[Candidate]] = []
    for item in ranked:
        if top - item.confidence > AMBIGUITY_DELTA:
            continue
        for group in works:
            if _same_work(group[0], item):
                group.append(item)
                break
        else:
            works.append([item])
    if len(works) > 1:
        labels = [f"{group[0].name} — {group[0].author_text or 'unknown author'}"
                  for group in works]
        return "ambiguous", None, "; ".join(labels[:4])

    same_work = works[0]
    selected = min(
        same_work,
        key=lambda item: (
            item.size_bytes if item.size_bytes is not None else math.inf,
            -item.confidence,
            item.book_id,
        ),
    )
    return "matched", selected, ""


# ------------------------------------------------------------- config & environment


def parse_env_file(path: Path | str) -> dict[str, str]:
    """Parse only simple KEY=value entries; never execute or expand the file."""

    env_path = Path(path).expanduser()
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ZldError(f"Cannot read zlib configuration: {exc.strerror or exc}") from exc
    values: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        key, separator, value = stripped.partition("=")
        key = key.strip()
        if not separator or key not in CONFIG_KEYS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


def load_config(path: Path | str = ENV_FILE) -> dict[str, str]:
    """The dotenv file, with the real environment taking precedence."""

    values = parse_env_file(path)
    for key in CONFIG_KEYS:
        if key in os.environ:
            values[key] = os.environ[key]
    return values


def secrets_of(config: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(config.get(key, "") for key in ("EMAIL", "PASSWORD", "ZLIB_PROXY"))


def safe_runtime_environment() -> dict[str, str]:
    """A minimal subprocess environment without credentials or tokens."""

    return {
        key: value
        for key, value in os.environ.items()
        if key in SAFE_RUNTIME_ENV_KEYS or key.startswith("LC_")
    }


def child_environment(config: Mapping[str, str], domain: str) -> dict[str, str]:
    env = safe_runtime_environment()
    env["ZLIB_DOMAIN"] = validate_domain(domain)
    for key in ("ZLIB_PROXY", "ZLIB_DOWNLOAD_RETRIES"):
        if config.get(key):
            env[key] = config[key]
    return env


def redact(text: Any, secrets: Iterable[str] = ()) -> str:
    """Remove credentials and proxy user-info from user-visible output."""

    value = ANSI_RE.sub("", str(text or ""))
    for secret in sorted({item for item in secrets if item}, key=len, reverse=True):
        value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"(?i)(https?://|socks5h?://)[^/@\s:]+(?::[^/@\s]*)?@", r"\1[REDACTED]@", value)
    value = re.sub(r"(?i)(--password(?:=|\s+))\S+", r"\1[REDACTED]", value)
    value = re.sub(r"(?i)(--email(?:=|\s+))\S+", r"\1[REDACTED]", value)
    return value.strip()


def _with_detail(message: str, raw: str, secrets: Iterable[str]) -> str:
    detail = redact(raw, secrets)
    return f"{message}: {detail}" if detail else message


# --------------------------------------------------------------------------- domain


def validate_domain(value: str) -> str:
    """Accept only a bare HTTPS origin and return it normalized."""

    try:
        parsed = urlsplit(value.strip().rstrip("/"))
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid domain origin") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("domain must be a bare HTTPS origin")
    return f"https://{parsed.hostname.rstrip('.').casefold()}"


def _proxy_key(proxy: str) -> str:
    return hashlib.sha256(proxy.encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, payload: Any) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with temporary.open("w", encoding="utf-8") as handle:
            os.chmod(temporary, 0o600)
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        raise ZldError(f"Cannot write state file {path}: {exc.strerror or exc}") from exc
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass  # best-effort cleanup; the real error (if any) is already raised


class DomainCache:
    """Remember the chosen domain briefly so every run does not re-probe."""

    def __init__(self, path: Path | str = DOMAIN_CACHE, ttl_seconds: int = DOMAIN_CACHE_TTL):
        self.path = Path(path).expanduser()
        self.ttl_seconds = ttl_seconds

    def load(self, proxy: str, now: float | None = None) -> str | None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            timestamp = float(payload["timestamp"])
            domain = validate_domain(str(payload["domain"]))
            proxy_key = str(payload["proxy_key"])
        except (OSError, ValueError, TypeError, KeyError):
            return None
        age = (time.time() if now is None else now) - timestamp
        if age < 0 or age > self.ttl_seconds or proxy_key != _proxy_key(proxy):
            return None
        return domain

    def save(self, domain: str, proxy: str, now: float | None = None) -> None:
        _atomic_write_json(
            self.path,
            {
                "domain": validate_domain(domain),
                "proxy_key": _proxy_key(proxy),
                "timestamp": time.time() if now is None else now,
            },
        )


def pick_domain(
    runner: CommandRunner,
    config: Mapping[str, str],
    cache: DomainCache | None = None,
) -> str:
    """The first domain `zlib doctor --eapi` reports healthy, cached briefly."""

    custom_domain = config.get("ZLIB_DOMAIN", "").strip()
    if custom_domain:
        return validate_domain(custom_domain)

    cache = cache or DomainCache()
    proxy = config.get("ZLIB_PROXY", "").strip()
    cached = cache.load(proxy)
    if cached:
        return cached

    probe = Session(runner, safe_runtime_environment(), secrets_of(config))
    args = ["doctor", "--eapi", "--json"] + (["--proxy", proxy] if proxy else [])
    payload = probe.json(*args, label="zlib doctor", timeout=90)
    if not isinstance(payload, list):
        raise ZldError("zlib doctor returned an unexpected JSON shape (not a list)")
    for row in payload:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("status") or "").strip().casefold() != "healthy":
            continue
        try:
            domain = validate_domain(str(row.get("domain") or ""))
        except ValueError:
            continue
        cache.save(domain, proxy)
        return domain
    raise ZldError("zlib doctor found no healthy EAPI domain")


# ---------------------------------------------------------------------------- login


def profile(session: Session) -> Mapping[str, Any] | None:
    """The account profile when the session is authenticated, else None."""

    result = session.run("profile", "--json", timeout=60)
    if result.returncode != 0:
        return None
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    if isinstance(payload, Mapping) and "daily_remaining" in payload and not payload.get("error"):
        return payload
    return None


def ensure_login(session: Session, config: Mapping[str, str], domain: str) -> Mapping[str, Any]:
    """Return the authenticated profile, logging in at most once if needed."""

    current = profile(session)
    if current is not None:
        return current
    email, password = config.get("EMAIL", ""), config.get("PASSWORD", "")
    if not email or not password:
        raise ZldError(
            f"No authenticated zlib session and EMAIL/PASSWORD are missing from {ENV_FILE}"
        )
    login = session.run(
        "login", "--eapi", "--domain", domain, "--email", email, "--password", password,
        timeout=120,
    )
    if login.returncode != 0:
        raise ZldError(_with_detail("zlib login failed", login.output, session.secrets))
    verified = profile(session)
    if verified is None:
        raise ZldError("zlib login did not produce an authenticated session")
    return verified


def preflight(runner: CommandRunner, config: Mapping[str, str] | None = None) -> Session:
    """Domain, environment, and login: everything a batch needs before searching."""

    config = load_config() if config is None else config
    domain = pick_domain(runner, config)
    session = Session(runner, child_environment(config, domain), secrets_of(config))
    ensure_login(session, config, domain)
    return session


# -------------------------------------------------------------------------- resolve


def search(session: Session, request: Request, extension: str) -> list[Candidate]:
    query = " ".join(part for part in (request.title, request.author) if part)
    payload = session.json(
        "search", query, "--ext", extension, "--json", "-n", SEARCH_RESULTS,
        label=f"Search for {request.title!r}",
        timeout=120,
    )
    candidates: list[Candidate] = []
    seen: set[str] = set()
    for raw in _rows(payload, "books", "zlib search"):
        candidate = score_candidate(request, raw)
        if candidate is None or candidate.extension != extension or candidate.book_id in seen:
            continue
        seen.add(candidate.book_id)
        candidates.append(candidate)
    return candidates


def resolve_one(session: Session, request: Request) -> Outcome:
    for extension in FORMAT_PREFERENCE:
        try:
            candidates = search(session, request, extension)
        except ZldError as exc:
            return Outcome(request, "failed", detail=str(exc))
        state, selected, detail = choose_candidate(candidates)
        if state == "no-match":
            continue  # fall back to the next format only when nothing passed the gate
        if state == "ambiguous":
            return Outcome(request, "skipped-ambiguous", detail=detail)
        return Outcome(request, "resolved", candidate=selected)
    return Outcome(request, "skipped-no-match")


# ------------------------------------------------------------------------- download


def tidy_stem(stem: str) -> str:
    """`Name (Author)` -> `Name`: drop parenthesised groups and close the seam.

    Nested and repeated groups go from the inside out.  Returns "" when nothing
    survives, so a caller can fall back to the untidied name.
    """

    text = stem
    while True:
        shorter = PARENTHESES_RE.sub(" ", text)
        if shorter == text:
            break
        text = shorter
    return " ".join(text.split()).strip(STEM_EDGE_CHARS)


def tidy_download(path: Path) -> tuple[Path, str]:
    """Rename a saved `Name (Author).ext` to `Name.ext`, in place.

    Returns where the file actually is now plus a note when the rename was
    declined: a finished download is never reported under a name it does not
    have, and is never overwritten by one.
    """

    stem = tidy_stem(path.stem)
    if not stem or stem == path.stem:
        return path, ""
    target = path.with_name(stem + path.suffix)
    if target.exists():
        return path, "tidied name already taken"
    try:
        return path.rename(target), ""
    except OSError as exc:
        return path, f"rename failed: {exc.strerror or exc}"


def existing_file(candidate: Candidate, destination: Path) -> Path | None:
    """A file already in `destination` that is this exact work.

    Saved names vary: the CLI writes `Name.ext`, older versions wrote
    `Name (Author).ext`, and zld tidies parenthesised groups away, so all of
    those shapes count.  The match is on the whole normalized stem, so
    `Name Study Guide.ext` does not.
    """

    stems = {
        normalize_text(candidate.name),
        normalize_text(tidy_stem(candidate.name)),
        normalize_text(f"{candidate.name} {' '.join(candidate.authors)}"),
        normalize_text(f"{candidate.name} {candidate.authors[0] if candidate.authors else ''}"),
    }
    stems.discard("")
    if not stems or not destination.is_dir():
        return None
    for path in destination.iterdir():
        if (
            path.is_file()
            and path.suffix.casefold().lstrip(".") == candidate.extension
            and normalize_text(path.stem) in stems
        ):
            return path
    return None


def _saved_path(output: str) -> str:
    for line in reversed(ANSI_RE.sub("", output).splitlines()):
        match = re.search(r"Saved to:\s*(.+?)(?:\s+\(\d+\s+bytes\))?\s*$", line)
        if match:
            return match.group(1).strip()
    return ""


def saved_file(output: str, candidate: Candidate, destination: Path) -> Path | None:
    """The file the CLI just wrote, or None when it cannot be found.

    `Saved to:` is a display line, not a path: it abbreviates the home folder to
    `~` and can name the work rather than the file (`Name (Author).epub` for a
    file written as `Name.epub`).  So it is a hint — trusted when it resolves to
    a real file, and otherwise replaced by looking the work up in `destination`.
    """

    reported = _saved_path(output)
    if reported:
        path = Path(reported).expanduser()
        if path.is_file():
            return path
    return existing_file(candidate, destination)


def download_all(
    session: Session,
    outcomes: Sequence[Outcome],
    destination: Path,
    sleep_fn: Callable[[float], None] = time.sleep,
    random_fn: Callable[[float, float], float] = random.uniform,
) -> None:
    """Download every resolved outcome sequentially, skipping works already on disk."""

    try:
        destination.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ZldError(f"Cannot create destination {destination}: {exc.strerror or exc}") from exc
    seen: set[str] = set()
    attempted = False
    for outcome in outcomes:
        candidate = outcome.candidate
        if outcome.status != "resolved" or candidate is None:
            continue
        if candidate.book_id in seen:
            outcome.status, outcome.detail = "skipped-existing", "duplicate request in this batch"
            continue
        seen.add(candidate.book_id)
        existing = existing_file(candidate, destination)
        if existing is not None:
            outcome.status, outcome.detail = "skipped-existing", f"existing file: {existing.name}"
            continue

        if attempted:
            sleep_fn(random_fn(*DOWNLOAD_PAUSE))
        attempted = True
        result = session.run("download", candidate.book_id, "-d", str(destination), timeout=None)
        if result.returncode != 0:
            outcome.status = "failed"
            outcome.detail = _with_detail("download failed", result.output, session.secrets)
            continue
        outcome.status = "downloaded"
        saved = saved_file(result.stdout, candidate, destination)
        if saved is None:
            outcome.detail = "download completed, but the file is not in the destination"
            continue
        path, note = tidy_download(saved)
        outcome.detail = f"{path} ({note})" if note else str(path)


def fetch(
    requests: Sequence[Request],
    destination: Path | None = None,
    runner: CommandRunner | None = None,
) -> list[Outcome]:
    """Resolve every request; download the matches when a destination is given."""

    try:
        session = preflight(runner or CommandRunner())
    except ZldError as exc:
        return [Outcome(request, "failed", detail=str(exc)) for request in requests]
    outcomes = [resolve_one(session, request) for request in requests]
    if destination is not None:
        try:
            download_all(session, outcomes, destination)
        except ZldError as exc:
            for outcome in outcomes:
                if outcome.status == "resolved":
                    outcome.status, outcome.detail = "failed", str(exc)
    return outcomes


# --------------------------------------------------------------------------- doctor


def ensure_cli() -> str:
    """The zlib executable path, installing it with Homebrew when it is absent."""

    found = shutil.which("zlib")
    if found:
        return found
    if not shutil.which("brew"):
        raise ZldError("zlib CLI not found and Homebrew is not installed (https://brew.sh)")
    print(f"zlib CLI not found; installing {BREW_FORMULA} with Homebrew…", file=sys.stderr)
    for argv in (["brew", "tap", BREW_TAP], ["brew", "install", BREW_FORMULA]):
        completed = subprocess.run(argv, shell=False, check=False)  # inherit stdio: show progress
        if completed.returncode != 0:
            raise ZldError(f"{' '.join(argv)} failed with exit status {completed.returncode}")
    found = shutil.which("zlib")
    if not found:
        raise ZldError("Homebrew reported success but zlib is still not on PATH")
    return found


def doctor(runner: CommandRunner | None = None) -> int:
    """Check every precondition a batch needs, fixing the one that is fixable."""

    runner = runner or CommandRunner()
    checks: list[tuple[str, str, str]] = []

    def finish() -> int:
        print(render_checks(checks))
        return 0 if all(status != "FAIL" for _, status, _ in checks) else 1

    try:
        path = ensure_cli()
    except ZldError as exc:
        checks.append(("zlib CLI", "FAIL", str(exc)))
        return finish()
    version = runner.run(["zlib", "version"], env=safe_runtime_environment(), timeout=30)
    checks.append((
        "zlib CLI",
        "ok" if version.returncode == 0 else "FAIL",
        f"{path} — {version.output.strip() or 'version unknown'}",
    ))

    config = load_config()
    if config.get("EMAIL") and config.get("PASSWORD"):
        checks.append(("credentials", "ok", f"EMAIL and PASSWORD found in {ENV_FILE}"))
    else:
        checks.append(("credentials", "warn",
                       f"EMAIL/PASSWORD missing from {ENV_FILE}; relying on an existing session"))

    try:
        domain = pick_domain(runner, config, DomainCache(ttl_seconds=0))  # re-probe, then refresh
    except ZldError as exc:
        checks.append(("domain", "FAIL", str(exc)))
        return finish()
    checks.append(("domain", "ok", domain))

    session = Session(runner, child_environment(config, domain), secrets_of(config))
    try:
        account = ensure_login(session, config, domain)
    except ZldError as exc:
        checks.append(("session", "FAIL", str(exc)))
        return finish()
    remaining, allowed = account.get("daily_remaining"), account.get("daily_allowed")
    checks.append((
        "session",
        "warn" if remaining == 0 else "ok",
        f"authenticated; {remaining}/{allowed} downloads left today",
    ))
    return finish()


# --------------------------------------------------------------------------- report


def _cell(value: Any) -> str:
    return str(value or "—").replace("|", "\\|").replace("\n", " ")


def render_report(outcomes: Sequence[Outcome]) -> str:
    lines = [
        "| Requested | Matched title / author | Size | Format | Confidence | Outcome |",
        "|---|---|---:|---|---:|---|",
    ]
    for outcome in outcomes:
        candidate = outcome.candidate
        matched = size = extension = confidence = "—"
        if candidate is not None:
            matched = candidate.name + (f" — {candidate.author_text}" if candidate.author_text else "")
            size, extension, confidence = candidate.size, candidate.extension, f"{candidate.confidence:.3f}"
        status = outcome.status + (f" — {outcome.detail}" if outcome.detail else "")
        cells = (str(outcome.request), matched, size, extension, confidence, status)
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    return "\n".join(lines)


def render_checks(checks: Sequence[tuple[str, str, str]]) -> str:
    lines = ["| Check | Status | Detail |", "|---|---|---|"]
    for name, status, detail in checks:
        lines.append(f"| {_cell(name)} | {status} | {_cell(detail)} |")
    return "\n".join(lines)


# ------------------------------------------------------------------------------ CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zld",
        description="Resolve and download ebooks through the heartleo/zlib CLI.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "doctor",
        help="Check the zlib CLI (installing it with Homebrew if missing), credentials, "
             "domain health, and the login session",
    )
    commands.add_parser(
        "resolve",
        help="Read 'Title :: Author' lines from stdin and report the best match for each; "
             "downloads nothing",
    )
    download = commands.add_parser("download", help="Resolve, then download every match")
    download.add_argument(
        "--dir", default=DEFAULT_DIR, metavar="DIR",
        help=f"Destination folder (default: {DEFAULT_DIR})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "doctor":
            return doctor()
        if sys.stdin.isatty():
            raise ZldError("Pipe 'Title :: Author' lines to stdin, one per line")
        requests = parse_requests(sys.stdin.read())
        destination = Path(args.dir).expanduser() if args.command == "download" else None
        outcomes = fetch(requests, destination)
    except ZldError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(render_report(outcomes))
    return 0 if all(outcome.status != "failed" for outcome in outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
