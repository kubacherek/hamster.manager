"""Klient SOAP API ChomikBox (box.chomikuj.pl/services/ChomikBoxService.svc) w Pythonie 3.

Zmodernizowana wersja logiki ze starego skryptu SOAP (Auth, Folders, AddFolder,
RemoveFolder, Download, UploadToken + wznawianie wysylania).
"""

import hashlib
import os
import re
import socket
import xml.etree.ElementTree as ET

from .errors import ApiRequestError, AuthError, ChomikError
from .http_client import StdlibHttpClient

SOAP_URL = "https://box.chomikuj.pl/services/ChomikBoxService.svc"
SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
CHOMIK_NS = "http://chomikuj.pl/"
SOAP_CLIENT_NAME = "chomikbox"
SOAP_CLIENT_VERSION = "2.0.8.2"


def _local_name(tag):
    return tag.rsplit("}", 1)[-1]


def _child(node, name):
    for child in list(node):
        if _local_name(child.tag) == name:
            return child
    return None


def _child_text(node, name):
    ch = _child(node, name)
    return ch.text if ch is not None and ch.text is not None else ""


def _find_text(node, name):
    for elem in node.iter():
        if _local_name(elem.tag) == name:
            return elem.text
    return None


def _el(name, text=None):
    elem = ET.Element(name)
    if text is not None:
        elem.text = str(text)
    return elem


