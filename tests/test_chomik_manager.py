"""Testy jednostkowe dla ChomikManager (nie wymagaja polaczenia z siecia)."""

import hashlib
import os
import tempfile
import unittest
from unittest.mock import MagicMock

from chomik_manager.client import ChomikManagerClient, normalize_path, split_path
from chomik_manager.database import ChomikDatabase, format_size
from chomik_manager.http_client import HttpResponse
from chomik_manager.mobile_api import MOBILE_SECRET_KEY, MobileApiClient
from chomik_manager.organizer import (
    ChomikOrganizer,
    classify_extension,
    classify_size,
    extract_year,
    parse_size_ranges,
)
from chomik_manager.soap_api import SoapApiClient
from chomik_manager.web_api import WebApiClient, parse_chomik_date, parse_chomik_size_bytes


class MobileApiTests(unittest.TestCase):
    def test_compute_token_matches_expected_md5(self):
        path = "/api/v3/account/login"
        body = '{"AccountName":"demo","Password":"secret"}'
        expected = hashlib.md5((f"api/v3/account/login{body}{MOBILE_SECRET_KEY}").encode("utf-8")).hexdigest()
        self.assertEqual(MobileApiClient.compute_token(path, body), expected)

    def test_login_and_list_folder_pagination(self):
        http = MagicMock()
        http.request.side_effect = [
            HttpResponse(200, {"content-type": "application/json"}, b'{"ApiKey":"k123","AccountId":42,"AccountName":"demo"}'),
            HttpResponse(
                200,
                {"content-type": "application/json"},
                b'{"Folders":[{"Id":10,"Name":"Dokumenty"}],"Files":[{"FileId":1,"FileName":"a","FileType":"pdf","Size":100}],"IsNextPageAvailable":true}',
            ),
            HttpResponse(
                200,
                {"content-type": "application/json"},
                b'{"Folders":[],"Files":[{"FileId":2,"FileName":"b","FileType":"txt","Size":200}],"IsNextPageAvailable":false}',
            ),
        ]
        api = MobileApiClient("demo", "secret", http_client=http)
        api.login()
        self.assertEqual(api.api_key, "k123")
        listing = api.list_folder_all(0)
        self.assertEqual(len(listing["Folders"]), 1)
        self.assertEqual(len(listing["Files"]), 2)


class WebParsingAndCopyTests(unittest.TestCase):
    def test_polish_date_and_size_parsing(self):
        self.assertEqual(parse_chomik_date("27 lis 26 2:22"), "2026-11-27 02:22")
        self.assertEqual(parse_chomik_date("5 paź 24 14:05"), "2024-10-05 14:05")
        self.assertEqual(parse_chomik_size_bytes("1,38 GB"), int(round(1.38 * (1024 ** 3))))

    def test_parse_files_list_html_extracts_dates_and_summary(self):
        sample_html = """
        <div class="filerow fileItemContainer">
          <div class="fileinfo tab">
            <ul class="borderRadius tabGradientBg">
              <li><span>19,3 MB</span></li>
              <li><span class="date">12 sty 25 18:09</span></li>
            </ul>
          </div>
          <div class="fileActionsButtons fileIdContainer" rel="10871833810"></div>
        </div>
        <div class="fileInfoSmallFrame borderRadius">
          <p><span class="bold">15</span> plików<br /><span class="bold">1,38</span> GB</p>
        </div>
        <div class="clear"></div>
        """
        web = WebApiClient("demo", "secret")
        parsed = web.parse_files_list_html(sample_html)
        self.assertIn("10871833810", parsed["files"])
        self.assertEqual(parsed["files"]["10871833810"]["date_iso"], "2025-01-12 18:09")
        self.assertEqual(parsed["summary"]["total_files"], 15)
        self.assertEqual(parsed["summary"]["total_size_text"], "1,38 GB")

    def test_copy_file_action_sends_source_folder_id(self):
        http = MagicMock()
        http.request.return_value = HttpResponse(200, {}, b'{"Data":{"Status":"OK"}}')
        web = WebApiClient("demo", "secret", http_client=http)
        web.logged_in = True
        web.request_token = "tok123"
        self.assertTrue(web.copy_file("demo", "555", "10", "20"))
        sent_body = http.request.call_args.kwargs["data"]
        self.assertIn("FolderId=10", sent_body)
        self.assertIn("FolderTo=20", sent_body)
        self.assertIn("FileId=555", sent_body)


