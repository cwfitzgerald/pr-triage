import json

import pytest

from pr_triage import assign, db


class FakeClient:
    """Knows the users in `ids` and assigns only those in `assignable`."""

    def __init__(self, ids: dict, assignable: set):
        self.ids = ids
        self.assignable = assignable
        self.assigned = ["old"]

    def run(self, query: str, **v) -> dict:
        if "login" in v:
            return {"user": {"id": self.ids[v["login"]]} if v["login"] in self.ids else None}
        login = next(k for k, i in self.ids.items() if i == v["user"])
        field = "addAssigneesToAssignable" if "addAssignees" in query else "removeAssignees"
        if field == "addAssigneesToAssignable" and login in self.assignable:
            self.assigned.append(login)
        elif field != "addAssigneesToAssignable":
            field = "removeAssigneesFromAssignable"
            self.assigned.remove(login)
        nodes = [{"login": name} for name in self.assigned]
        return {field: {"assignable": {"assignees": {"nodes": nodes}}}}


def test_set_assignee_stores_what_github_returns(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    facts = json.dumps({"assignees": ["old"], "title": "t"})
    conn.execute("INSERT INTO prs VALUES ('o/r', 5, 'PR_1', 'open', NULL, ?)", (facts,))
    client = FakeClient({"A": "U_a", "old": "U_old", "outsider": "U_x"}, {"A"})

    def stored():
        (text,) = conn.execute("SELECT facts FROM prs").fetchone()
        return json.loads(text)

    # GitHub gives the login in its own case.
    assign.set_assignee(client, conn, "o/r", 5, "A", True)
    assert stored() == {"assignees": ["old", "A"], "title": "t"}
    assign.set_assignee(client, conn, "o/r", 5, "old", False)
    assert stored()["assignees"] == ["A"]
    with pytest.raises(assign.AssignError, match="no user"):
        assign.set_assignee(client, conn, "o/r", 5, "nobody", True)
    with pytest.raises(assign.AssignError, match="did not assign"):
        assign.set_assignee(client, conn, "o/r", 5, "outsider", True)
    assert stored()["assignees"] == ["A"]
