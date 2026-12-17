"""Klient Web Actions (https://chomikuj.pl/action/...) z sesja cookie + CSRF tokenem."""

import html as html_lib
import json
import re
import urllib.parse

from .errors import AuthError, ChomikError
from .http_client import StdlibHttpClient

WEB_BASE_URL = "https://chomikuj.pl"

PL_MONTHS = {
    "sty": "01",
    "lut": "02",
    "mar": "03",
    "kwi": "04",
    "maj": "05",
    "cze": "06",
    "lip": "07",
    "sie": "08",
    "wrz": "09",
    "paź": "10",
    "paz": "10",
    "lis": "11",
    "gru": "12",
}


def parse_chomik_date(date_text):
    """Konwertuje polska date ze strony (np. '27 lis 26 2:22') na format ISO '2026-11-27 02:22'."""
    raw = html_lib.unescape(str(date_text or "")).strip()
    if not raw:
        return ""
    # Format: DD mmm YY H:MM (lub YYYY)
    m = re.match(r"^(\d{1,2})\s+([a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ]{3})\s+(\d{2,4})\s+(\d{1,2}):(\d{2})$", raw)
    if m:
        day = int(m.group(1))
        mon_str = m.group(2).lower()
        year_raw = int(m.group(3))
        year = 2000 + year_raw if year_raw < 100 else year_raw
        hour = int(m.group(4))
        minute = int(m.group(5))
        month = PL_MONTHS.get(mon_str)
        if month:
            return f"{year:04d}-{month}-{day:02d} {hour:02d}:{minute:02d}"
    # Format: DD.MM.YYYY HH:MM lub YYYY-MM-DD
    m2 = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{1,2}):(\d{2}))?$", raw)
    if m2:
        d, mo, y = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        if m2.group(4):
            return f"{y:04d}-{mo:02d}-{d:02d} {int(m2.group(4)):02d}:{int(m2.group(5)):02d}"
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return raw


def parse_chomik_size_bytes(size_text):
    """Konwertuje napis rozmiaru ze strony (np. '1,38 GB', '512 KB') na bajty."""
    raw = html_lib.unescape(str(size_text or "")).strip()
    m = re.search(r"([0-9]+(?:[.,][0-9]+)?)\s*(B|KB|MB|GB|TB)", raw, re.IGNORECASE)
    if not m:
        return 0
    val = float(m.group(1).replace(",", "."))
    unit = m.group(2).upper()
    mult = {
        "B": 1,
        "KB": 1024,
        "MB": 1024 ** 2,
        "GB": 1024 ** 3,
        "TB": 1024 ** 4,
    }.get(unit, 1)
    return int(round(val * mult))


