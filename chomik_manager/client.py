"""Ujednolicony klient zarzadzania plikami na chomikuj.pl (Mobile API v3 + SOAP + Web)."""

from dataclasses import dataclass, field
import os
import time
import urllib.request

from .errors import (
    ApiRequestError,
    ChomikError,
    FolderNotFoundError,
    PasswordRequiredError,
)
from .http_client import StdlibHttpClient
from .mobile_api import MOBILE_USER_AGENT, MobileApiClient
from .soap_api import SoapApiClient
from .web_api import WebApiClient

UPLOAD_CHUNK_SIZE = 524288  # 512 KiB


@dataclass
class RemoteFolder:
    folder_id: str
    parent_id: str
    name: str
    has_password: bool = False
    files_count: int = 0
    raw: dict = field(default_factory=dict)


@dataclass
class RemoteFile:
    file_id: str
    folder_id: str
    name: str
    base_name: str
    extension: str
    size_bytes: int
    date: str = ""
    description: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class FolderListing:
    folder_id: str
    name: str
    folders: list
    files: list
    summary: dict = field(default_factory=dict)


def normalize_path(path):
    parts = [p for p in str(path or "/").replace("\\", "/").split("/") if p and p != "."]
    resolved = []
    for part in parts:
        if part == "..":
            if resolved:
                resolved.pop()
        else:
            resolved.append(part)
    return "/" + "/".join(resolved)


def split_path(path):
    norm = normalize_path(path)
    if norm == "/":
        return []
    return norm.strip("/").split("/")


