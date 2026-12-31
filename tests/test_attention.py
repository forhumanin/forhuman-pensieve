"""Which projects need attention, with invented projects."""
import sys
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pensieve"))
import attention

TODAY = date(2026, 12, 31)
NOW = datetime(2026, 12, 31, 12).timestamp()


def project(id="p", **more):
    return dict(dict(id=id, name=id, url="u", status="In Progress", type="started", health=None, target=None), **more)


def issue(type="unstarted", project="p", **more):
    return dict(dict(id="i", key="T-1", type=type, due=None, updated="2026-12-31T00:00:00Z", project=project, milestone="m"), **more)


def milestone(**more):
    return dict(dict(id="m", name="First", target="2027-03-01", order=1, status="next", project="p"), **more)


class Attention(unittest.TestCase):
    def look(self, projects=None, issues=(), milestones=(), effort=None):
        return attention.report(dict(projects=projects or [project()], issues=list(issues), milestones=list(milestones)), effort or {}, TODAY)

    def why(self, *args, **more):
        return [(r["level"], r["kind"], r.get("days")) for r in self.look(*args, **more)["projects"][0]["reasons"]]

    def test_a_healthy_project_has_no_reasons(self):
        p = self.look(issues=[issue("completed"), issue()], milestones=[milestone()])["projects"][0]
        self.assertEqual((p["reasons"], p["level"], p["done"], p["issues"]), ([], None, 1, 2))
        self.assertEqual((p["next"]["name"], p["next"]["done"], p["next"]["issues"]), ("First", 1, 2))

    def test_what_is_missing_is_said(self):
        self.assertEqual(self.why(), [("plan", "no issues", None), ("plan", "no milestone", None)])
        self.assertEqual(self.why(issues=[issue("completed")], milestones=[milestone(status="done")]), [("plan", "all done", None)])
        self.assertEqual(self.why(issues=[issue()], milestones=[milestone(status="done")]), [("plan", "no next milestone", None)])
        self.assertEqual(self.why(issues=[issue(milestone=None)], milestones=[milestone()]), [("plan", "empty milestone", None)])
        self.assertEqual(self.why(issues=[issue()], milestones=[milestone(target=None)]), [("plan", "no date", None)])

    def test_cancelled_issues_do_not_count(self):
        self.assertEqual(self.why(issues=[issue("canceled"), issue("duplicate")], milestones=[milestone()]), [("plan", "no issues", None)])

    def test_dates(self):
        ok = [milestone()]
        self.assertEqual(self.why([project(target="2026-12-24")], [issue()], ok), [("late", "deadline", 7)])
        self.assertEqual(self.why([project(target="2026-12-31")], [issue()], ok), [("soon", "deadline", 0)])
        self.assertEqual(self.why([project(target="2027-01-07")], [issue()], ok), [("soon", "deadline", 7)])
        self.assertEqual(self.why([project(target="2027-01-08")], [issue()], ok), [])
        self.assertEqual(self.why(issues=[issue()], milestones=[milestone(target="2026-12-30")]), [("late", "milestone", 1)])
        self.assertEqual(self.why(issues=[issue()], milestones=[milestone(target="2027-01-01")]), [("soon", "milestone", 1)])
        late = [issue(due="2026-12-29", key="T-2"), issue(due="2026-12-20"), issue("completed", due="2026-12-01"), issue(due="2026-12-31")]
        self.assertEqual(self.why(issues=late, milestones=ok), [("late", "issues", 11)])
        self.assertEqual(self.look(issues=late, milestones=ok)["projects"][0]["reasons"][0]["count"], 2)

    def test_quiet_only_when_started_and_nobody_worked_on_it(self):
        old = [issue(updated="2026-12-01T12:00:00Z")]
        self.assertEqual(self.why(issues=old, milestones=[milestone()]), [("soon", "quiet", 30)])
        self.assertEqual(self.why([project(type="backlog")], old, [milestone()]), [])
        self.assertEqual(self.why(issues=old, milestones=[milestone()], effort=dict(p=dict(seconds=0, agent=9, last=NOW - 86400))), [])

    def test_order_and_what_is_left_out(self):
        got = self.look([project("done", type="completed"), project("later", type="backlog"), project("missing"), project("late", target="2026-12-01"),
                         project("risk", health="atRisk")], [issue(project=None), issue("completed", project=None)])
        self.assertEqual([p["id"] for p in got["projects"]], ["late", "risk", "missing", "later"])
        self.assertEqual(got["homeless"], 1)

    def test_more_reasons_and_more_hours_come_first(self):
        got = self.look([project("a", target="2026-12-01"), project("b", target="2026-12-30"), project("c"), project("d")], [issue(project="b", due="2026-12-30")],
                        effort=dict(a=dict(seconds=9, agent=0, last=NOW), c=dict(seconds=1, agent=99, last=NOW), d=dict(seconds=2, agent=0, last=NOW)))
        self.assertEqual([p["id"] for p in got["projects"]], ["b", "a", "d", "c"])

    def test_no_projects_and_a_copy_without_milestones(self):
        self.assertEqual(attention.report(dict(projects=[], issues=[]), {}, TODAY), dict(day="2026-12-31", projects=[], homeless=0, milestones=False))


if __name__ == "__main__":
    unittest.main()
