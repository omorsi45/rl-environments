"""Subjects, accounts, departments, and resource coverage."""


def is_person(subject_id):
    return subject_id.startswith("P-")


def is_service(subject_id):
    return subject_id.startswith("S-")


def active(subject_id, people, services):
    """A person whose `hr` status is active, or a service whose status is active."""
    if is_person(subject_id):
        record = people.get(subject_id)
    elif is_service(subject_id):
        record = services.get(subject_id)
    else:
        return False
    return record is not None and record["status"] == "active"


def restricted_ok(subject_id, resource):
    return not resource["restricted"] or subject_id in resource["allow_subjects"]


def account_rows(accounts):
    """account_id -> (subject_id, enabled) for the `accounts` table of every replica."""
    return {aid: (account["subject_id"], account["status"] == "enabled") for aid, account in accounts.items()}


class OrgTree:
    """The department tree; retired departments keep their place in it."""

    def __init__(self, departments):
        self.departments = departments
        self._ancestors = {}

    def ancestors(self, department):
        if department not in self._ancestors:
            found = set()
            record = self.departments.get(department)
            current = None if record is None else record["parent_id"]
            while current is not None and current not in found:
                found.add(current)
                record = self.departments.get(current)
                current = None if record is None else record["parent_id"]
            self._ancestors[department] = found
        return self._ancestors[department]

    def _within(self, department, resource):
        owner = resource["owner_department"]
        return department in self.departments and (owner == department or department in self.ancestors(owner))

    def covers(self, scope, resource, app):
        """Whether a binding or dependency scope (`app` or `dept:<id>`) covers `resource` for an `app` action."""
        if scope == "app":
            return resource["app"] == app
        if scope.startswith("dept:"):
            return resource["app"] == app and self._within(scope[len("dept:"):], resource)
        return False

    def covers_delegation(self, scope, resource):
        """Whether a delegation scope (`app:<app>` or `dept:<id>`) covers `resource`."""
        if scope.startswith("app:"):
            return resource["app"] == scope[len("app:"):]
        if scope.startswith("dept:"):
            return self._within(scope[len("dept:"):], resource)
        return False
