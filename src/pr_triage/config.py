"""Loading of `triage.toml`, and of `triage.local.toml` next to it."""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Area:
    name: str
    paths: list[str]


@dataclass
class Repo:
    slug: str
    checkout: Path | None = None
    remote: str = "origin"
    guidance: str | None = None
    extra_maintainers: list[str] = field(default_factory=list)
    bots: list[str] = field(default_factory=list)
    trivial_conflict_paths: list[str] = field(default_factory=list)
    """Files whose conflicts are trivial to resolve, such as a changelog."""
    queue_label: str | None = None
    """Label that the merge queue sets on a queued PR."""
    queue_command: str | None = None
    """Comment that puts a PR into the merge queue, such as `@mergifyio queue`."""
    test_paths: list[str] = field(default_factory=list)
    generated_paths: list[str] = field(default_factory=list)
    areas: list[Area] = field(default_factory=list)
    permissions: dict[str, str] = field(default_factory=dict)
    """Permission level of each collaborator (`admin` ... `read`). Sync reads it from GitHub."""

    @property
    def owner(self) -> str:
        return self.slug.split("/")[0]

    @property
    def name(self) -> str:
        return self.slug.split("/")[1]


@dataclass(frozen=True)
class Store:
    """The bucket that the machines of the user share (see DESIGN.md, Store)."""

    endpoint: str
    region: str
    bucket: str
    access_key: str
    secret_key: str = field(repr=False)


@dataclass
class Config:
    me: str
    root: Path
    """Directory of `triage.toml`. Relative paths resolve against it."""
    closed_retention_days: int
    repos: list[Repo]
    model_processes: int = 2
    """The model processes (triage pass and AI reviews) that run at the same time in one process."""
    store: Store | None = None
    """The `[store]` table of `triage.local.toml`, or None: then nothing goes to a store."""

    @property
    def db_path(self) -> Path:
        return self.root / "var" / "triage.db"

    def repo(self, slug: str) -> Repo:
        for repo in self.repos:
            if repo.slug == slug:
                return repo
        raise SystemExit(f"unknown repository {slug!r}; known: {[r.slug for r in self.repos]}")

    def select(self, slug: str | None) -> list[Repo]:
        """Return the repository `slug`, or all repositories if `slug` is None."""
        return self.repos if slug is None else [self.repo(slug)]


def find(start: Path | None = None) -> Path:
    """Return the first `triage.toml` in `start` or its parents."""
    start = (start or Path.cwd()).resolve()
    for directory in [start, *start.parents]:
        if (directory / "triage.toml").is_file():
            return directory / "triage.toml"
    raise SystemExit(f"no triage.toml in {start} or its parents")


def load(path: Path) -> Config:
    raw = tomllib.loads(path.read_text())
    root = path.parent.resolve()
    repos = []
    for r in raw.get("repo", []):
        areas = [Area(a["name"], a["paths"]) for a in r.get("area", [])]
        checkout = (root / r["checkout"]).resolve() if "checkout" in r else None
        repos.append(
            Repo(
                slug=r["slug"],
                checkout=checkout,
                remote=r.get("remote", "origin"),
                guidance=r.get("guidance"),
                extra_maintainers=r.get("extra_maintainers", []),
                bots=r.get("bots", []),
                queue_label=r.get("queue_label"),
                queue_command=r.get("queue_command"),
                trivial_conflict_paths=r.get("trivial_conflict_paths", []),
                test_paths=r.get("test_paths", []),
                generated_paths=r.get("generated_paths", []),
                areas=areas,
            )
        )
    model_processes = raw.get("model_processes", 2)
    if type(model_processes) is not int or model_processes < 1:
        raise SystemExit("model_processes must be an integer of at least 1")
    store = None
    local = root / "triage.local.toml"
    if local.is_file():
        # The file holds a secret key.
        if local.stat().st_mode & 0o077:
            raise SystemExit(f"{local} must be readable only by you: chmod 600 {local}")
        if "store" in (table := tomllib.loads(local.read_text())):
            try:
                store = Store(**table["store"])
            except TypeError as e:
                raise SystemExit(f"{local}: [store]: {e}") from e
    return Config(
        me=raw["me"],
        root=root,
        closed_retention_days=raw.get("closed_retention_days", 60),
        repos=repos,
        model_processes=model_processes,
        store=store,
    )
