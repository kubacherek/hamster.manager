"""Silnik porzadkowania, sortowania, masowego przenoszenia, kopiowania i czyszczenia duplikatow."""

from collections import defaultdict
import fnmatch
import os
import re

DEFAULT_CATEGORY_MAP = {
    "Dokumenty": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "txt", "rtf", "csv", "md"},
    "Ebooki": {"epub", "mobi", "azw3", "fb2", "djvu"},
    "Obrazy": {"jpg", "jpeg", "png", "gif", "bmp", "webp", "tiff", "svg", "heic", "raw", "psd"},
    "Wideo": {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "mpg", "mpeg"},
    "Muzyka": {"mp3", "flac", "wav", "aac", "ogg", "m4a", "wma", "opus"},
    "Archiwa": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso"},
    "Programy": {"exe", "msi", "apk", "dmg", "deb", "rpm", "bat", "sh", "py", "js"},
}

DEFAULT_SIZE_RANGES = [
    "0-50MB",
    "51-100MB",
    "101-200MB",
    "201-300MB",
    "301-400MB",
    "401-1000MB",
    "1000+MB",
]

_UNIT_MULT = {
    "B": 1,
    "KB": 1024,
    "MB": 1024 ** 2,
    "GB": 1024 ** 3,
    "TB": 1024 ** 4,
}


def _to_bytes(val_str, unit_str):
    num = float(val_str.replace(",", "."))
    unit = (unit_str or "MB").upper()
    return int(round(num * _UNIT_MULT.get(unit, 1024 ** 2)))


def parse_size_ranges(ranges_input):
    """Parsuje przedzialy rozmiaru np. ['0-50MB', '51-100MB', '401-1000MB', '1000+MB'].

    Obsluguje formaty:
    - '0-50MB', '51-100MB', '1GB-5GB'
    - '50MB_less', '<50MB'
    - '1000+MB', '>1GB'
    - opcjonalna wlasna nazwa folderu po '=': '0-50MB=Male'
    """
    if not ranges_input:
        items = list(DEFAULT_SIZE_RANGES)
    elif isinstance(ranges_input, str):
        items = [x.strip() for x in re.split(r"[\n,;]+", ranges_input) if x.strip()]
    else:
        items = [str(x).strip() for x in ranges_input if str(x).strip()]

    parsed = []
    for raw in items:
        if "=" in raw:
            spec, label = [x.strip() for x in raw.split("=", 1)]
        else:
            spec, label = raw, raw

        # Wzorzec: A-B[UNIT] lub A[UNIT]-B[UNIT]
        m_range = re.match(
            r"^(\d+(?:[.,]\d+)?)\s*(B|KB|MB|GB|TB)?\s*-\s*(\d+(?:[.,]\d+)?)\s*(B|KB|MB|GB|TB)$",
            spec,
            re.IGNORECASE,
        )
        if m_range:
            unit_hi = m_range.group(4).upper()
            unit_lo = (m_range.group(2) or unit_hi).upper()
            lo = _to_bytes(m_range.group(1), unit_lo)
            hi = _to_bytes(m_range.group(3), unit_hi)
            parsed.append({"label": label, "min_bytes": lo, "max_bytes": hi})
            continue

        # Wzorzec: 50MB_less lub <50MB
        m_less = re.match(r"^(?:<\s*(\d+(?:[.,]\d+)?)\s*(B|KB|MB|GB|TB)|(\d+(?:[.,]\d+)?)\s*(B|KB|MB|GB|TB)_less)$", spec, re.IGNORECASE)
        if m_less:
            num = m_less.group(1) or m_less.group(3)
            unit = m_less.group(2) or m_less.group(4)
            parsed.append({"label": label, "min_bytes": 0, "max_bytes": _to_bytes(num, unit)})
            continue

        # Wzorzec: 1000+MB lub >1GB
        m_plus = re.match(r"^(?:>\s*(\d+(?:[.,]\d+)?)\s*(B|KB|MB|GB|TB)|(\d+(?:[.,]\d+)?)\s*\+\s*(B|KB|MB|GB|TB)|(\d+(?:[.,]\d+)?)\s*(B|KB|MB|GB|TB)\+)$", spec, re.IGNORECASE)
        if m_plus:
            num = m_plus.group(1) or m_plus.group(3) or m_plus.group(5)
            unit = m_plus.group(2) or m_plus.group(4) or m_plus.group(6)
            parsed.append({"label": label, "min_bytes": _to_bytes(num, unit), "max_bytes": None})
            continue

        raise ValueError(f"Nieprawidlowy format przedzialu rozmiaru: '{raw}'. Przyklad: '0-50MB', '51-100MB', '1000+MB'.")

    # Sortuj rosnaco wg gornej granicy (None = nieskonczonosc na koncu)
    parsed.sort(key=lambda r: (r["max_bytes"] is None, r["max_bytes"] or 0, r["min_bytes"]))
    return parsed


