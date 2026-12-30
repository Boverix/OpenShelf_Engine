"""Plain-text rendering of job progress."""


def duration(seconds):
    seconds = int(seconds or 0)
    return f"{seconds // 3600:02}:{seconds % 3600 // 60:02}:{seconds % 60:02}"


def percentage(job):
    if not job["total"]:
        return None
    return min(100.0, 100.0 * job["done"] / job["total"])


def line(job):
    """One-line form for live updates while a command runs."""
    percent = percentage(job)
    parts = [f"job {job['id']}", job["status"], job["stage"] or ""]
    if percent is not None:
        parts.append(f"{percent:.1f}%")
    if job["type"] == "import":
        parts.append(f"records {job['current_record']:,}")
        parts.append(f"new {job['imported']:,} upd {job['updated']:,} skip {job['skipped']:,} err {job['errors']:,}")
    if job["type"] == "fetch":
        if job["stage"] == "downloading":
            parts.append(f"{job['done'] / 1e6:,.1f} MB")
        if job["current_record"]:
            parts.append(f"records {job['current_record']:,}")
    if job["speed"]:
        parts.append(f"{job['speed']:,.0f} rec/s")
    if job["eta_seconds"] is not None:
        parts.append(f"left ~{duration(job['eta_seconds'])}")
    return " | ".join(p for p in parts if p)


def report(job, source=None, dataset=None):
    """Full multi-line form for 'jobs status'."""
    percent = percentage(job)
    rows = [
        ("Job", f"{job['id']} ({job['type']})"),
        ("Catalog", source),
        ("Dataset", dataset),
        ("Stage", job["stage"]),
        ("Progress", None if percent is None else f"{percent:.1f}% of " + ("input bytes" if job["type"] == "import" else "download")),
    ]
    if job["type"] == "import":
        rows += [
            ("Records", f"{job['current_record']:,} (total unknown until complete)"),
            ("Imported", f"{job['imported']:,}"),
            ("Updated", f"{job['updated']:,}"),
            ("Skipped", f"{job['skipped']:,}"),
            ("Errors", f"{job['errors']:,}"),
            ("Speed", f"{job['speed']:,.0f} records/s" if job["speed"] else None),
        ]
    rows += [
        ("Elapsed", duration(job["elapsed_seconds"])),
        ("Estimated left", duration(job["eta_seconds"]) if job["eta_seconds"] is not None else None),
        ("Started", job["started_at"]),
        ("Last update", job["updated_at"]),
        ("Status", job["status"]),
        ("Message", job["message"]),
    ]
    return "\n".join(f"{label + ':':<16}{value}" for label, value in rows if value)
