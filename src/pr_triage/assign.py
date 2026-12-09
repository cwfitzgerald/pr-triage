"""The change of the assignees of a PR. This is the one write of the tool to GitHub.

The user starts each change in the UI. Nothing else calls this module.
"""

import json
import sqlite3

from .github import Client

USER = "query($login: String!) { user(login: $login) { id } }"

# `{field}` is the name of the mutation.
MUTATION = """
mutation($pr: ID!, $user: ID!) {{
  {field}(input: {{assignableId: $pr, assigneeIds: [$user]}}) {{
    assignable {{ assignees(first: 20) {{ nodes {{ login }} }} }}
  }}
}}
"""


class AssignError(Exception):
    """A change that GitHub did not make. The text is for the user."""


def set_assignee(
    client: Client, conn: sqlite3.Connection, repo: str, number: int, login: str, assigned: bool
) -> None:
    """Assign `login` to the PR on GitHub, or remove it, and store the new assignees.

    Raises `AssignError` if GitHub has no such user or does not assign the user.
    """
    (pr_id,) = conn.execute(
        "SELECT node_id FROM prs WHERE repo = ? AND number = ?", (repo, number)
    ).fetchone()
    user = client.run(USER, login=login)["user"]
    if user is None:
        raise AssignError(f"GitHub has no user {login}")
    field = "addAssigneesToAssignable" if assigned else "removeAssigneesFromAssignable"
    data = client.run(MUTATION.format(field=field), pr=pr_id, user=user["id"])
    logins = [n["login"] for n in data[field]["assignable"]["assignees"]["nodes"]]
    with conn:
        conn.execute(
            "UPDATE prs SET facts = json_set(facts, '$.assignees', json(?))"
            " WHERE repo = ? AND number = ?",
            (json.dumps(logins), repo, number),
        )
    # GitHub drops, with no error, a user that it cannot assign to the PR.
    if assigned and login.lower() not in (name.lower() for name in logins):
        raise AssignError(f"GitHub did not assign {login}")