class SoapApiTests(unittest.TestCase):
    def test_auth_and_folders_tree_parsing(self):
        auth_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
            b"<s:Body><AuthResponse><AuthResult>"
            b"<status>Ok</status><token>tok1</token><hamsterId>99</hamsterId><name>demo</name>"
            b"</AuthResult></AuthResponse></s:Body></s:Envelope>"
        )
        folders_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
            b"<s:Body><FoldersResponse><FoldersResult>"
            b"<status>Ok</status>"
            b"<folder><id>0</id><name>root</name><folders>"
            b"<FolderInfo><id>5</id><name>Backup</name><folders/></FolderInfo>"
            b"</folders></folder>"
            b"</FoldersResult></FoldersResponse></s:Body></s:Envelope>"
        )
        http = MagicMock()
        http.request.side_effect = [
            HttpResponse(200, {}, auth_xml),
            HttpResponse(200, {}, folders_xml),
        ]
        soap = SoapApiClient("demo", "secret", http_client=http)
        auth_res = soap.auth()
        self.assertEqual(auth_res["token"], "tok1")
        tree = soap.get_folders_tree("0")
        self.assertEqual(tree["folders"][0]["name"], "Backup")
        self.assertEqual(tree["folders"][0]["id"], "5")


class ClientDatabaseOrganizerTests(unittest.TestCase):
    def _mock_client(self):
        client = ChomikManagerClient("demo", "secret")
        client._logged_in = True
        client.mobile.account_id = "42"
        client.mobile.account_name = "demo"
        client.web.logged_in = True

        # Rozmiary z Mobile API sa w KiB: 19763 KiB ~= 19.30 MB, 214496706 KiB ~= 204.56 GB
        pages = {
            "0": {
                "Folders": [{"Id": 10, "Name": "Backup"}],
                "Files": [{"FileId": 101, "FileName": "raport", "FileType": "pdf", "Size": 19763}],
                "IsNextPageAvailable": False,
            },
            "10": {
                "Folders": [],
                "Files": [
                    {"FileId": 102, "FileName": "raport", "FileType": "pdf", "Size": 19763},
                    {"FileId": 103, "FileName": "wakacje", "FileType": "jpg", "Size": 80000},
                    {"FileId": 104, "FileName": "archiwum", "FileType": "zip", "Size": 500000},
                ],
                "IsNextPageAvailable": False,
            },
        }
        client.mobile.list_folder_all = MagicMock(side_effect=lambda folder_id, account_id=None: pages[str(folder_id)])
        client.web.get_folder_web_metadata = MagicMock(
            return_value={
                "files": {
                    "101": {"date_iso": "2024-05-01 10:00"},
                    "102": {"date_iso": "2024-06-01 11:00"},
                    "103": {"date_iso": "2023-07-15 12:00"},
                },
                "summary": {"total_files": 4, "total_size_text": "600 MB", "total_size_bytes": 600 * 1024 * 1024},
            }
        )
        client.mobile.create_folder = MagicMock(return_value={"FolderId": "999"})
        client.mobile.move_items = MagicMock(return_value={})
        client.web.copy_file = MagicMock(return_value=True)
        return client

    def test_kib_size_conversion_and_transfer_units(self):
        client = self._mock_client()
        listing = client.list_folder("0", use_cache=False)
        self.assertEqual(listing.files[0].size_bytes, 19763 * 1024)
        self.assertEqual(format_size(listing.files[0].size_bytes), "19.30 MB")
        self.assertEqual(format_size(214496706 * 1024), "204.56 GB")

        client.mobile.account_info = MagicMock(return_value={"Transfer": 51200, "HasUnlimitedTransfer": False, "Points": 10})
        acc = client.get_account_info()
        self.assertEqual(format_size(acc["transfer_bytes"]), "50.00 MB")

    def test_path_helpers(self):
        self.assertEqual(normalize_path("/a/b/../c/"), "/a/c")
        self.assertEqual(split_path("/Backup/2024"), ["Backup", "2024"])

    def test_sync_import_search_and_duplicates(self):
        client = self._mock_client()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "test.db")
            db = ChomikDatabase(db_path)
            try:
                summary = db.sync_from_client(client)
                self.assertEqual(summary["folders_count"], 2)
                self.assertEqual(summary["files_count"], 4)

                pdfs = db.search(extension="pdf")
                self.assertEqual(len(pdfs), 2)
                self.assertEqual(pdfs[0]["uploaded_at"], "2024-05-01 10:00")

                dups = db.find_duplicates()
                self.assertEqual(len(dups), 1)
                self.assertEqual(dups[0]["name"], "raport.pdf")

                # Test importu CSV oraz TXT do bazy
                csv_path = os.path.join(tmp, "exp.csv")
                db.export_csv(csv_path)
                txt_path = os.path.join(tmp, "lista.txt")
                with open(txt_path, "w", encoding="utf-8") as h:
                    h.write("/Importowane/film.mp4 ; 150 MB ; 14 gru 25 20:00\n")

                imp_txt = db.import_file_list(txt_path)
                self.assertEqual(imp_txt["files_count"], 1)
                found_imp = db.search(query="film.mp4")
                self.assertEqual(len(found_imp), 1)
                self.assertEqual(found_imp[0]["uploaded_at"], "2025-12-14 20:00")
                self.assertEqual(found_imp[0]["size_bytes"], 150 * 1024 * 1024)

                imp_csv = db.import_file_list(csv_path, replace_existing=True)
                self.assertEqual(imp_csv["files_count"], 4)
            finally:
                db.close()

    def test_organizer_size_ranges_and_preview_count(self):
        ranges = parse_size_ranges("0-50MB, 51-100MB, 101-200MB, 201-300MB, 301-400MB, 401-1000MB")
        self.assertEqual(classify_size(19 * 1024 * 1024, ranges), "0-50MB")
        # 50.4 MB nie powinno wpasc w luke miedzy 50MB a 51MB
        self.assertEqual(classify_size(int(50.4 * 1024 * 1024), ranges), "51-100MB")
        self.assertEqual(classify_size(450 * 1024 * 1024, ranges), "401-1000MB")

        client = self._mock_client()
        org = ChomikOrganizer(client)
        preview = org.sort_folder("10", mode="size", size_ranges="0-50MB,51-100MB,401-1000MB", dry_run=True)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["total_files"], 3)
        self.assertEqual([g["target_folder_name"] for g in preview["plan"]], ["0-50MB", "51-100MB", "401-1000MB"])
        client.mobile.move_items.assert_not_called()

        applied = org.sort_folder("10", mode="size", size_ranges="0-50MB,51-100MB,401-1000MB", dry_run=False)
        self.assertEqual(applied["moved_files"], 3)

    def test_copy_folder_recursive_copies_each_file_individually(self):
        client = self._mock_client()
        client.create_folder = MagicMock(side_effect=["1000"])
        res = client.copy_folder_recursive("10", "0", new_name="Backup_kopia")
        self.assertEqual(res["copied_files"], 3)
        self.assertEqual(client.web.copy_file.call_count, 3)

    def test_classification_and_year(self):
        self.assertEqual(classify_extension("PDF"), "Dokumenty")
        self.assertEqual(classify_extension("mp3"), "Muzyka")
        self.assertEqual(extract_year("2022-11-05 12:00"), "2022")


if __name__ == "__main__":
    unittest.main()
