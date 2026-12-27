"""Compare synthetic reference and observed rows. Never log field values."""

from collections.abc import Iterable


def compare(expected: Iterable[dict], observed: Iterable[dict]) -> dict:
    reference = {}
    for row in expected:
        if row["id"] in reference:
            raise ValueError("duplicate reference identity")
        reference[row["id"]] = row

    seen, duplicates = set(), set()
    missing = object()
    changed = {}
    for row in observed:
        key = row["id"]
        if key in seen:
            duplicates.add(key)
        seen.add(key)
        if key in reference:
            want = reference[key]
            fields = {
                f for f in want.keys() | row.keys() if row.get(f, missing) != want.get(f, missing)
            }
            if fields:
                changed[key] = sorted(fields | set(changed.get(key, [])))
    return dict(
        missing=sorted(reference.keys() - seen),
        duplicates=sorted(duplicates),
        unexpected=sorted(seen - reference.keys()),
        changed=changed,
    )


def check_release(service, topic, day, expected, alerts):
    """Compare only published effects with an independent, local reference."""
    from collections import Counter

    actual = (row for page in service.publisher.pages(topic, day) for row in page)
    differences = compare(expected, actual)
    with service.db.tx() as tx:
        release = tx.get("SELECT batch FROM published WHERE topic=? AND day=?", (topic, day))
        observed = Counter(
            (r["rule"], r["ioc"])
            for r in tx.all("SELECT rule,ioc FROM outbox WHERE batch=?", (release["batch"],))
        )
    reference = Counter(alerts)
    return dict(
        batch=release["batch"],
        records=differences,
        missing_alerts=sorted((reference - observed).elements()),
        unexpected_alerts=sorted((observed - reference).elements()),
        matches=not any(differences.values()) and reference == observed,
    )