class SoapApiClient:
    """Klient ChomikBoxService.svc (SOAP)."""

    def __init__(self, username, password, http_client=None, debug=False, debug_hook=None):
        self.username = username
        self.password = password
        self.http = http_client or StdlibHttpClient(use_cookies=True)
        self.debug = debug
        self.debug_hook = debug_hook
        self.token = ""
        self.hamster_id = ""
        self.account_name = ""

    def _log(self, msg):
        if self.debug and self.debug_hook:
            self.debug_hook(msg)

    def _request(self, action, payload):
        envelope = ET.Element(
            f"{{{SOAP_NS}}}Envelope",
            {f"{{{SOAP_NS}}}encodingStyle": "http://schemas.xmlsoap.org/soap/encoding/"},
        )
        body = ET.SubElement(envelope, f"{{{SOAP_NS}}}Body")
        body.append(payload)
        xml_bytes = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)

        headers = {
            "SOAPAction": f"http://chomikuj.pl/IChomikBoxService/{action}",
            "Content-Type": "text/xml;charset=utf-8",
            "Accept-Encoding": "gzip",
            "Accept-Language": "pl-PL,en,*",
            "User-Agent": "Mozilla/5.0",
            "Host": "box.chomikuj.pl",
        }
        self._log(f"SOAP {action}")
        resp = self.http.request("POST", SOAP_URL, headers=headers, data=xml_bytes)
        if not resp.ok:
            raise ApiRequestError(resp.status_code, None, f"SOAP HTTP {resp.status_code}", resp.text)
        try:
            return ET.fromstring(resp.content)
        except ET.ParseError as exc:
            raise ChomikError(f"Nieprawidlowy XML w odpowiedzi SOAP ({action}): {exc}") from exc

    def auth(self):
        """Logowanie przez ChomikBox SOAP Auth."""
        payload = ET.Element("Auth", {"xmlns": CHOMIK_NS})
        payload.append(_el("name", self.username))
        payload.append(_el("passHash", hashlib.md5(self.password.encode("utf-8")).hexdigest()))
        payload.append(_el("ver", "4"))
        client = ET.SubElement(payload, "client")
        client.append(_el("name", SOAP_CLIENT_NAME))
        client.append(_el("version", SOAP_CLIENT_VERSION))

        root = self._request("Auth", payload)
        status = (_find_text(root, "status") or "").strip()
        if status.upper() != "OK":
            raise AuthError(f"Blad logowania SOAP: {status or 'nieznany'}")

        self.token = _find_text(root, "token") or ""
        self.hamster_id = _find_text(root, "hamsterId") or ""
        self.account_name = _find_text(root, "name") or self.username
        if not self.token:
            raise AuthError("SOAP Auth nie zwrocil tokenu sesji.")
        return {"token": self.token, "hamster_id": self.hamster_id, "account_name": self.account_name}

    def ensure_auth(self):
        if not self.token:
            self.auth()

    def _parse_folder_node(self, node):
        folder_id = _child_text(node, "id") or "0"
        name = _child_text(node, "name")
        subfolders = []
        folders_el = _child(node, "folders")
        if folders_el is not None:
            for child in list(folders_el):
                if _local_name(child.tag) == "FolderInfo":
                    subfolders.append(self._parse_folder_node(child))
        return {
            "id": str(folder_id),
            "name": name,
            "folders": subfolders,
        }

    def get_folders_tree(self, folder_id="0", depth=0):
        """Pobiera drzewo katalogow jednym zapytaniem SOAP (depth=0 zwraca calosc)."""
        self.ensure_auth()
        payload = ET.Element("Folders", {"xmlns": CHOMIK_NS})
        payload.append(_el("token", self.token))
        payload.append(_el("hamsterId", self.hamster_id))
        payload.append(_el("folderId", str(folder_id)))
        payload.append(_el("depth", str(depth)))

        root = self._request("Folders", payload)
        status = (_find_text(root, "status") or "").strip()
        if status.upper() != "OK":
            raise ChomikError(f"SOAP Folders blad: {status}")

        for elem in root.iter():
            if _local_name(elem.tag) == "folder":
                return self._parse_folder_node(elem)
        return {"id": str(folder_id), "name": "", "folders": []}

    def add_folder(self, parent_id, name):
        self.ensure_auth()
        payload = ET.Element("AddFolder", {"xmlns": CHOMIK_NS})
        payload.append(_el("token", self.token))
        payload.append(_el("newFolderId", str(parent_id)))
        payload.append(_el("name", name))

        root = self._request("AddFolder", payload)
        status = (_find_text(root, "status") or "").strip()
        if status.upper() != "OK":
            err = _find_text(root, "errorMessage") or status
            if err == "NameExistsAtDestination":
                return True
            raise ChomikError(f"SOAP AddFolder blad: {err}")
        return True

    def remove_folder(self, folder_id, force=True):
        self.ensure_auth()
        payload = ET.Element("RemoveFolder", {"xmlns": CHOMIK_NS})
        payload.append(_el("token", self.token))
        payload.append(_el("folderId", str(folder_id)))
        payload.append(_el("force", "1" if force else "0"))

        root = self._request("RemoveFolder", payload)
        status = (_find_text(root, "status") or "").strip()
        if status.upper() != "OK":
            raise ChomikError(f"SOAP RemoveFolder blad: {status}")
        return True

    def download(self, req_id, agreement_name=None, cost=None):
        """Zwraca liste plikow i linki bezposrednie z SOAP Download."""
        self.ensure_auth()
        payload = ET.Element("Download", {"xmlns": CHOMIK_NS})
        payload.append(_el("token", self.token))
        seq = ET.SubElement(payload, "sequence")
        seq.append(_el("stamp", "0"))
        seq.append(_el("part", "0"))
        seq.append(_el("count", "1"))
        payload.append(_el("disposition", "download"))
        list_el = ET.SubElement(payload, "list")
        entry = ET.SubElement(list_el, "DownloadReqEntry")
        entry.append(_el("id", str(req_id)))
        if agreement_name is not None:
            agr_wrap = ET.SubElement(entry, "agreementInfo")
            agr = ET.SubElement(agr_wrap, "AgreementInfo")
            agr.append(_el("name", agreement_name))
            if cost is not None:
                agr.append(_el("cost", cost))

        root = self._request("Download", payload)
        status = (_find_text(root, "status") or "").strip()
        if status.upper() != "OK":
            raise ChomikError(f"SOAP Download blad ({req_id}): {status}")

        for elem in root.iter():
            if _local_name(elem.tag) == "DownloadFolder":
                files = []
                files_node = _child(elem, "files")
                if files_node is not None:
                    for fe in list(files_node):
                        if _local_name(fe.tag) != "FileEntry":
                            continue
                        files.append(
                            {
                                "id": _child_text(fe, "id"),
                                "real_id": _child_text(fe, "realId"),
                                "name": _child_text(fe, "name"),
                                "size": int(_child_text(fe, "size") or 0),
                                "url": _child_text(fe, "url") or None,
                            }
                        )
                return {
                    "id": _child_text(elem, "id") or "0",
                    "owner_id": _child_text(elem, "hamsterId"),
                    "owner_name": _child_text(elem, "hamsterName"),
                    "name": _child_text(elem, "name"),
                    "global_id": _child_text(elem, "globalId"),
                    "files": files,
                }
        return {"id": "0", "owner_id": "", "owner_name": "", "name": "", "global_id": str(req_id), "files": []}

    def get_upload_token(self, folder_id, filename):
        self.ensure_auth()
        payload = ET.Element("UploadToken", {"xmlns": CHOMIK_NS})
        payload.append(_el("token", self.token))
        payload.append(_el("folderId", str(folder_id)))
        payload.append(_el("fileName", filename))

        root = self._request("UploadToken", payload)
        status = (_find_text(root, "status") or "").strip()
        if status.upper() != "OK":
            raise ChomikError(f"SOAP UploadToken blad: {status}")

        key = _find_text(root, "key") or ""
        stamp = _find_text(root, "stamp") or ""
        server_raw = _find_text(root, "server") or ""
        host, _, port = server_raw.partition(":")
        return {
            "key": key,
            "stamp": stamp,
            "host": host,
            "port": int(port or 80),
        }

    def upload_file(self, filepath, folder_id, remote_name=None, progress_callback=None):
        """Wysyla plik za pomoca protokolu ChomikBox UploadToken + multipart/mixed."""
        self.ensure_auth()
        filename = remote_name or os.path.basename(filepath)
        info = self.get_upload_token(folder_id, filename)
        size = os.path.getsize(filepath)

        boundary = f"--!CHB{info['stamp']}"
        part_header = (
            f"{boundary}\r\nname=\"chomik_id\"\r\nContent-Type: text/plain\r\n\r\n{self.hamster_id}\r\n"
            f"{boundary}\r\nname=\"folder_id\"\r\nContent-Type: text/plain\r\n\r\n{folder_id}\r\n"
            f"{boundary}\r\nname=\"key\"\r\nContent-Type: text/plain\r\n\r\n{info['key']}\r\n"
            f"{boundary}\r\nname=\"time\"\r\nContent-Type: text/plain\r\n\r\n{info['stamp']}\r\n"
            f"{boundary}\r\nname=\"client\"\r\nContent-Type: text/plain\r\n\r\n{SOAP_CLIENT_NAME}-{SOAP_CLIENT_VERSION}\r\n"
            f"{boundary}\r\nname=\"locale\"\r\nContent-Type: text/plain\r\n\r\nPL\r\n"
            f"{boundary}\r\nname=\"file\"; filename=\"{filename}\"\r\n\r\n"
        ).encode("utf-8")
        part_tail = f"\r\n{boundary}--\r\n\r\n".encode("utf-8")
        content_length = len(part_header) + size + len(part_tail)

        http_header = (
            f"POST /file/ HTTP/1.0\r\n"
            f"Content-Type: multipart/mixed; boundary={boundary[2:]}\r\n"
            f"Host: {info['host']}:{info['port']}\r\n"
            f"Content-Length: {content_length}\r\n\r\n"
        ).encode("utf-8")

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(35)
        try:
            ip = socket.gethostbyname_ex(info["host"])[2][0]
            sock.connect((ip, info["port"]))
            sock.sendall(http_header + part_header)

            sent = 0
            with open(filepath, "rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    sock.sendall(chunk)
                    sent += len(chunk)
                    if progress_callback:
                        progress_callback(sent, size)
            sock.sendall(part_tail)

            resp = b""
            while True:
                tmp = sock.recv(1024)
                if not tmp:
                    break
                resp += tmp
                if b"/>" in resp:
                    break
        finally:
            sock.close()

        resp_text = resp.decode("utf-8", errors="replace")
        if '<resp res="1" fileid=' in resp_text:
            m = re.search(r'fileid="([^"]+)"', resp_text)
            return m.group(1) if m else True
        err_match = re.search(r'errorMessage="([^"]*)"', resp_text)
        raise ChomikError(f"SOAP upload nie powiodl sie: {err_match.group(1) if err_match else resp_text}")