def classify_size(size_bytes, parsed_ranges):
    """Przypisuje rozmiar pliku do pierwszego pasujacego przedzialu bez luk ułamkowych."""
    size = int(size_bytes or 0)
    prev_hi = -1
    for r in parsed_ranges:
        hi = r["max_bytes"]
        lo = r["min_bytes"]
        # Jesli poprzedni przedzial konczyl sie na 50MB, a kolejny zaczyna od 51MB,
        # plik 50.4MB nie powinien wypasc w luke - powinien wpasc do kolejnego przedzialu <= hi.
        effective_lo = lo if prev_hi < 0 else min(lo, prev_hi + 1)
        if hi is None:
            if size >= effective_lo:
                return r["label"]
        else:
            if effective_lo <= size <= hi:
                return r["label"]
            prev_hi = hi
    return "Pozostale_rozmiary"


def classify_extension(ext, category_map=None):
    clean = (ext or "").strip().lower().lstrip(".")
    mapping = category_map or DEFAULT_CATEGORY_MAP
    for category, exts in mapping.items():
        if clean in exts:
            return category
    return "Inne"


def extract_year(date_str):
    m = re.search(r"(19\d{2}|20\d{2})", str(date_str or ""))
    return m.group(1) if m else "Nieznana_data"


class ChomikOrganizer:
    """Narzedzie do automatycznego porzadkowania plikow na chomikuj.pl z podgladem dry-run."""

    def __init__(self, client, category_map=None):
        self.client = client
        self.category_map = category_map or DEFAULT_CATEGORY_MAP

    def plan_sort_folder(self, folder_id, mode="category", size_ranges=None):
        """Tworzy plan uporzadkowania plikow w podanym folderze bez wprowadzania zmian."""
        include_web = mode == "year"
        listing = self.client.list_folder(folder_id, use_cache=False, include_web_meta=include_web)
        existing_folders = {f.name.casefold(): f.folder_id for f in listing.folders}
        groups = defaultdict(list)

        parsed_ranges = parse_size_ranges(size_ranges) if mode == "size" else None

        for item in listing.files:
            ext = item.extension or os.path.splitext(item.name)[1].lstrip(".")
            if mode == "extension":
                target_name = ext.upper() if ext else "BEZ_ROZSZERZENIA"
            elif mode == "year":
                target_name = extract_year(item.date)
            elif mode == "size":
                target_name = classify_size(item.size_bytes, parsed_ranges)
            else:
                target_name = classify_extension(ext, self.category_map)
            groups[target_name].append(item)

        # Zachowaj kolejnosc zdefiniowanych przedzialow w trybie size
        if mode == "size" and parsed_ranges:
            order = [r["label"] for r in parsed_ranges] + ["Pozostale_rozmiary"]
            ordered_names = [n for n in order if n in groups] + [n for n in sorted(groups.keys()) if n not in order]
        else:
            ordered_names = sorted(groups.keys())

        plan = []
        total_files = 0
        total_bytes = 0
        for folder_name in ordered_names:
            items = groups[folder_name]
            grp_bytes = sum(x.size_bytes for x in items)
            total_files += len(items)
            total_bytes += grp_bytes
            plan.append(
                {
                    "target_folder_name": folder_name,
                    "existing_folder_id": existing_folders.get(folder_name.casefold()),
                    "files": items,
                    "count": len(items),
                    "total_bytes": grp_bytes,
                }
            )
        return {
            "plan": plan,
            "total_files": total_files,
            "total_bytes": total_bytes,
        }

    def sort_folder(self, folder_id, mode="category", size_ranges=None, dry_run=True, progress_callback=None):
        """Uporzadkowuje pliki w folderze do podfolderow wg kategorii, rozszerzenia, roku lub rozmiaru."""
        planned = self.plan_sort_folder(folder_id, mode=mode, size_ranges=size_ranges)
        plan = planned["plan"]
        if dry_run:
            return {
                "dry_run": True,
                "moved_files": 0,
                "total_files": planned["total_files"],
                "total_bytes": planned["total_bytes"],
                "plan": plan,
            }

        moved_total = 0
        for group in plan:
            target_id = group["existing_folder_id"]
            if not target_id:
                target_id = self.client.create_folder(group["target_folder_name"], parent_id=folder_id)
                if not target_id:
                    listing = self.client.list_folder(folder_id, use_cache=False, include_web_meta=False)
                    for sub in listing.folders:
                        if sub.name.casefold() == group["target_folder_name"].casefold():
                            target_id = sub.folder_id
                            break
            file_ids = [f.file_id for f in group["files"]]
            self.client.move_items(folder_id, target_id, file_ids=file_ids)
            moved_total += len(file_ids)
            if progress_callback:
                progress_callback(group["target_folder_name"], len(file_ids), moved_total, planned["total_files"])

        return {
            "dry_run": False,
            "moved_files": moved_total,
            "total_files": planned["total_files"],
            "total_bytes": planned["total_bytes"],
            "plan": plan,
        }

    @staticmethod
    def _matches(name, pattern, use_regex=False):
        if use_regex:
            return re.search(pattern, name, re.IGNORECASE) is not None
        return fnmatch.fnmatch(name.lower(), pattern.lower())

    def move_matching(
        self,
        source_folder_id,
        target_folder_id,
        pattern="*",
        use_regex=False,
        recursive=False,
        dry_run=True,
    ):
        """Przenosi pliki pasujace do wzorca (glob lub regex) do wskazanego folderu."""
        if str(source_folder_id) == str(target_folder_id):
            return {"dry_run": dry_run, "matched": [], "moved_count": 0}

        matched_by_folder = defaultdict(list)
        all_matched = []

        if recursive:
            for fpath, fid, listing in self.client.walk(start_folder_id=source_folder_id, use_cache=False, include_web_meta=False):
                if str(fid) == str(target_folder_id):
                    continue
                for f in listing.files:
                    if self._matches(f.name, pattern, use_regex=use_regex):
                        matched_by_folder[fid].append(f)
                        all_matched.append((fpath, f))
        else:
            listing = self.client.list_folder(source_folder_id, use_cache=False, include_web_meta=False)
            for f in listing.files:
                if self._matches(f.name, pattern, use_regex=use_regex):
                    matched_by_folder[str(source_folder_id)].append(f)
                    all_matched.append((listing.name or str(source_folder_id), f))

        if dry_run:
            return {"dry_run": True, "matched": all_matched, "moved_count": 0}

        moved = 0
        for src_id, files in matched_by_folder.items():
            self.client.move_items(src_id, target_folder_id, file_ids=[x.file_id for x in files])
            moved += len(files)

        return {"dry_run": False, "matched": all_matched, "moved_count": moved}

    def copy_matching(
        self,
        source_folder_id,
        target_folder_id,
        pattern="*",
        use_regex=False,
        dry_run=True,
        progress_callback=None,
    ):
        """Kopiuje pliki pasujace do wzorca pojedynczo do wybranego folderu docelowego."""
        listing = self.client.list_folder(source_folder_id, use_cache=False, include_web_meta=False)
        matched = [f for f in listing.files if self._matches(f.name, pattern, use_regex=use_regex)]

        if dry_run:
            return {"dry_run": True, "matched": matched, "copied_count": 0}

        copied = 0
        total = len(matched)
        for item in matched:
            self.client.copy_file(item.file_id, target_folder_id, source_folder_id=source_folder_id)
            copied += 1
            if progress_callback:
                progress_callback(copied, total, item.name)

        return {"dry_run": False, "matched": matched, "copied_count": copied}

    def batch_rename(
        self,
        folder_id,
        find_pattern,
        replace_with,
        use_regex=False,
        dry_run=True,
    ):
        """Masowa zmiana nazw plikow w folderze."""
        listing = self.client.list_folder(folder_id, use_cache=False, include_web_meta=False)
        changes = []
        for f in listing.files:
            base = f.base_name
            if use_regex:
                new_base = re.sub(find_pattern, replace_with, base)
            else:
                new_base = base.replace(find_pattern, replace_with)
            new_base = new_base.strip()
            if new_base and new_base != base:
                changes.append((f, base, new_base))

        if dry_run:
            return {"dry_run": True, "changes": changes, "renamed_count": 0}

        renamed = 0
        for f, _old, new_base in changes:
            self.client.rename_file(f.file_id, new_base, folder_id=folder_id, keep_extension=False)
            renamed += 1
        return {"dry_run": False, "changes": changes, "renamed_count": renamed}

    def cleanup_duplicates(
        self,
        db,
        strategy="keep_shortest_path",
        action="move",
        trash_path="/_Duplikaty",
        dry_run=True,
    ):
        """Czysci duplikaty wykryte w bazie SQLite (przenosi do /_Duplikaty albo usuwa)."""
        groups = db.find_duplicates(by="name_size")
        to_process = []

        for grp in groups:
            items = list(grp["items"])
            if strategy == "keep_oldest":
                items.sort(key=lambda x: (x["uploaded_at"] or "9999", len(x["full_path"])))
            else:
                items.sort(key=lambda x: (len(x["full_path"]), x["full_path"]))
            keep = items[0]
            extras = items[1:]
            for extra in extras:
                to_process.append({"keep": keep, "duplicate": extra})

        if dry_run or not to_process:
            return {"dry_run": True, "candidates": to_process, "processed_count": 0}

        processed = 0
        if action == "delete":
            by_folder = defaultdict(list)
            for entry in to_process:
                d = entry["duplicate"]
                by_folder[d["folder_id"]].append(d["file_id"])
            for fid, file_ids in by_folder.items():
                self.client.delete_items(file_ids=file_ids, parent_folder_id=fid)
                processed += len(file_ids)
        else:
            trash_id = self.client.mkdir(trash_path)
            by_folder = defaultdict(list)
            for entry in to_process:
                d = entry["duplicate"]
                if str(d["folder_id"]) == str(trash_id):
                    continue
                by_folder[d["folder_id"]].append(d["file_id"])
            for fid, file_ids in by_folder.items():
                self.client.move_items(fid, trash_id, file_ids=file_ids)
                processed += len(file_ids)

        return {"dry_run": False, "candidates": to_process, "processed_count": processed}
