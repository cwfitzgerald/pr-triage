import gzip
import json

from pr_triage import db, discussion, panel
from pr_triage.config import Repo


def test_response_comes_from_the_store_until_the_stamp_changes(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "t.db")
    repo = Repo(slug="o/r")
    reads = []

    def read(client, conn, repo, number):
        reads.append(number)
        return {"n": len(reads)}

    monkeypatch.setattr(discussion, "read", read)
    row = {"number": 5, "updated_at": "2026-01-01T00:00:00Z"}

    def get(row, fresh=False):
        body = panel.response("discussion", None, conn, repo, row, fresh)
        return json.loads(gzip.decompress(body))

    assert get(row) == {"n": 1}
    assert get(row) == {"n": 1}
    assert get(row, fresh=True) == {"n": 2}
    assert get(row | {"updated_at": "2026-01-02T00:00:00Z"}) == {"n": 3}
    assert reads == [5, 5, 5]


def test_diff_stamp_follows_the_head_and_the_path_classes():
    row = {"head_sha": "a" * 40, "base_ref": "trunk"}
    a = panel.stamp("diff", Repo(slug="o/r"), row)
    assert a != panel.stamp("diff", Repo(slug="o/r", test_paths=["tests/**"]), row)
    assert a != panel.stamp("diff", Repo(slug="o/r"), {"head_sha": "b" * 40, "base_ref": "trunk"})
    assert a != panel.stamp("diff", Repo(slug="o/r"), row | {"base_ref": "v1"})


def test_diff_stamp_tracks_the_merge_base(tmp_path, monkeypatch):
    repo = Repo(slug="o/r", checkout=tmp_path)
    row = {"head_sha": "a" * 40, "base_ref": "trunk", "base_sha": "one"}
    monkeypatch.setattr(
        panel.diff, "merge_base", lambda _, base, head: "b" if base != "three" else "c"
    )
    stamp = panel.stamp("diff", repo, row)
    assert stamp == panel.stamp("diff", repo, row | {"base_sha": "two"})
    assert stamp != panel.stamp("diff", repo, row | {"base_sha": "three"})
