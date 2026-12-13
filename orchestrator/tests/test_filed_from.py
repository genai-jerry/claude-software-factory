"""Issues a run files are linked back to the run's issue (filed_from.py)."""

from __future__ import annotations

import datetime as dt

from factory_orchestrator.filed_from import link_filed_issues, names_issue

START = dt.datetime(2026, 12, 11, 14, 0, tzinfo=dt.UTC)
BOT = {"login": "genai-people-swfactory-console[bot]", "type": "Bot"}
PERSON = {"login": "genai-jerry", "type": "User"}


def _issue(n, body, *, user=BOT, minutes=12, **extra):
    at = (START + dt.timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
    return {"number": n, "body": body, "user": user, "created_at": at, **extra}


class Port:
    def __init__(self, issues):
        self.issues = issues
        self.bodies: dict[int, str] = {}

    def list_issues_since(self, since):
        assert since == START.isoformat()
        return self.issues

    def update_issue_body(self, n, body):
        self.bodies[n] = body


def test_an_issue_the_run_filed_gets_a_filed_from_line():
    port = Port([_issue(1546, "Two tests fail.\n\nFound by QA on the test data loader task (#1491, PR #1545).\n"
                              "\n<!-- factory-agent -->")])
    assert link_filed_issues(port, repo_full="genai-jerry/beacon-api", issue=1491, since=START) == [1546]
    assert port.bodies[1546].endswith("<!-- factory-agent -->\n\nFiled from genai-jerry/beacon-api#1491\n")


def test_only_new_bot_issues_that_name_the_run_and_lack_a_link_are_touched():
    port = Port([
        _issue(1, "Found on #1491"),                                   # linked
        _issue(2, "Found on #1491", user=PERSON),                       # a person opened it
        _issue(3, "Found on #1491", minutes=-5),                        # before the run
        _issue(4, "Found on #1490"),                                    # another run's issue
        _issue(5, "Found on #14910"),                                   # not the same number
        _issue(6, "Found on #1491\n\nFiled from #1480"),                # already linked
        _issue(7, "Fixes #1491", pull_request={"url": "x"}),            # a PR, not an issue
        _issue(1491, "the run's own issue #1491"),
        _issue(8, "See https://github.com/genai-jerry/beacon-api/issues/1491"),  # linked by URL
    ])
    assert link_filed_issues(port, repo_full="genai-jerry/beacon-api", issue=1491, since=START) == [1, 8]


def test_names_issue_reads_short_long_and_url_forms():
    repo = "genai-jerry/beacon-api"
    assert names_issue("on genai-jerry/beacon-api#7.", repo, 7)
    assert not names_issue("on genai-jerry/beacon-web#7.", repo, 7)
    assert not names_issue("issue#7x and a#7", repo, 7)


def test_a_port_without_the_calls_or_a_github_error_links_nothing():
    assert link_filed_issues(object(), repo_full="o/r", issue=1, since=START) == []

    class Broken(Port):
        def list_issues_since(self, since):
            raise RuntimeError("502")

    assert link_filed_issues(Broken([]), repo_full="o/r", issue=1, since=START) == []
