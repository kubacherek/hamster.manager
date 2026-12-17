"""Lokalna baza danych SQLite do indeksowania, importu i przeszukiwania kolekcji na chomikuj.pl."""

import csv
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import sqlite3

from .client import normalize_path
from .web_api import parse_chomik_date, parse_chomik_size_bytes


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def format_size(num_bytes):
    val = float(num_bytes or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{int(val)} B" if unit == "B" else f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{num_bytes} B"


def _parse_any_size(raw_val):
    if raw_val is None or raw_val == "":
        return 0
    if isinstance(raw_val, (int, float)):
        return int(raw_val)
    text = str(raw_val).strip()
    if text.isdigit():
        return int(text)
    return parse_chomik_size_bytes(text)


class ChomikDatabase:
    """Baza danych SQLite przechowujaca indeks folderow i plikow z konta chomikuj.pl."""

    def __init__(self, db_path="chomik_index.db"):
        self.db_path = db_path
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self):
        self.conn.close()

    def _init_schema(self):
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS folders (
                folder_id TEXT PRIMARY KEY,
                parent_id TEXT NOT NULL,
                name TEXT NOT NULL,
                full_path TEXT NOT NULL,
                has_password INTEGER NOT NULL DEFAULT 0,
                files_count INTEGER NOT NULL DEFAULT 0,
                scanned_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS files (
                file_id TEXT PRIMARY KEY,
                folder_id TEXT NOT NULL,
                full_path TEXT NOT NULL,
                name TEXT NOT NULL,
                base_name TEXT NOT NULL,
                extension TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                uploaded_at TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                scanned_at TEXT NOT NULL,
                raw_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS sync_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                root_path TEXT NOT NULL,
                folders_count INTEGER NOT NULL,
                files_count INTEGER NOT NULL,
                total_bytes INTEGER NOT NULL,
                synced_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_folders_parent ON folders(parent_id);
            CREATE INDEX IF NOT EXISTS idx_folders_path ON folders(full_path);
            CREATE INDEX IF NOT EXISTS idx_files_folder ON files(folder_id);
            CREATE INDEX IF NOT EXISTS idx_files_ext ON files(extension);
            CREATE INDEX IF NOT EXISTS idx_files_name ON files(name);
            CREATE INDEX IF NOT EXISTS idx_files_size ON files(size_bytes);
            """
        )
        self.conn.commit()

    def sync_from_client(
        self,
        client,
        start_folder_id="0",
        start_path="/",
        full_replace=True,
        include_web_meta=True,
        progress_callback=None,
    ):
        """Skanuje konto/poddrzewo przez API i zapisuje pelny indeks do SQLite."""
        now = _now_iso()
        norm_start = normalize_path(start_path)
        cur = self.conn.cursor()

        if full_replace and norm_start == "/":
            cur.execute("DELETE FROM files")
            cur.execute("DELETE FROM folders")
        elif full_replace:
            prefix = norm_start.rstrip("/") + "/%"
            cur.execute("DELETE FROM files WHERE full_path = ? OR full_path LIKE ?", (norm_start, prefix))
            cur.execute("DELETE FROM folders WHERE full_path = ? OR full_path LIKE ?", (norm_start, prefix))

        folders_count = 0
        files_count = 0
        total_bytes = 0

        if norm_start == "/":
            cur.execute(
                """
                INSERT OR REPLACE INTO folders (folder_id, parent_id, name, full_path, has_password, files_count, scanned_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("0", "", "/", "/", 0, 0, now),
            )

        for fpath, fid, listing in client.walk(
            start_folder_id=start_folder_id,
            start_path=norm_start,
            use_cache=False,
            include_web_meta=include_web_meta,
        ):
            folders_count += 1
            if progress_callback:
                progress_callback(fpath, fid, len(listing.files), folders_count, files_count)

            for sub in listing.folders:
                sub_path = f"{fpath.rstrip('/')}/{sub.name}" if fpath != "/" else f"/{sub.name}"
                cur.execute(
                    """
                    INSERT OR REPLACE INTO folders
                        (folder_id, parent_id, name, full_path, has_password, files_count, scanned_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sub.folder_id,
                        fid,
                        sub.name,
                        sub_path,
                        1 if sub.has_password else 0,
                        sub.files_count,
                        now,
                    ),
                )

            cur.execute(
                "UPDATE folders SET files_count = ?, scanned_at = ? WHERE folder_id = ?",
                (len(listing.files), now, fid),
            )

            for item in listing.files:
                file_path = f"{fpath.rstrip('/')}/{item.name}" if fpath != "/" else f"/{item.name}"
                cur.execute(
                    """
                    INSERT OR REPLACE INTO files
                        (file_id, folder_id, full_path, name, base_name, extension,
                         size_bytes, uploaded_at, description, scanned_at, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.file_id,
                        fid,
                        file_path,
                        item.name,
                        item.base_name,
                        item.extension.lower(),
                        item.size_bytes,
                        item.date,
                        item.description,
                        now,
                        json.dumps(item.raw, ensure_ascii=False),
                    ),
                )
                files_count += 1
                total_bytes += item.size_bytes

        cur.execute(
            """
            INSERT INTO sync_history (root_path, folders_count, files_count, total_bytes, synced_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (norm_start, folders_count, files_count, total_bytes, now),
        )
        self.conn.commit()
        return {
            "root_path": norm_start,
            "folders_count": folders_count,
            "files_count": files_count,
            "total_bytes": total_bytes,
            "synced_at": now,
        }

    def import_file_list(self, input_path, replace_existing=False):
        """Importuje liste plikow z CSV, JSON lub TXT do bazy SQLite."""
        ext = os.path.splitext(input_path)[1].lower()
        now = _now_iso()
        records = []
        folders_records = []

        if ext == ".json":
            with open(input_path, "r", encoding="utf-8-sig") as handle:
                payload = json.load(handle)
            if isinstance(payload, dict):
                folders_records = payload.get("folders") or []
                records = payload.get("files") or []
            elif isinstance(payload, list):
                records = payload
        elif ext == ".csv":
            with open(input_path, "r", encoding="utf-8-sig", newline="") as handle:
                sample = handle.read(4096)
                handle.seek(0)
                delim = ";" if sample.count(";") >= sample.count(",") else ","
                reader = csv.DictReader(handle, delimiter=delim)
                for row in reader:
                    records.append({k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k})
        else:
            # TXT: jedna sciezka w linii albo format "sciezka ; rozmiar ; data" / "sciezka | rozmiar | data"
            with open(input_path, "r", encoding="utf-8-sig") as handle:
                for line in handle:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = re.split(r"\s*[;\t|]\s*", line)
                    rec = {"full_path": parts[0]}
                    if len(parts) >= 2 and parts[1]:
                        rec["size_bytes"] = _parse_any_size(parts[1])
                    if len(parts) >= 3 and parts[2]:
                        rec["uploaded_at"] = parse_chomik_date(parts[2])
                    records.append(rec)

        cur = self.conn.cursor()
        if replace_existing:
            cur.execute("DELETE FROM files")
            cur.execute("DELETE FROM folders")

        imported_folders = 0
        for f in folders_records:
            fid = str(f.get("folder_id") or f.get("id") or "")
            fpath = normalize_path(f.get("full_path") or f.get("path") or "/")
            fname = f.get("name") or (os.path.basename(fpath.rstrip("/")) or "/")
            if not fid:
                fid = "imp_" + hashlib.md5(fpath.encode("utf-8")).hexdigest()[:12]
            cur.execute(
                """
                INSERT OR REPLACE INTO folders (folder_id, parent_id, name, full_path, has_password, files_count, scanned_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fid,
                    str(f.get("parent_id") or ""),
                    fname,
                    fpath,
                    int(f.get("has_password") or 0),
                    int(f.get("files_count") or 0),
                    str(f.get("scanned_at") or now),
                ),
            )
            imported_folders += 1

        imported_files = 0
        total_bytes = 0
        seen_folder_paths = {}

        for rec in records:
            full_path = normalize_path(rec.get("full_path") or rec.get("path") or rec.get("name") or "")
            name = str(rec.get("name") or os.path.basename(full_path) or "").strip()
            if not name:
                continue
            if full_path == "/":
                full_path = "/" + name

            folder_path = normalize_path(os.path.dirname(full_path) or "/")
            folder_id = str(rec.get("folder_id") or "").strip()
            if not folder_id:
                if folder_path in seen_folder_paths:
                    folder_id = seen_folder_paths[folder_path]
                else:
                    row_f = cur.execute("SELECT folder_id FROM folders WHERE full_path = ?", (folder_path,)).fetchone()
                    if row_f:
                        folder_id = row_f["folder_id"]
                    else:
                        folder_id = "0" if folder_path == "/" else "imp_" + hashlib.md5(folder_path.encode("utf-8")).hexdigest()[:12]
                        cur.execute(
                            """
                            INSERT OR IGNORE INTO folders (folder_id, parent_id, name, full_path, has_password, files_count, scanned_at)
                            VALUES (?, ?, ?, ?, 0, 0, ?)
                            """,
                            (folder_id, "", os.path.basename(folder_path) or "/", folder_path, now),
                        )
                        imported_folders += 1
                    seen_folder_paths[folder_path] = folder_id

            base_name, raw_ext = os.path.splitext(name)
            ext_val = str(rec.get("extension") or raw_ext.lstrip(".")).lower().lstrip(".")
            size_val = _parse_any_size(rec.get("size_bytes") if rec.get("size_bytes") is not None else rec.get("size"))
            uploaded_at = parse_chomik_date(rec.get("uploaded_at") or rec.get("date") or "")
            file_id = str(rec.get("file_id") or rec.get("id") or "").strip()
            if not file_id:
                file_id = "imp_" + hashlib.md5(f"{full_path}|{size_val}".encode("utf-8")).hexdigest()[:14]

            cur.execute(
                """
                INSERT OR REPLACE INTO files
                    (file_id, folder_id, full_path, name, base_name, extension,
                     size_bytes, uploaded_at, description, scanned_at, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    folder_id,
                    full_path,
                    name,
                    str(rec.get("base_name") or base_name),
                    ext_val,
                    size_val,
                    uploaded_at,
                    str(rec.get("description") or ""),
                    now,
                    json.dumps(rec, ensure_ascii=False),
                ),
            )
            imported_files += 1
            total_bytes += size_val

        cur.execute(
            """
            INSERT INTO sync_history (root_path, folders_count, files_count, total_bytes, synced_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (f"IMPORT:{os.path.basename(input_path)}", imported_folders, imported_files, total_bytes, now),
        )
        self.conn.commit()
        return {
            "source": input_path,
            "folders_count": imported_folders,
            "files_count": imported_files,
            "total_bytes": total_bytes,
        }

    def search(
        self,
        query=None,
        extension=None,
        folder_prefix=None,
        min_size=None,
        max_size=None,
        limit=500,
    ):
        """Przeszukuje lokalna baze plikow."""
        clauses = []
        params = []
        if query:
            clauses.append("(LOWER(name) LIKE ? OR LOWER(full_path) LIKE ?)")
            like = f"%{query.lower()}%"
            params.extend([like, like])
        if extension:
            ext = extension.lower().lstrip(".")
            clauses.append("LOWER(extension) = ?")
            params.append(ext)
        if folder_prefix:
            pref = normalize_path(folder_prefix).rstrip("/")
            if pref:
                clauses.append("(full_path = ? OR full_path LIKE ?)")
                params.extend([pref, pref + "/%"])
        if min_size is not None:
            clauses.append("size_bytes >= ?")
            params.append(int(min_size))
        if max_size is not None:
            clauses.append("size_bytes <= ?")
            params.append(int(max_size))

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"""
            SELECT file_id, folder_id, full_path, name, base_name, extension,
                   size_bytes, uploaded_at, description
            FROM files
            {where}
            ORDER BY full_path ASC
            LIMIT ?
        """
        params.append(int(limit))
        rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def find_duplicates(self, by="name_size"):
        """Znajduje duplikaty w bazie danych (po nazwie+rozmiarze lub po samej nazwie)."""
        cur = self.conn.cursor()
        if by == "name":
            group_sql = """
                SELECT LOWER(name) AS grp_key, COUNT(*) AS cnt
                FROM files
                GROUP BY LOWER(name)
                HAVING COUNT(*) > 1
                ORDER BY cnt DESC
            """
            fetch_sql = "SELECT * FROM files WHERE LOWER(name) = ? ORDER BY full_path ASC"
        else:
            group_sql = """
                SELECT LOWER(name) || '|' || size_bytes AS grp_key,
                       LOWER(name) AS fname,
                       size_bytes AS fsize,
                       COUNT(*) AS cnt
                FROM files
                GROUP BY LOWER(name), size_bytes
                HAVING COUNT(*) > 1
                ORDER BY (size_bytes * (COUNT(*) - 1)) DESC
            """
            fetch_sql = "SELECT * FROM files WHERE LOWER(name) = ? AND size_bytes = ? ORDER BY full_path ASC"

        groups = []
        for row in cur.execute(group_sql).fetchall():
            if by == "name":
                items = [dict(r) for r in cur.execute(fetch_sql, (row["grp_key"],)).fetchall()]
            else:
                items = [dict(r) for r in cur.execute(fetch_sql, (row["fname"], row["fsize"])).fetchall()]
            if len(items) > 1:
                wasted = sum(x["size_bytes"] for x in items[1:])
                groups.append(
                    {
                        "name": items[0]["name"],
                        "size_bytes": items[0]["size_bytes"],
                        "count": len(items),
                        "wasted_bytes": wasted,
                        "items": items,
                    }
                )
        return groups

    def get_stats(self):
        """Zwraca statystyki calej zindeksowanej kolekcji."""
        cur = self.conn.cursor()
        totals = cur.execute(
            "SELECT COUNT(*) AS files_count, COALESCE(SUM(size_bytes), 0) AS total_bytes FROM files"
        ).fetchone()
        folders_total = cur.execute("SELECT COUNT(*) AS cnt FROM folders").fetchone()["cnt"]
        by_ext = [
            dict(r)
            for r in cur.execute(
                """
                SELECT COALESCE(NULLIF(extension, ''), '(brak)') AS ext,
                       COUNT(*) AS files_count,
                       COALESCE(SUM(size_bytes), 0) AS total_bytes
                FROM files
                GROUP BY ext
                ORDER BY total_bytes DESC
                LIMIT 25
                """
            ).fetchall()
        ]
        largest_folders = [
            dict(r)
            for r in cur.execute(
                """
                SELECT f.folder_id,
                       COALESCE(d.full_path, '(folder ' || f.folder_id || ')') AS folder_path,
                       COUNT(*) AS files_count,
                       COALESCE(SUM(f.size_bytes), 0) AS total_bytes
                FROM files f
                LEFT JOIN folders d ON d.folder_id = f.folder_id
                GROUP BY f.folder_id
                ORDER BY total_bytes DESC
                LIMIT 20
                """
            ).fetchall()
        ]
        last_sync = cur.execute(
            "SELECT * FROM sync_history ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return {
            "folders_count": folders_total,
            "files_count": totals["files_count"],
            "total_bytes": totals["total_bytes"],
            "by_extension": by_ext,
            "largest_folders": largest_folders,
            "last_sync": dict(last_sync) if last_sync else None,
        }

    def export_csv(self, output_path):
        rows = self.conn.execute(
            """
            SELECT file_id, folder_id, full_path, name, extension, size_bytes, uploaded_at, description
            FROM files
            ORDER BY full_path ASC
            """
        ).fetchall()
        with open(output_path, "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle, delimiter=";")
            writer.writerow(["file_id", "folder_id", "full_path", "name", "extension", "size_bytes", "uploaded_at", "description"])
            for r in rows:
                writer.writerow([r["file_id"], r["folder_id"], r["full_path"], r["name"], r["extension"], r["size_bytes"], r["uploaded_at"], r["description"]])
        return len(rows)

    def export_json(self, output_path):
        folders = [dict(r) for r in self.conn.execute("SELECT * FROM folders ORDER BY full_path ASC").fetchall()]
        files = [
            dict(r)
            for r in self.conn.execute(
                "SELECT file_id, folder_id, full_path, name, base_name, extension, size_bytes, uploaded_at, description, scanned_at FROM files ORDER BY full_path ASC"
            ).fetchall()
        ]
        payload = {
            "exported_at": _now_iso(),
            "stats": self.get_stats(),
            "folders": folders,
            "files": files,
        }
        with open(output_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
        return len(files)
