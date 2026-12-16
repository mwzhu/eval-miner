"""Made-up review comments and the labels a model would give them. Every sentence is invented."""

from __future__ import annotations

from typing import NamedTuple


class Entry(NamedTuple):
    unit: str
    body: str
    quote: str
    title: str
    trigger: str
    impact: str
    fix: str
    severity: str
    category: str
    drop: str | None = None
    """Set when the labelling model would drop this draft. The value is its reason."""
    weak: bool = False
    """Set when the verify gate would call the restated claim unsupported."""


def _defect(unit, body, quote, title, trigger, impact, fix, severity, category, weak=False):
    return Entry(unit, body, quote, title, trigger, impact, fix, severity, category, None, weak)


def _noise(unit, body, reason):
    return Entry(unit, body, "", "", "", "", "", "low", "correctness", reason)


BANK: tuple[Entry, ...] = (
    _defect("network/main.tf", "This security group opens port 22 to the whole internet, so every host in the subnet accepts SSH from anywhere.",
            "security group opens port 22 to the whole internet, so every host", "SSH open to the internet",
            "any host launched into this subnet", "attackers can reach SSH on every host", "restrict the ingress rule to the bastion range",
            "critical", "security_safety"),
    _defect("network/main.tf", "The NAT gateway sits in one zone only, so a single zone outage cuts outbound traffic for all private subnets.",
            "NAT gateway sits in one zone only, so a single zone outage", "Single-zone NAT gateway",
            "the zone hosting the gateway fails", "all private subnets lose outbound access", "add one gateway per zone",
            "high", "correctness"),
    _defect("storage/bucket.tf", "Versioning is turned off on the backup bucket, so an overwrite or delete of a backup object cannot be undone.",
            "Versioning is turned off on the backup bucket, so an overwrite", "Backup bucket has no versioning",
            "a job overwrites or deletes a backup object", "the previous backup is lost for good", "enable versioning on the bucket",
            "high", "correctness"),
    _defect("storage/bucket.tf", "The bucket policy grants read to every principal, so anyone with the URL can download customer exports.",
            "bucket policy grants read to every principal, so anyone with the URL", "Bucket readable by everyone",
            "anyone requests an object URL", "customer exports are exposed publicly", "limit the policy to the export role",
            "critical", "security_safety"),
    _defect("db/postgres.tf", "The password is passed as a plain argument here, so it lands in the state file in clear text.",
            "password is passed as a plain argument here, so it lands in the state", "Database password stored in state",
            "any apply of this module", "the password is readable by anyone with state access", "use a write-only argument fed by an ephemeral value",
            "high", "security_safety"),
    _defect("db/postgres.tf", "Changing the storage tier in place forces a replacement, so this apply would destroy the primary database.",
            "Changing the storage tier in place forces a replacement, so this apply", "Tier change replaces the database",
            "applying this change to an existing server", "the primary database is destroyed and recreated empty", "migrate with a replica and a moved block",
            "critical", "correctness"),
    _defect("k8s/deploy.yaml", "The readiness probe hits the liveness path, so a pod that cannot reach the database still receives traffic.",
            "readiness probe hits the liveness path, so a pod that cannot reach", "Readiness probe checks the wrong path",
            "the database is unreachable from a pod", "requests are routed to pods that fail them", "point readiness at the dependency check path",
            "medium", "correctness"),
    _defect("k8s/deploy.yaml", "There is no memory limit on this container, so one leak can evict every other pod on the node.",
            "no memory limit on this container, so one leak can evict every other", "Container has no memory limit",
            "the process leaks memory under load", "neighbouring pods are evicted", "set a memory limit and request",
            "medium", "correctness"),
    _defect("k8s/ingress.yaml", "The ingress rule matches every host, so the admin path is served on the public hostname as well.",
            "ingress rule matches every host, so the admin path is served", "Admin path served on public host",
            "a request for the admin path on the public hostname", "the admin interface is reachable from the internet", "pin the rule to the internal hostname",
            "high", "security_safety"),
    _defect("ci/deploy.sh", "The script keeps going after a failed migration because errexit is not set, so the new image ships against the old schema.",
            "script keeps going after a failed migration because errexit is not set", "Deploy continues after failed migration",
            "a migration step exits non-zero", "the new release runs against an old schema", "set errexit and stop on the first failure",
            "high", "correctness"),
    _defect("ci/deploy.sh", "The rollback step reads the tag from a file that this run just overwrote, so rollback redeploys the broken build.",
            "rollback step reads the tag from a file that this run just overwrote", "Rollback redeploys the broken build",
            "a deploy fails and rollback runs", "the broken build is deployed again", "capture the previous tag before writing the new one",
            "high", "correctness"),
    _defect("iam/roles.tf", "This role assignment is scoped to the whole subscription, so the build agent can delete resources in every environment.",
            "role assignment is scoped to the whole subscription, so the build agent", "Build agent role scoped too wide",
            "the build agent credentials are used or leaked", "resources in every environment can be deleted", "scope the assignment to the one resource group",
            "high", "security_safety"),
    _defect("iam/roles.tf", "The trust policy has no condition on the repository, so any workflow in the organisation can assume this role.",
            "trust policy has no condition on the repository, so any workflow", "Role trust not limited to one repository",
            "a workflow in another repository requests a token", "that workflow gains this role's access", "add a subject condition for the repository",
            "high", "security_safety"),
    _defect("monitor/alerts.tf", "The alert query compares a cumulative counter against zero, so it fires once and then never recovers.",
            "alert query compares a cumulative counter against zero, so it fires once", "Alert latches on a cumulative counter",
            "the first error is ever recorded", "the alert stays firing for good and is ignored", "alert on the rate of change of the counter",
            "medium", "correctness"),
    _defect("monitor/alerts.tf", "The monitor groups by a tag this metric does not carry, so it evaluates no series at all.",
            "monitor groups by a tag this metric does not carry, so it evaluates", "Monitor evaluates no series",
            "the monitor is created", "no alert can ever fire from it", "group by a tag the metric reports",
            "medium", "correctness"),
    _defect("app/config.py", "The timeout is read as a string and compared with a number, so the retry branch can never be taken.",
            "timeout is read as a string and compared with a number, so the retry", "Timeout compared as a string",
            "any request that should time out", "the request hangs and no retry happens", "parse the value as a number at load time",
            "medium", "correctness"),
    _defect("app/config.py", "The feature flag defaults to on when the variable is missing, so new environments start with the unfinished flow.",
            "feature flag defaults to on when the variable is missing, so new environments", "Flag defaults to on",
            "an environment without the variable set", "users see the unfinished flow", "default the flag to off",
            "low", "correctness", weak=True),
    _defect("dns/records.tf", "The record points at the old load balancer, so traffic goes to a target that this change deletes.",
            "record points at the old load balancer, so traffic goes to a target", "Record points at a deleted target",
            "the apply removes the old load balancer", "the hostname stops resolving to a live target", "point the record at the new load balancer",
            "high", "correctness"),
    _defect("dns/records.tf", "The time to live is one day on a record we plan to cut over, so the old address is cached long after the switch.",
            "time to live is one day on a record we plan to cut over, so the old", "Long TTL before a cutover",
            "the record is switched during the migration", "clients keep the old address for up to a day", "lower the TTL ahead of the cutover",
            "low", "correctness"),
    _defect("queue/worker.tf", "The dead letter queue has the same retention as the main queue, so failed messages expire before anyone looks.",
            "dead letter queue has the same retention as the main queue, so failed", "Dead letters expire too soon",
            "a message fails over a weekend", "the failed message is gone before triage", "give the dead letter queue a longer retention",
            "low", "correctness"),
    _noise("network/main.tf", "Could we rename this variable to match the other modules? It reads oddly next to them.", "naming preference; claims no defect"),
    _noise("k8s/deploy.yaml", "Please add a test that covers this probe change before we merge it.", "request for automated tests only; claims no defect in the change"),
    _noise("db/postgres.tf", "Why did we pick this tier over the cheaper one? Curious about the reasoning.", "question that claims no defect"),
    _noise("ci/deploy.sh", "Nit: the comment above this block has a typo in the second line.", "wording nit; claims no defect"),
    _noise("iam/roles.tf", "I would have used a module here, though either way works for me.", "preference between valid options"),
    _noise("monitor/alerts.tf", "Looks good to me, thanks for cleaning this up.", "approving remark; claims no defect"),
)

BY_BODY = {entry.body: entry for entry in BANK}

REBUTTAL = "Rebuttal:"
"""An owner reply that starts with this makes the fake model drop the draft."""