class WebApiClient:
    """Obsluguje operacje WWW chomikuj.pl (CopyFileAction, FilesList, EditNameAndDescAction)."""

    TOKEN_RE = re.compile(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', re.S)
    REQ_ID_RE = re.compile(r"chomik://files/(\d+)/(\d+)")
    FILEROW_SPLIT_RE = re.compile(r'<div class="filerow\b', re.IGNORECASE)
    FILE_ID_RE = re.compile(r'fileIdContainer[^>]*rel="(\d+)"', re.IGNORECASE)
    DATE_RE = re.compile(r'<span class="date">\s*([^<]+?)\s*</span>', re.IGNORECASE)
    SIZE_LI_RE = re.compile(r'<li>\s*<span>\s*([0-9]+(?:[.,][0-9]+)?\s*(?:B|KB|MB|GB|TB))\s*</span>\s*</li>', re.IGNORECASE)
    SUMMARY_FRAME_RE = re.compile(
        r'<div class="fileInfo(?:Small)?Frame[^"]*"[^>]*>(.*?)</div>\s*<div class="clear"',
        re.IGNORECASE | re.S,
    )
    SUMMARY_COUNTS_RE = re.compile(
        r'<span class="bold">\s*([^<]+?)\s*</span>\s*plik[^<]*<br\s*/?>\s*<span class="bold">\s*([^<]+?)\s*</span>\s*(B|KB|MB|GB|TB)?',
        re.IGNORECASE | re.S,
    )
    PAGE_LINK_RE = re.compile(r'rel="(\d+)"[^>]*class="[^"]*paginator', re.IGNORECASE)

    def __init__(self, username, password, http_client=None, debug=False, debug_hook=None):
        self.username = username
        self.password = password
        self.http = http_client or StdlibHttpClient(use_cookies=True)
        self.debug = debug
        self.debug_hook = debug_hook
        self.request_token = ""
        self.logged_in = False

    def _log(self, msg):
        if self.debug and self.debug_hook:
            self.debug_hook(msg)

    def _headers(self, ajax=True, referer=None):
        h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        if ajax:
            h["X-Requested-With"] = "XMLHttpRequest"
            h["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        if referer:
            h["Referer"] = referer
        return h

    def login(self, soap_token=None):
        """Loguje sie do panelu WWW chomikuj.pl."""
        if soap_token:
            url = f"{WEB_BASE_URL}/chomik/chomikbox/LoginFromBox?t={urllib.parse.quote(soap_token)}&returnUrl=/ChomikBox"
        else:
            url = f"{WEB_BASE_URL}/"

        self._log(f"WEB GET {url}")
        resp = self.http.request("GET", url, headers=self._headers(ajax=False))
        match = self.TOKEN_RE.search(resp.text)
        if match:
            self.request_token = match.group(1)

        form_fields = {
            "ReturnUrl": "",
            "Login": self.username,
            "rememberLogin": "true",
            "Password": self.password,
        }
        if self.request_token:
            form_fields["__RequestVerificationToken"] = self.request_token

        login_resp = self.http.request(
            "POST",
            f"{WEB_BASE_URL}/action/Login/TopBarLogin",
            headers=self._headers(ajax=True, referer=f"{WEB_BASE_URL}/"),
            data=urllib.parse.urlencode(form_fields),
        )
        if not login_resp.ok:
            raise AuthError(f"Blad logowania WWW: HTTP {login_resp.status_code}")

        try:
            login_json = json.loads(login_resp.text)
            if isinstance(login_json, dict) and login_json.get("IsSuccess") is False:
                err = login_json.get("Message") or login_json.get("Content") or "Niepoprawne dane logowania WWW."
                raise AuthError(f"Blad logowania WWW: {err}")
        except ValueError:
            pass

        # Odswiez token po zalogowaniu na stronie profilu uzytkownika
        profile_resp = self.http.request(
            "GET",
            f"{WEB_BASE_URL}/{urllib.parse.quote(self.username)}",
            headers=self._headers(ajax=False),
        )
        m2 = self.TOKEN_RE.search(profile_resp.text)
        if m2:
            self.request_token = m2.group(1)

        self.logged_in = True
        return True

    def ensure_login(self, soap_token=None):
        if not self.logged_in:
            self.login(soap_token=soap_token)

    def _post_action_json(self, path, fields):
        self.ensure_login()
        data = dict(fields)
        if self.request_token:
            data.setdefault("__RequestVerificationToken", self.request_token)
        encoded = urllib.parse.urlencode(data)
        self._log(f"WEB POST {path}")
        resp = self.http.request(
            "POST",
            f"{WEB_BASE_URL}{path}",
            headers=self._headers(ajax=True, referer=f"{WEB_BASE_URL}/{urllib.parse.quote(self.username)}"),
            data=encoded,
        )
        if not resp.ok:
            raise ChomikError(f"Web action {path} zwrocila HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            return json.loads(resp.text)
        except ValueError:
            return {"raw": resp.text}

    def copy_file(self, chomik_name, file_id, source_folder_id, target_folder_id):
        """Kopiuje plik bezposrednio do wskazanego folderu (CopyFileAction wymaga FolderId i FolderTo)."""
        payload = self._post_action_json(
            "/action/FileDetails/CopyFileAction",
            {
                "ChomikName": chomik_name,
                "FileId": str(file_id),
                "FolderId": str(source_folder_id),
                "FolderTo": str(target_folder_id),
            },
        )
        if isinstance(payload, dict):
            data = payload.get("Data")
            if isinstance(data, dict) and str(data.get("Status", "")).upper() in ("OK", "0"):
                return True
            if payload.get("IsSuccess") is True:
                return True
            raw_text = str(payload.get("Content") or payload.get("raw") or "")
            if "zachomikowany" in raw_text.lower() or "skopiowan" in raw_text.lower():
                return True
            raise ChomikError(f"CopyFileAction nie powiodla sie dla pliku {file_id}: {raw_text or payload}")
        raise ChomikError(f"Nieoczekiwana odpowiedz CopyFileAction dla pliku {file_id}: {payload}")

    def edit_file_name_and_desc(self, file_id, name_without_ext, description=""):
        """Zmienia nazwe i opis pliku."""
        payload = self._post_action_json(
            "/action/FileDetails/EditNameAndDescAction",
            {
                "FileId": str(file_id),
                "Name": name_without_ext,
                "Description": description,
            },
        )
        data = payload.get("Data") if isinstance(payload, dict) else None
        if isinstance(data, dict) and str(data.get("Status", "")).upper() in ("OK", "0"):
            return True
        if isinstance(payload, dict) and payload.get("IsSuccess") is True:
            return True
        raise ChomikError(f"EditNameAndDescAction blad dla pliku {file_id}: {payload}")

    def parse_files_list_html(self, html_text):
        """Parsuje daty dodania, rozmiary i podsumowanie folderu z HTML /action/Files/FilesList."""
        files_meta = {}
        chunks = self.FILEROW_SPLIT_RE.split(html_text)
        for chunk in chunks[1:]:
            id_m = self.FILE_ID_RE.search(chunk)
            if not id_m:
                continue
            fid = id_m.group(1)
            date_m = self.DATE_RE.search(chunk)
            date_raw = html_lib.unescape(date_m.group(1)).strip() if date_m else ""
            date_iso = parse_chomik_date(date_raw)

            size_m = self.SIZE_LI_RE.search(chunk)
            size_text = html_lib.unescape(size_m.group(1)).strip() if size_m else ""
            size_bytes = parse_chomik_size_bytes(size_text) if size_text else 0

            files_meta[fid] = {
                "date_raw": date_raw,
                "date_iso": date_iso,
                "size_text": size_text,
                "size_bytes": size_bytes,
            }

        summary = {"total_files": None, "total_size_text": "", "total_size_bytes": 0}
        frame_m = self.SUMMARY_FRAME_RE.search(html_text)
        search_area = frame_m.group(1) if frame_m else html_text
        cnt_m = self.SUMMARY_COUNTS_RE.search(search_area)
        if cnt_m:
            try:
                total_files = int(re.sub(r"\D", "", cnt_m.group(1)) or 0)
            except ValueError:
                total_files = None
            size_num = cnt_m.group(2).strip()
            size_unit = (cnt_m.group(3) or "KB").strip()
            size_label = f"{size_num} {size_unit}".strip()
            summary = {
                "total_files": total_files,
                "total_size_text": size_label,
                "total_size_bytes": parse_chomik_size_bytes(size_label),
            }

        return {"files": files_meta, "summary": summary}

    def get_folder_web_metadata(self, chomik_name, folder_id, max_pages=20):
        """Pobiera daty dodania plikow i podsumowanie folderu z /action/Files/FilesList."""
        self.ensure_login()
        all_files = {}
        summary = {"total_files": None, "total_size_text": "", "total_size_bytes": 0}
        seen_ids = set()

        for page in range(1, max_pages + 1):
            fields = {
                "ChomikName": chomik_name,
                "FolderId": str(folder_id),
                "FileListSortType": "Date",
                "FileListAscending": "False",
                "PageNr": str(page),
                "IsGallery": "False",
            }
            if self.request_token:
                fields["__RequestVerificationToken"] = self.request_token

            resp = self.http.request(
                "POST",
                f"{WEB_BASE_URL}/action/Files/FilesList",
                headers=self._headers(ajax=True, referer=f"{WEB_BASE_URL}/{urllib.parse.quote(chomik_name)}"),
                data=urllib.parse.urlencode(fields),
            )
            if not resp.ok:
                break
            parsed = self.parse_files_list_html(resp.text)
            if page == 1:
                summary = parsed["summary"]
            page_files = parsed["files"]
            if not page_files:
                break
            new_keys = set(page_files.keys()) - seen_ids
            if not new_keys:
                break
            seen_ids.update(new_keys)
            all_files.update(page_files)

            # Na stronie 1 wiemy czesto ile jest lacznie plikow lub czy istnieje nastepna strona
            if f'rel="{page + 1}"' not in resp.text and f"PageNr={page + 1}" not in resp.text:
                break

        return {"files": all_files, "summary": summary}

    def resolve_chomikbox_request_id(self, chomik_name, folder_id):
        """Pobiera identyfikator chomik://files/<owner>/<req_id> dla SOAP Download."""
        self.ensure_login()
        fields = {
            "chomikName": chomik_name,
            "folderId": str(folder_id),
        }
        if self.request_token:
            fields["__RequestVerificationToken"] = self.request_token
        resp = self.http.request(
            "POST",
            f"{WEB_BASE_URL}/action/chomikbox/DownloadFolderChomikBox",
            headers=self._headers(ajax=True),
            data=urllib.parse.urlencode(fields),
        )
        if not resp.ok:
            raise ChomikError(f"DownloadFolderChomikBox HTTP {resp.status_code}")
        m = self.REQ_ID_RE.search(resp.text)
        if not m:
            raise ChomikError(f"Nie znaleziono request_id dla folderu {folder_id}")
        return f"{m.group(1)}/{m.group(2)}"
