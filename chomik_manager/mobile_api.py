"""Klient Mobile API v3 (https://mobile.chomikuj.pl/api/v3)."""

import hashlib
import json
import os
import urllib.parse
import zlib

from .errors import (
    ApiRequestError,
    AuthError,
    ChomikError,
    CloudflareChallengeError,
    PasswordRequiredError,
)
from .http_client import StdlibHttpClient

MOBILE_BASE_URL = "https://mobile.chomikuj.pl"
MOBILE_USER_AGENT = "android/3.8.4 (python; python)"
MOBILE_SECRET_KEY = "wzrwYua$.DSe8suk!`'2"


class MobileApiClient:
    """Bezposredni klient szybkiego API mobilnego chomikuj.pl."""

    def __init__(self, username, password, http_client=None, debug=False, debug_hook=None):
        self.username = username
        self.password = password
        self.http = http_client or StdlibHttpClient(use_cookies=False)
        self.debug = debug
        self.debug_hook = debug_hook
        self.api_key = None
        self.account_id = ""
        self.account_name = ""

    def _log(self, msg):
        if self.debug and self.debug_hook:
            self.debug_hook(msg)

    @staticmethod
    def compute_token(path_query, body_text=""):
        """Oblicza naglowek Token wymagany przez Mobile API v3."""
        # Hash obejmuje sciezke bez poczatkowego '/', parametry, body oraz tajny klucz aplikacji
        raw = (path_query + body_text + MOBILE_SECRET_KEY)[1:]
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def is_cloudflare_challenge(response):
        if response.header("cf-mitigated", "").lower() == "challenge":
            return True
        ctype = response.header("content-type", "").lower()
        body_lower = response.text.lower()
        if "text/html" not in ctype and "<html" not in body_lower:
            return False
        markers = (
            "/cdn-cgi/challenge-platform/",
            "challenges.cloudflare.com",
            "<title>just a moment",
            "cf-chl-",
        )
        return any(m in body_lower for m in markers)

    def _request(self, method, path, query=None, body=None, use_api_key=True):
        query_list = list(query or [])
        query_str = urllib.parse.urlencode(query_list)
        path_query = path + (f"?{query_str}" if query_str else "")
        body_text = "" if body is None else json.dumps(body, separators=(",", ":"))

        headers = {
            "User-Agent": MOBILE_USER_AGENT,
            "Accept-Encoding": "gzip",
            "Token": self.compute_token(path_query, body_text),
        }
        if body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        if use_api_key and self.api_key:
            headers["Api-Key"] = self.api_key

        self._log(f"MOBILE {method} {path_query}")
        response = self.http.request(
            method,
            MOBILE_BASE_URL + path_query,
            headers=headers,
            data=body_text.encode("utf-8") if body is not None else None,
            retry_on_timeout=(method.upper() == "GET"),
        )

        if self.is_cloudflare_challenge(response):
            raise CloudflareChallengeError("Mobile API zostalo zablokowane przez Cloudflare challenge.")

        if response.ok:
            return response

        code = None
        message = response.text or f"HTTP {response.status_code}"
        try:
            err_json = json.loads(response.text)
            code = err_json.get("Code")
            message = err_json.get("Message") or err_json.get("message") or message
        except ValueError:
            pass

        if response.status_code == 403 and "/account/login" in path:
            raise AuthError(f"Bledny login lub haslo dla konta '{self.username}'.")
        if response.status_code == 401 and code in (2, 12):
            kind = "account" if code == 2 else "folder"
            raise PasswordRequiredError(kind, path_query, message)
        raise ApiRequestError(response.status_code, code, message, response.text)

    def _json(self, method, path, query=None, body=None, use_api_key=True):
        resp = self._request(method, path, query=query, body=body, use_api_key=use_api_key)
        if not resp.text.strip():
            return {}
        try:
            return json.loads(resp.text)
        except ValueError as exc:
            raise ChomikError(f"Nieprawidlowy JSON z Mobile API ({path}): {exc}") from exc

    # --- Autoryzacja i konto ---

    def login(self):
        payload = self._json(
            "POST",
            "/api/v3/account/login",
            body={"AccountName": self.username, "Password": self.password},
            use_api_key=False,
        )
        self.api_key = payload.get("ApiKey")
        self.account_id = str(payload.get("AccountId") or "")
        self.account_name = payload.get("AccountName") or self.username
        if not self.api_key:
            raise AuthError("Serwer nie zwrocil klucza ApiKey.")
        return payload

    def account_info(self):
        return self._json("GET", "/api/v3/account/info")

    def account_transfer(self):
        return self._json("GET", "/api/v3/account/transfer")

    def account_search(self, query_text, page=1):
        return self._json(
            "GET",
            "/api/v3/account/search",
            query=[("Query", query_text), ("PageNumber", str(page))],
        )

    def unlock_account(self, account_id, password):
        return self._json(
            "POST",
            "/api/v3/account/passwords/read",
            body={"AccountId": str(account_id), "Password": password},
        )

    # --- Foldery ---

    def list_folder_page(self, folder_id=0, page=1, account_id=None):
        query = [("Parent", str(folder_id)), ("page", str(page))]
        if account_id:
            query.insert(0, ("AccountId", str(account_id)))
        return self._json("GET", "/api/v3/folders", query=query)

    def list_folder_all(self, folder_id=0, account_id=None):
        """Pobiera wszystkie strony zawartosci folderu."""
        combined = {
            "Folders": [],
            "Files": [],
            "Owner": None,
            "ParentId": str(folder_id),
            "ParentName": None,
        }
        page = 1
        while True:
            page_data = self.list_folder_page(folder_id=folder_id, page=page, account_id=account_id)
            folders = page_data.get("Folders") or []
            files = page_data.get("Files") or []
            combined["Folders"].extend(folders)
            combined["Files"].extend(files)
            if combined["Owner"] is None:
                combined["Owner"] = page_data.get("Owner")
            if combined["ParentName"] is None:
                combined["ParentName"] = page_data.get("ParentName")
            if (not folders and not files) or not page_data.get("IsNextPageAvailable"):
                break
            page += 1
        return combined

    def unlock_folder(self, account_id, folder_id, password):
        return self._json(
            "POST",
            "/api/v3/folders/password",
            body={"AccountId": str(account_id), "FolderId": str(folder_id), "Password": password},
        )

    def create_folder(self, folder_name, parent_id=0):
        return self._json(
            "POST",
            "/api/v3/folders/create",
            body={"FolderName": folder_name, "ParentId": str(parent_id)},
        )

    def rename_folder(self, folder_id, new_name):
        return self._json(
            "POST",
            "/api/v3/folders/changeName",
            body={"FolderId": str(folder_id), "FolderName": new_name},
        )

    def set_folder_password(self, folder_id, password):
        return self._json(
            "POST",
            "/api/v3/folders/changePassword",
            body={"FolderId": str(folder_id), "Password": password},
        )

    # --- Pliki ---

    def rename_file(self, file_id, new_name_without_ext):
        return self._json(
            "POST",
            "/api/v3/files/changeName",
            body={"FileId": int(file_id), "FileName": new_name_without_ext},
        )

    def move_items(self, source_folder_id, target_folder_id, file_ids=None, folder_ids=None):
        """Przenosi pliki i/lub podfoldery miedzy folderami."""
        payload = {
            "SourceFolderId": str(source_folder_id),
            "TargetFolderId": str(target_folder_id),
            "Files": [int(fid) for fid in (file_ids or [])],
            "Folders": [int(did) for did in (folder_ids or [])],
        }
        return self._json("POST", "/api/v3/files/move", body=payload)

    def delete_items(self, file_ids=None, folder_ids=None):
        """Usuwa pliki i/lub foldery."""
        payload = {
            "Files": [int(fid) for fid in (file_ids or [])],
            "Folders": [int(did) for did in (folder_ids or [])],
        }
        return self._json("POST", "/api/v3/files/delete", body=payload)

    def copy_file_to_account(self, owner_account_id, file_id):
        """Kopiuje plik na swoje konto (domyslnie do skopiowanych/root)."""
        return self._json(
            "POST",
            "/api/v3/files/copies",
            body={"OwnerAccountId": str(owner_account_id), "FileId": int(file_id)},
        )

    def list_copies(self, page=1):
        return self._json("GET", "/api/v3/files/copies", query=[("Page", str(page))])

    def search_files(self, query_text, page=1, media_type="All", extension=None, size_min=None, size_max=None):
        query = [("Query", query_text), ("PageNumber", str(page))]
        if media_type != "Chomiki":
            query.append(("MediaType", media_type))
        if extension:
            query.append(("Extension", extension))
        if size_min is not None:
            query.append(("SizeMin", str(size_min)))
        if size_max is not None:
            query.append(("SizeMax", str(size_max)))
        return self._json("GET", "/api/v3/files/search", query=query)

    def get_download_info(self, file_id):
        return self._json("GET", "/api/v3/files/download", query=[("fileId", str(file_id))])

    def request_partial_upload(self, name, size, folder_id, crc32_hex):
        return self._json(
            "POST",
            "/api/v3/files/upload/partialUpload",
            body={
                "Name": name,
                "Size": int(size),
                "FolderId": str(folder_id),
                "Hash": str(crc32_hex),
            },
        )

    @staticmethod
    def file_crc32_hex(filepath):
        crc = 0
        with open(filepath, "rb") as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                crc = zlib.crc32(chunk, crc)
        return format(crc & 0xFFFFFFFF, "x")

    @staticmethod
    def full_file_name(entry):
        name = entry.get("FileName") or ""
        ext = (entry.get("FileType") or "").strip()
        if ext and not name.lower().endswith("." + ext.lower()):
            return f"{name}.{ext}"
        return name