class ChomikManagerClient:
    """Glowny klient laczacy szybkie Mobile API v3, SOAP ChomikBox oraz Web Actions."""

    def __init__(
        self,
        username,
        password,
        password_provider=None,
        debug=False,
        debug_hook=None,
    ):
        self.username = username
        self.password = password
        self.password_provider = password_provider
        self.debug = debug
        self.debug_hook = debug_hook

        self.mobile = MobileApiClient(username, password, debug=debug, debug_hook=debug_hook)
        self.soap = SoapApiClient(username, password, debug=debug, debug_hook=debug_hook)
        self.web = WebApiClient(username, password, debug=debug, debug_hook=debug_hook)

        self._logged_in = False
        self._folder_cache = {}

    def _log(self, msg):
        if self.debug and self.debug_hook:
            self.debug_hook(msg)

    def login(self, also_soap=False, also_web=False):
        """Loguje sie do Mobile API (oraz opcjonalnie SOAP / WWW)."""
        info = self.mobile.login()
        self._logged_in = True
        if also_soap:
            self.soap.auth()
        if also_web:
            soap_tok = self.soap.token if self.soap.token else None
            self.web.login(soap_token=soap_tok)
        return info

    def ensure_login(self):
        if not self._logged_in:
            self.login()

    def ensure_web_login(self):
        if not self.web.logged_in:
            self.web.login(soap_token=self.soap.token or None)

    def invalidate_cache(self, folder_id=None):
        if folder_id is None:
            self._folder_cache.clear()
        else:
            fid = str(folder_id)
            for key in list(self._folder_cache.keys()):
                if key[1] == fid:
                    self._folder_cache.pop(key, None)

    def get_account_info(self):
        self.ensure_login()
        info = self.mobile.account_info()
        transfer_kib = int(info.get("Transfer") or 0)
        return {
            "account_id": self.mobile.account_id,
            "account_name": self.mobile.account_name,
            "transfer_kib": transfer_kib,
            "transfer_bytes": transfer_kib * 1024,
            "balance_info": info.get("BalanceInfo") or "",
            "has_unlimited_transfer": bool(info.get("HasUnlimitedTransfer")),
            "points": info.get("Points", 0),
            "raw": info,
        }

    # --- Odczyt folderow i plikow ---

    def _parse_folder(self, raw_folder, parent_id):
        return RemoteFolder(
            folder_id=str(raw_folder.get("Id") or raw_folder.get("FolderId") or "0"),
            parent_id=str(parent_id),
            name=raw_folder.get("Name") or "",
            has_password=bool(raw_folder.get("HasPassword") or raw_folder.get("IsPasswordProtected")),
            files_count=int(raw_folder.get("FilesCount") or 0),
            raw=raw_folder,
        )

    def _parse_file(self, raw_file, folder_id):
        base_name = raw_file.get("FileName") or ""
        ext = (raw_file.get("FileType") or "").strip().lstrip(".")
        full_name = self.mobile.full_file_name(raw_file)
        # Mobile API v3 zwraca rozmiar pliku w KiB (1024 bajty)
        size_kib = int(raw_file.get("Size") or raw_file.get("FileSize") or 0)
        size_bytes = size_kib * 1024
        return RemoteFile(
            file_id=str(raw_file.get("FileId") or ""),
            folder_id=str(folder_id),
            name=full_name,
            base_name=base_name,
            extension=ext,
            size_bytes=size_bytes,
            date=str(raw_file.get("Date") or raw_file.get("UploadDate") or ""),
            description=str(raw_file.get("Description") or ""),
            raw=raw_file,
        )

    def list_folder(self, folder_id="0", account_id=None, use_cache=True, include_web_meta=True):
        """Pobiera zawartosc folderu (podfoldery, pliki, daty dodania i podsumowanie)."""
        self.ensure_login()
        fid = str(folder_id)
        cache_key = (str(account_id or ""), fid)
        if use_cache and cache_key in self._folder_cache:
            cached = self._folder_cache[cache_key]
            if not include_web_meta or cached.summary.get("web_enriched"):
                return cached

        target_acc = account_id
        if target_acc and str(target_acc) == str(self.mobile.account_id):
            target_acc = None

        while True:
            try:
                raw = self.mobile.list_folder_all(folder_id=fid, account_id=target_acc)
                break
            except PasswordRequiredError as exc:
                if not self.password_provider:
                    raise
                pwd = self.password_provider(exc.kind, fid)
                if not pwd:
                    raise
                acc_for_unlock = str(account_id or self.mobile.account_id)
                if exc.kind == "account":
                    self.mobile.unlock_account(acc_for_unlock, pwd)
                else:
                    self.mobile.unlock_folder(acc_for_unlock, fid, pwd)

        folders = [self._parse_folder(f, fid) for f in raw.get("Folders", [])]
        files = [self._parse_file(f, fid) for f in raw.get("Files", [])]

        owner_info = raw.get("Owner") or {}
        chomik_name = owner_info.get("Name") or self.mobile.account_name or self.username

        summary = {
            "direct_folders_count": len(folders),
            "direct_files_count": len(files),
            "direct_files_bytes": sum(f.size_bytes for f in files),
            "tree_files_count": None,
            "tree_size_text": "",
            "tree_size_bytes": 0,
            "web_enriched": False,
        }

        if include_web_meta and chomik_name:
            try:
                web_meta = self.web.get_folder_web_metadata(chomik_name, fid)
                file_map = web_meta.get("files") or {}
                for item in files:
                    meta = file_map.get(item.file_id)
                    if not meta:
                        continue
                    if meta.get("date_iso") or meta.get("date_raw"):
                        item.date = meta.get("date_iso") or meta.get("date_raw")
                    # Dla plikow < 1 KB Mobile API zwraca 0; jesli WWW ma dokladniejszy rozmiar w B/KB, uzupelnij
                    if item.size_bytes == 0 and meta.get("size_bytes"):
                        item.size_bytes = meta["size_bytes"]
                summary["direct_files_bytes"] = sum(f.size_bytes for f in files)
                web_sum = web_meta.get("summary") or {}
                if web_sum.get("total_files") is not None:
                    summary["tree_files_count"] = web_sum["total_files"]
                    summary["tree_size_text"] = web_sum.get("total_size_text") or ""
                    summary["tree_size_bytes"] = web_sum.get("total_size_bytes") or 0
                summary["web_enriched"] = True
            except ChomikError as exc:
                self._log(f"WEB metadata pominiete dla folderu {fid}: {exc}")

        listing = FolderListing(
            folder_id=fid,
            name=raw.get("ParentName") or ("/" if fid == "0" else ""),
            folders=folders,
            files=files,
            summary=summary,
        )
        self._folder_cache[cache_key] = listing
        return listing

    def resolve_path(self, path, create_missing=False):
        """Zamienia sciezke np. '/Backup/Dokumenty' na folder_id."""
        self.ensure_login()
        segments = split_path(path)
        current_id = "0"
        for seg in segments:
            listing = self.list_folder(current_id, use_cache=True, include_web_meta=False)
            match = None
            for folder in listing.folders:
                if folder.name.casefold() == seg.casefold():
                    match = folder
                    break
            if match is None:
                if not create_missing:
                    raise FolderNotFoundError(f"Nie znaleziono folderu '{seg}' w sciezce '{path}'.")
                res = self.mobile.create_folder(seg, parent_id=current_id)
                self.invalidate_cache(current_id)
                new_id = str(res.get("FolderId") or "")
                if not new_id:
                    listing = self.list_folder(current_id, use_cache=False, include_web_meta=False)
                    for folder in listing.folders:
                        if folder.name.casefold() == seg.casefold():
                            new_id = folder.folder_id
                            break
                if not new_id:
                    raise ChomikError(f"Nie udalo sie utworzyc folderu '{seg}'.")
                current_id = new_id
            else:
                current_id = match.folder_id
        return current_id

    def get_folder_tree_soap(self, folder_id="0"):
        """Pobiera pelne drzewo katalogow jednym wywolaniem SOAP."""
        return self.soap.get_folders_tree(folder_id=folder_id, depth=0)

    def walk(self, start_folder_id="0", start_path="/", use_cache=False, include_web_meta=True, progress_callback=None):
        """Rekurencyjnie przechodzi przez drzewo folderow i zwraca (path, folder_id, listing)."""
        queue = [(str(start_folder_id), normalize_path(start_path))]
        visited = set()
        while queue:
            fid, fpath = queue.pop(0)
            if fid in visited:
                continue
            visited.add(fid)
            listing = self.list_folder(fid, use_cache=use_cache, include_web_meta=include_web_meta)
            if progress_callback:
                progress_callback(fpath, fid, listing)
            yield fpath, fid, listing
            for child in listing.folders:
                child_path = f"{fpath.rstrip('/')}/{child.name}" if fpath != "/" else f"/{child.name}"
                queue.append((child.folder_id, child_path))

    # --- Zarzadzanie folderami i plikami ---

    def create_folder(self, name, parent_id="0"):
        self.ensure_login()
        res = self.mobile.create_folder(name, parent_id=parent_id)
        self.invalidate_cache(parent_id)
        return str(res.get("FolderId") or "")

    def mkdir(self, path):
        return self.resolve_path(path, create_missing=True)

    def rename_folder(self, folder_id, new_name, parent_id=None):
        self.ensure_login()
        res = self.mobile.rename_folder(folder_id, new_name)
        self.invalidate_cache(parent_id)
        self.invalidate_cache(folder_id)
        return res

    def rename_file(self, file_id, new_name, folder_id=None, keep_extension=True):
        """Zmienia nazwe pliku. Domyslnie zachowuje lub usuwa powtorzone rozszerzenie dla API."""
        self.ensure_login()
        clean_name = new_name
        if keep_extension and "." in new_name:
            clean_name = os.path.splitext(new_name)[0]
        res = self.mobile.rename_file(file_id, clean_name)
        if folder_id is not None:
            self.invalidate_cache(folder_id)
        return res

    def edit_file_description(self, file_id, name_without_ext, description):
        """Zmienia nazwe i opis pliku przez panel WWW."""
        self.ensure_web_login()
        return self.web.edit_file_name_and_desc(file_id, name_without_ext, description)

    def move_items(self, source_folder_id, target_folder_id, file_ids=None, folder_ids=None, batch_size=50):
        """Przenosi pliki i foldery paczkami przez Mobile API."""
        self.ensure_login()
        files = [int(x) for x in (file_ids or [])]
        folders = [int(x) for x in (folder_ids or [])]

        for i in range(0, len(files), batch_size):
            self.mobile.move_items(
                source_folder_id,
                target_folder_id,
                file_ids=files[i : i + batch_size],
                folder_ids=[],
            )
        for i in range(0, len(folders), batch_size):
            self.mobile.move_items(
                source_folder_id,
                target_folder_id,
                file_ids=[],
                folder_ids=folders[i : i + batch_size],
            )

        self.invalidate_cache(source_folder_id)
        self.invalidate_cache(target_folder_id)
        return True

    def delete_items(self, file_ids=None, folder_ids=None, parent_folder_id=None, batch_size=50):
        """Usuwa pliki i foldery paczkami."""
        self.ensure_login()
        files = [int(x) for x in (file_ids or [])]
        folders = [int(x) for x in (folder_ids or [])]

        for i in range(0, len(files), batch_size):
            self.mobile.delete_items(file_ids=files[i : i + batch_size], folder_ids=[])
        for i in range(0, len(folders), batch_size):
            self.mobile.delete_items(file_ids=[], folder_ids=folders[i : i + batch_size])

        if parent_folder_id is not None:
            self.invalidate_cache(parent_folder_id)
        else:
            self.invalidate_cache()
        return True

    def copy_file(
        self,
        file_id,
        target_folder_id,
        source_folder_id="0",
        owner_account_name=None,
        owner_account_id=None,
    ):
        """Kopiuje pojedynczy plik do wskazanego folderu docelowego przez CopyFileAction (WWW).

        W przypadku kopiowania pliku z obcego konta, jesli akcja WWW zawiedzie,
        stosuje fallback Mobile API (/api/v3/files/copies + move).
        """
        self.ensure_login()
        chomik_name = owner_account_name or self.mobile.account_name or self.username
        self.ensure_web_login()
        try:
            self.web.copy_file(chomik_name, file_id, source_folder_id, target_folder_id)
            self.invalidate_cache(target_folder_id)
            return True
        except ChomikError:
            # Jesli kopiujemy z innego konta niz wlasne, sprobojemy Mobile copies
            if owner_account_id and str(owner_account_id) != str(self.mobile.account_id):
                before_root = {f.file_id for f in self.list_folder("0", use_cache=False, include_web_meta=False).files}
                res = self.mobile.copy_file_to_account(str(owner_account_id), file_id)
                new_file_id = str(res.get("FileId") or res.get("Id") or "")
                if str(target_folder_id) != "0":
                    if not new_file_id:
                        after_files = self.list_folder("0", use_cache=False, include_web_meta=False).files
                        diff = [f for f in after_files if f.file_id not in before_root]
                        if diff:
                            new_file_id = diff[0].file_id
                    if new_file_id:
                        self.move_items("0", target_folder_id, file_ids=[new_file_id])
                self.invalidate_cache(target_folder_id)
                return True
            raise

    def copy_folder_recursive(
        self,
        source_folder_id,
        target_parent_id,
        new_name=None,
        progress_callback=None,
    ):
        """Rekurencyjnie tworzy strukture podfolderow i kopiuje wszystkie pliki po kolei."""
        self.ensure_login()

        # Najpierw zbierz strukture, aby znac dokladna liczbe plikow do skopiowania
        folders_tree = []
        total_files = 0
        for fpath, fid, listing in self.walk(
            start_folder_id=source_folder_id,
            start_path="/",
            use_cache=False,
            include_web_meta=False,
        ):
            folders_tree.append((fpath, fid, listing))
            total_files += len(listing.files)

        if not folders_tree:
            raise FolderNotFoundError(f"Nie znaleziono folderu zrodlowego ID={source_folder_id}.")

        root_listing = folders_tree[0][2]
        root_name = new_name or root_listing.name or f"Kopia_{source_folder_id}"

        # Mapowanie sciezki wzglednej -> id nowego folderu docelowego
        created_map = {}
        root_dest_id = self.create_folder(root_name, parent_id=target_parent_id)
        created_map["/"] = root_dest_id

        for fpath, _src_fid, listing in folders_tree:
            dest_parent = created_map[fpath]
            for sub in listing.folders:
                sub_rel = f"{fpath.rstrip('/')}/{sub.name}" if fpath != "/" else f"/{sub.name}"
                new_sub_id = self.create_folder(sub.name, parent_id=dest_parent)
                created_map[sub_rel] = new_sub_id

        copied_files = 0
        for fpath, src_fid, listing in folders_tree:
            dest_fid = created_map[fpath]
            for f in listing.files:
                self.copy_file(f.file_id, dest_fid, source_folder_id=src_fid)
                copied_files += 1
                if progress_callback:
                    progress_callback(copied_files, total_files, f.name, dest_fid)

        return {
            "target_folder_id": root_dest_id,
            "copied_files": copied_files,
            "total_files": total_files,
            "created_folders": len(created_map),
        }

    # --- Wyszukiwanie, pobieranie, wysylanie ---

    def search_remote(self, query_text, page=1, media_type="All", extension=None):
        self.ensure_login()
        return self.mobile.search_files(
            query_text=query_text,
            page=page,
            media_type=media_type,
            extension=extension,
        )

    def get_download_url(self, file_id):
        self.ensure_login()
        data = self.mobile.get_download_info(file_id)
        url = data.get("FileUrl")
        if not url:
            raise ChomikError(f"Brak linku pobierania dla pliku {file_id}: {data}")
        return url

    def download_file(self, file_id, dest_path, progress_callback=None):
        url = self.get_download_url(file_id)
        req = urllib.request.Request(url, headers={"User-Agent": MOBILE_USER_AGENT})
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with open(dest_path, "wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_callback:
                        progress_callback(downloaded, total)
        return dest_path

    def upload_file(self, local_path, folder_id="0", method="auto", progress_callback=None):
        """Wysyla plik z dysku do wskazanego folderu (Mobile partialUpload lub SOAP)."""
        if not os.path.isfile(local_path):
            raise ChomikError(f"Plik lokalny nie istnieje: {local_path}")

        self.ensure_login()
        if method == "soap":
            res = self.soap.upload_file(local_path, folder_id, progress_callback=progress_callback)
            self.invalidate_cache(folder_id)
            return res

        try:
            res = self._upload_mobile_partial(local_path, folder_id, progress_callback=progress_callback)
            self.invalidate_cache(folder_id)
            return res
        except ApiRequestError:
            if method == "mobile":
                raise
            res = self.soap.upload_file(local_path, folder_id, progress_callback=progress_callback)
            self.invalidate_cache(folder_id)
            return res

    def _upload_mobile_partial(self, local_path, folder_id, progress_callback=None):
        name = os.path.basename(local_path)
        size = os.path.getsize(local_path)
        crc = self.mobile.file_crc32_hex(local_path)
        state = self.mobile.request_partial_upload(name, size, folder_id, crc)
        if state.get("UploadCompleted"):
            if progress_callback:
                progress_callback(size, size)
            return True

        upload_url = state.get("Url")
        if not upload_url:
            raise ChomikError(f"Brak URL do wyslania pliku {name}")
        offset = int(state.get("Chunk") or 0)
        http = StdlibHttpClient(timeout=60, use_cookies=False)

        with open(local_path, "rb") as handle:
            while offset < size:
                handle.seek(offset)
                chunk = handle.read(UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                next_offset = offset + len(chunk)
                boundary = f"***{int(time.time() * 1000)}***"
                safe_name = name.replace('"', '\\"')
                body = b"".join(
                    [
                        f"--{boundary}\r\n".encode("utf-8"),
                        f'Content-Disposition: form-data; name="files[]";filename="{safe_name}"\r\n'.encode("utf-8"),
                        b"\r\n",
                        chunk,
                        b"\r\n",
                        f"--{boundary}--\r\n".encode("utf-8"),
                    ]
                )
                headers = {
                    "User-Agent": MOBILE_USER_AGENT,
                    "Connection": "Keep-Alive",
                    "ENCTYPE": "multipart/form-data",
                    "Content-Type": f"multipart/form-data;boundary={boundary}",
                    "Content-Length": str(len(body)),
                    "File-Range": f"{offset}-{next_offset}",
                }
                resp = http.request("POST", upload_url, headers=headers, data=body)
                if resp.status_code not in (200, 201, 206):
                    raise ChomikError(f"Blad wysylania kawalka (HTTP {resp.status_code}): {resp.text}")
                offset = next_offset
                if progress_callback:
                    progress_callback(offset, size)
                if resp.status_code in (200, 201) and offset >= size:
                    break
        return True
