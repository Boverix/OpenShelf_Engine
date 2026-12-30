"""Operations shared by every interface (CLI, REST API and later ones)."""

from . import database, engine, jobs, resources
from .catalog import registry
from .errors import NotFoundError, OpenShelfError


def status(conn, config):
    def count(table, where="TRUE"):
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]

    gb = resources.GB
    free = resources.free_bytes(config.db_path.parent)
    return {
        "documents": count("documents"),
        "source_records": count("source_records"),
        "files": count("files"),
        "pending_duplicates": count("duplicate_candidates", "status = 'pending'"),
        "database_gb": round(database.size_bytes(conn) / gb, 3),
        "max_database_gb": config.get("storage", "max_database_gb"),
        "archives_gb": round(resources.directory_bytes(config.path("storage", "archive_dir")) / gb, 3),
        "max_archives_gb": config.get("storage", "max_archives_gb"),
        "documents_dir_gb": round(resources.directory_bytes(config.path("storage", "document_dir")) / gb, 3),
        "free_disk_gb": round(free / gb, 1),
        "reserve_gb": config.get("storage", "reserve_gb"),
        "below_reserve": free < config.get("storage", "reserve_gb") * gb,
        "active_jobs": [j for j in jobs.list_jobs(conn, 100) if j["status"] not in jobs.FINISHED],
    }


def prepare_import(conn, source_id, dataset_id=None):
    """Create (or find) the jobs that 'import SOURCE' means, oldest dataset first."""
    if dataset_id:
        chosen = [registry.get_dataset(conn, dataset_id)]
        if chosen[0]["source_id"] != source_id:
            raise OpenShelfError(f"dataset {dataset_id} does not belong to {source_id}")
    else:
        if not conn.execute("SELECT 1 FROM sources WHERE id = ?", (source_id,)).fetchone():
            raise NotFoundError(f"unknown source {source_id!r}")
        chosen = [d for d in registry.datasets(conn, source_id) if d["path"] and d["status"] in
                  (registry.DOWNLOADED, registry.VERIFIED, registry.PARTIAL)]
    if not chosen:
        raise OpenShelfError(f"nothing to import for {source_id!r}; register a file first, "
                             "or name a dataset to import it again")
    return [engine.create_import(conn, d["id"]) for d in chosen]
