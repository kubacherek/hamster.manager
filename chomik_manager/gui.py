"""Graficzny menedzer plikow chomikuj.pl oparty na Tkinter (biblioteka standardowa Pythona)."""

import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .client import ChomikManagerClient
from .database import ChomikDatabase, format_size
from .organizer import DEFAULT_SIZE_RANGES, ChomikOrganizer


class FolderPickerDialog(simpledialog.Dialog):
    """Okno wyboru docelowego folderu z drzewa konta."""

    def __init__(self, parent, title, client):
        self.client = client
        self.selected_folder_id = None
        self.selected_path = None
        self._node_map = {}
        super().__init__(parent, title=title)

    def body(self, master):
        ttk.Label(master, text="Wybierz folder docelowy:").pack(anchor="w", pady=(0, 6))
        self.tree = ttk.Treeview(master, show="tree", height=16)
        self.tree.pack(fill="both", expand=True)
        root_node = self.tree.insert("", "end", text="/ (glowny)", open=True)
        self._node_map[root_node] = ("0", "/")
        self._load_children(root_node, "0", "/")
        self.tree.bind("<<TreeviewOpen>>", self._on_open)
        return self.tree

    def _load_children(self, node_id, folder_id, path):
        for child in self.tree.get_children(node_id):
            self.tree.delete(child)
        listing = self.client.list_folder(folder_id, use_cache=True, include_web_meta=False)
        for sub in listing.folders:
            sub_path = f"{path.rstrip('/')}/{sub.name}" if path != "/" else f"/{sub.name}"
            item = self.tree.insert(node_id, "end", text=sub.name)
            self._node_map[item] = (sub.folder_id, sub_path)
            self.tree.insert(item, "end", text="...")

    def _on_open(self, _event):
        sel = self.tree.focus()
        if sel in self._node_map:
            fid, path = self._node_map[sel]
            self._load_children(sel, fid, path)

    def apply(self):
        sel = self.tree.focus()
        if sel in self._node_map:
            self.selected_folder_id, self.selected_path = self._node_map[sel]


class OrganizeFolderDialog(simpledialog.Dialog):
    """Okno wyboru trybu porzadkowania folderu oraz przedzialow rozmiaru."""

    def __init__(self, parent, folder_path):
        self.folder_path = folder_path
        self.result_mode = None
        self.result_ranges = None
        super().__init__(parent, title="Uporządkuj folder")

    def body(self, master):
        ttk.Label(master, text=f"Folder: {self.folder_path}", font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 8))
        ttk.Label(master, text="Wybierz kryterium porządkowania:").pack(anchor="w")

        self.mode_var = tk.StringVar(value="category")
        modes = [
            ("category", "Według kategorii (Dokumenty, Obrazy, Wideo, Muzyka, Archiwa, Ebooki...)"),
            ("extension", "Według rozszerzenia pliku (PDF, JPG, MP4, ZIP...)"),
            ("year", "Według roku dodania (2024, 2025, 2026...)"),
            ("size", "Według przedziałów rozmiaru (np. 0-50MB, 51-100MB...)"),
        ]
        for val, label in modes:
            ttk.Radiobutton(
                master,
                text=label,
                value=val,
                variable=self.mode_var,
                command=self._toggle_ranges,
            ).pack(anchor="w", pady=2)

        self.ranges_frame = ttk.LabelFrame(master, text="Przedziały rozmiaru (jeden w linii)", padding=6)
        self.ranges_frame.pack(fill="both", expand=True, pady=(8, 4))

        ttk.Label(
            self.ranges_frame,
            text="Formaty: 0-50MB, 51-100MB, 401-1000MB, 1000+MB, 50MB_less, 1-2GB",
        ).pack(anchor="w", pady=(0, 4))

        self.ranges_text = tk.Text(self.ranges_frame, width=48, height=8)
        self.ranges_text.insert("1.0", "\n".join(DEFAULT_SIZE_RANGES))
        self.ranges_text.pack(fill="both", expand=True)

        self._toggle_ranges()
        return self.ranges_text

    def _toggle_ranges(self):
        state = "normal" if self.mode_var.get() == "size" else "disabled"
        self.ranges_text.configure(state=state)

    def apply(self):
        self.result_mode = self.mode_var.get()
        if self.result_mode == "size":
            self.result_ranges = self.ranges_text.get("1.0", "end").strip()


class ChomikManagerGUI:
    """Pelny dwupanelowy menedzer plikow chomikuj.pl + baza SQLite."""

    def __init__(self, root, db_path="chomik_index.db", initial_user=""):
        self.root = root
        self.root.title("ChomikManager - Menedżer i Organizator Plików")
        self.root.geometry("1260x790")

        self.db_path = db_path
        self.db = ChomikDatabase(db_path)
        self.client = None
        self.organizer = None

        self.current_folder_id = "0"
        self.current_path = "/"
        self._tree_nodes = {}  # tree_iid -> (folder_id, path)
        self._current_files = {}  # tree_iid -> RemoteFile
        self._sort_col = "name"
        self._sort_reverse = False

        self._build_ui(initial_user)

    def _build_ui(self, initial_user):
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill="x")

        ttk.Label(top, text="Login:").pack(side="left")
        self.user_var = tk.StringVar(value=initial_user or os.environ.get("CHOMIK_USER", ""))
        ttk.Entry(top, textvariable=self.user_var, width=20).pack(side="left", padx=(4, 10))

        ttk.Label(top, text="Hasło:").pack(side="left")
        self.pass_var = tk.StringVar(value=os.environ.get("CHOMIK_PASS", ""))
        ttk.Entry(top, textvariable=self.pass_var, show="*", width=20).pack(side="left", padx=(4, 10))

        ttk.Button(top, text="Zaloguj", command=self._on_login).pack(side="left", padx=(0, 12))
        self.account_label = ttk.Label(top, text="Niezalogowany")
        self.account_label.pack(side="left", fill="x", expand=True)

        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=8, pady=(0, 4))

        self.explorer_tab = ttk.Frame(self.tabs)
        self.db_tab = ttk.Frame(self.tabs)
        self.tabs.add(self.explorer_tab, text="Eksplorator chomikuj.pl")
        self.tabs.add(self.db_tab, text="Baza danych (SQLite) i Duplikaty")

        self._build_explorer_tab()
        self._build_db_tab()

        status_frame = ttk.Frame(self.root, padding=(8, 4))
        status_frame.pack(fill="x")
        self.status_var = tk.StringVar(value="Gotowy.")
        ttk.Label(status_frame, textvariable=self.status_var).pack(side="left")

    def _build_explorer_tab(self):
        toolbar = ttk.Frame(self.explorer_tab, padding=6)
        toolbar.pack(fill="x")

        ttk.Button(toolbar, text="Odśwież", command=self._refresh_current).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Nowy folder", command=self._new_folder).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Zmień nazwę", command=self._rename_selected).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Przenieś...", command=self._move_selected).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Kopiuj...", command=self._copy_selected).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Kopiuj folder...", command=self._copy_current_folder).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Usuń", command=self._delete_selected).pack(side="left", padx=2)
        ttk.Separator(toolbar, orient="vertical").pack(side="left", fill="y", padx=6)
        ttk.Button(toolbar, text="Uporządkuj folder...", command=self._sort_current_folder).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Wyślij plik", command=self._upload_file).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Pobierz", command=self._download_selected).pack(side="left", padx=2)

        ttk.Label(toolbar, text="Filtr:").pack(side="right", padx=(6, 2))
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *_: self._render_current_files())
        ttk.Entry(toolbar, textvariable=self.filter_var, width=22).pack(side="right")

        # Pasek podsumowania biezacego folderu
        summary_frame = ttk.Frame(self.explorer_tab, padding=(8, 2))
        summary_frame.pack(fill="x")
        self.folder_summary_var = tk.StringVar(value="Wybierz folder po lewej, aby zobaczyć podsumowanie i pliki.")
        ttk.Label(summary_frame, textvariable=self.folder_summary_var, font=("Segoe UI", 9, "bold")).pack(side="left")

        paned = ttk.PanedWindow(self.explorer_tab, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=6, pady=(2, 6))

        left = ttk.Frame(paned, width=300)
        right = ttk.Frame(paned)
        paned.add(left, weight=1)
        paned.add(right, weight=3)

        self.folder_tree = ttk.Treeview(left, show="tree")
        tree_scroll = ttk.Scrollbar(left, orient="vertical", command=self.folder_tree.yview)
        self.folder_tree.configure(yscrollcommand=tree_scroll.set)
        self.folder_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")
        self.folder_tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.folder_tree.bind("<<TreeviewOpen>>", self._on_tree_expand)

        cols = ("name", "ext", "size", "date", "file_id")
        self.file_table = ttk.Treeview(right, columns=cols, show="headings", selectmode="extended")
        self.file_table.heading("name", text="Nazwa pliku", command=lambda: self._sort_table("name"))
        self.file_table.heading("ext", text="Typ", command=lambda: self._sort_table("ext"))
        self.file_table.heading("size", text="Rozmiar", command=lambda: self._sort_table("size"))
        self.file_table.heading("date", text="Data dodania", command=lambda: self._sort_table("date"))
        self.file_table.heading("file_id", text="ID", command=lambda: self._sort_table("file_id"))
        self.file_table.column("name", width=440)
        self.file_table.column("ext", width=70, anchor="center")
        self.file_table.column("size", width=110, anchor="e")
        self.file_table.column("date", width=140, anchor="center")
        self.file_table.column("file_id", width=105, anchor="e")

        tbl_scroll = ttk.Scrollbar(right, orient="vertical", command=self.file_table.yview)
        self.file_table.configure(yscrollcommand=tbl_scroll.set)
        self.file_table.pack(side="left", fill="both", expand=True)
        tbl_scroll.pack(side="right", fill="y")

    def _build_db_tab(self):
        bar = ttk.Frame(self.db_tab, padding=6)
        bar.pack(fill="x")

        ttk.Button(bar, text="Skanuj całe konto do SQLite", command=self._sync_db).pack(side="left", padx=3)
        ttk.Button(bar, text="Importuj listę (CSV/JSON/TXT)", command=self._import_db).pack(side="left", padx=3)
        ttk.Button(bar, text="Statystyki", command=self._show_stats).pack(side="left", padx=3)
        ttk.Button(bar, text="Znajdź duplikaty", command=self._show_duplicates).pack(side="left", padx=3)
        ttk.Button(bar, text="Przenieś duplikaty do /_Duplikaty", command=self._cleanup_duplicates).pack(side="left", padx=3)
        ttk.Button(bar, text="Eksport CSV", command=lambda: self._export_db("csv")).pack(side="left", padx=3)
        ttk.Button(bar, text="Eksport JSON", command=lambda: self._export_db("json")).pack(side="left", padx=3)

        search_bar = ttk.Frame(self.db_tab, padding=(6, 0, 6, 6))
        search_bar.pack(fill="x")
        ttk.Label(search_bar, text="Szukaj nazwy/ścieżki:").pack(side="left")
        self.db_query_var = tk.StringVar()
        ttk.Entry(search_bar, textvariable=self.db_query_var, width=32).pack(side="left", padx=4)
        ttk.Label(search_bar, text="Rozszerzenie:").pack(side="left", padx=(8, 2))
        self.db_ext_var = tk.StringVar()
        ttk.Entry(search_bar, textvariable=self.db_ext_var, width=10).pack(side="left", padx=4)
        ttk.Button(search_bar, text="Szukaj w bazie", command=self._search_db).pack(side="left", padx=6)

        cols = ("full_path", "ext", "size", "date", "file_id")
        self.db_table = ttk.Treeview(self.db_tab, columns=cols, show="headings")
        self.db_table.heading("full_path", text="Pełna ścieżka")
        self.db_table.heading("ext", text="Typ")
        self.db_table.heading("size", text="Rozmiar")
        self.db_table.heading("date", text="Data dodania")
        self.db_table.heading("file_id", text="ID")
        self.db_table.column("full_path", width=680)
        self.db_table.column("ext", width=70, anchor="center")
        self.db_table.column("size", width=110, anchor="e")
        self.db_table.column("date", width=135, anchor="center")
        self.db_table.column("file_id", width=105, anchor="e")

        db_scroll = ttk.Scrollbar(self.db_tab, orient="vertical", command=self.db_table.yview)
        self.db_table.configure(yscrollcommand=db_scroll.set)
        self.db_table.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=(0, 6))
        db_scroll.pack(side="right", fill="y", padx=(0, 6), pady=(0, 6))

    # --- Pomocnicze watki ---

    def _set_status(self, text):
        self.root.after(0, lambda t=text: self.status_var.set(t))

    def _run_async(self, status_text, work_fn, done_fn=None):
        self.status_var.set(status_text)

        def runner():
            try:
                res = work_fn()
                self.root.after(0, lambda: self._on_async_ok(res, done_fn))
            except Exception as exc:
                self.root.after(0, lambda err=exc: self._on_async_err(err))

        threading.Thread(target=runner, daemon=True).start()

    def _on_async_ok(self, res, done_fn):
        self.status_var.set("Gotowy.")
        if done_fn:
            done_fn(res)

    def _on_async_err(self, exc):
        self.status_var.set(f"Błąd: {exc}")
        messagebox.showerror("Błąd", str(exc))

    def _require_login(self):
        if not self.client:
            messagebox.showwarning("Brak sesji", "Najpierw zaloguj się do chomikuj.pl.")
            return False
        return True

    # --- Logowanie i eksplorator ---

    def _on_login(self):
        user = self.user_var.get().strip()
        pwd = self.pass_var.get()
        if not user or not pwd:
            messagebox.showwarning("Dane logowania", "Podaj login i hasło.")
            return

        def pw_prompt(kind, identifier):
            res = {"val": None}
            ev = threading.Event()
            self.root.after(
                0,
                lambda: (
                    res.__setitem__("val", simpledialog.askstring("Hasło", f"Podaj hasło ({kind}: {identifier}):", show="*")),
                    ev.set(),
                ),
            )
            ev.wait()
            return res["val"]

        def do_login():
            cli = ChomikManagerClient(user, pwd, password_provider=pw_prompt)
            cli.login()
            acc = cli.get_account_info()
            root_listing = cli.list_folder("0", use_cache=False, include_web_meta=True)
            return cli, acc, root_listing

        def on_done(res):
            cli, acc, root_listing = res
            self.client = cli
            self.organizer = ChomikOrganizer(cli)
            if acc["has_unlimited_transfer"]:
                unl = "Bez limitu"
            elif acc.get("balance_info"):
                unl = acc["balance_info"].replace("Dostępny transfer:", "").strip()
            else:
                unl = format_size(acc["transfer_bytes"])
            self.account_label.config(
                text=f"Konto: {acc['account_name']} (ID {acc['account_id']}) | Transfer: {unl} | Punkty: {acc['points']}"
            )
            self._populate_root_tree(root_listing)

        self._run_async("Logowanie do chomikuj.pl...", do_login, on_done)

    def _populate_root_tree(self, root_listing):
        self.folder_tree.delete(*self.folder_tree.get_children())
        self._tree_nodes.clear()
        root_iid = self.folder_tree.insert("", "end", text="/ (główny)", open=True)
        self._tree_nodes[root_iid] = ("0", "/")
        self._fill_tree_children(root_iid, "0", "/", root_listing)
        self.folder_tree.selection_set(root_iid)
        self._display_listing("0", "/", root_listing)

    def _fill_tree_children(self, parent_iid, _folder_id, parent_path, listing):
        for ch in self.folder_tree.get_children(parent_iid):
            self.folder_tree.delete(ch)
        for sub in listing.folders:
            sub_path = f"{parent_path.rstrip('/')}/{sub.name}" if parent_path != "/" else f"/{sub.name}"
            label = f"{sub.name} [HASŁO]" if sub.has_password else sub.name
            iid = self.folder_tree.insert(parent_iid, "end", text=label)
            self._tree_nodes[iid] = (sub.folder_id, sub_path)
            self.folder_tree.insert(iid, "end", text="...")

    def _on_tree_expand(self, _event):
        if not self.client:
            return
        iid = self.folder_tree.focus()
        if iid not in self._tree_nodes:
            return
        fid, path = self._tree_nodes[iid]
        self._run_async(
            f"Ładowanie podfolderów {path}...",
            lambda: self.client.list_folder(fid, use_cache=True, include_web_meta=False),
            lambda listing: self._fill_tree_children(iid, fid, path, listing),
        )

    def _on_tree_select(self, _event):
        if not self.client:
            return
        iid = self.folder_tree.focus()
        if iid not in self._tree_nodes:
            return
        fid, path = self._tree_nodes[iid]
        self._run_async(
            f"Wczytywanie {path}...",
            lambda: self.client.list_folder(fid, use_cache=False, include_web_meta=True),
            lambda listing: self._display_listing(fid, path, listing),
        )

    def _refresh_current(self):
        if not self._require_login():
            return
        self._run_async(
            f"Odświeżanie {self.current_path}...",
            lambda: self.client.list_folder(self.current_folder_id, use_cache=False, include_web_meta=True),
            lambda listing: self._display_listing(self.current_folder_id, self.current_path, listing),
        )

    def _display_listing(self, fid, path, listing):
        self.current_folder_id = fid
        self.current_path = path
        self._last_listing = listing
        s = listing.summary or {}
        d_folders = s.get("direct_folders_count", len(listing.folders))
        d_files = s.get("direct_files_count", len(listing.files))
        d_size = format_size(s.get("direct_files_bytes", sum(f.size_bytes for f in listing.files)))
        text = f"Folder: {path}  |  Bezpośrednio: {d_folders} podfolderów, {d_files} plików ({d_size})"
        if s.get("tree_files_count") is not None:
            tree_sz = s.get("tree_size_text") or format_size(s.get("tree_size_bytes", 0))
            text += f"  |  Cały folder (z podfolderami wg strony): {s['tree_files_count']} plików ({tree_sz})"
        self.folder_summary_var.set(text)
        self._render_current_files()

    def _sort_table(self, col):
        if self._sort_col == col:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_col = col
            self._sort_reverse = False
        self._render_current_files()

    def _render_current_files(self):
        listing = getattr(self, "_last_listing", None)
        if not listing:
            return
        flt = self.filter_var.get().strip().lower()
        items = [f for f in listing.files if not flt or flt in f.name.lower()]

        key_map = {
            "name": lambda f: f.name.lower(),
            "ext": lambda f: f.extension.lower(),
            "size": lambda f: f.size_bytes,
            "date": lambda f: f.date or "",
            "file_id": lambda f: int(f.file_id) if str(f.file_id).isdigit() else 0,
        }
        items.sort(key=key_map.get(self._sort_col, key_map["name"]), reverse=self._sort_reverse)

        self.file_table.delete(*self.file_table.get_children())
        self._current_files.clear()
        for f in items:
            iid = self.file_table.insert(
                "",
                "end",
                values=(f.name, f.extension.upper(), format_size(f.size_bytes), f.date or "-", f.file_id),
            )
            self._current_files[iid] = f

    def _selected_files(self):
        return [self._current_files[iid] for iid in self.file_table.selection() if iid in self._current_files]

    # --- Akcje na plikach i folderach ---

    def _new_folder(self):
        if not self._require_login():
            return
        name = simpledialog.askstring("Nowy folder", f"Nazwa nowego folderu w '{self.current_path}':")
        if not name:
            return
        self._run_async(
            f"Tworzenie folderu {name}...",
            lambda: self.client.create_folder(name, parent_id=self.current_folder_id),
            lambda _: self._refresh_current(),
        )

    def _rename_selected(self):
        if not self._require_login():
            return
        files = self._selected_files()
        if len(files) == 1:
            f = files[0]
            new_name = simpledialog.askstring("Zmień nazwę pliku", "Nowa nazwa (bez rozszerzenia):", initialvalue=f.base_name)
            if not new_name:
                return
            self._run_async(
                "Zmiana nazwy pliku...",
                lambda: self.client.rename_file(f.file_id, new_name, folder_id=self.current_folder_id, keep_extension=False),
                lambda _: self._refresh_current(),
            )
            return

        if self.current_folder_id != "0":
            new_name = simpledialog.askstring("Zmień nazwę bieżącego folderu", "Nowa nazwa folderu:", initialvalue=os.path.basename(self.current_path))
            if not new_name:
                return
            self._run_async(
                "Zmiana nazwy folderu...",
                lambda: self.client.rename_folder(self.current_folder_id, new_name),
                lambda _: self._refresh_current(),
            )

    def _move_selected(self):
        if not self._require_login():
            return
        files = self._selected_files()
        if not files:
            messagebox.showinfo("Przenoszenie", "Zaznacz przynajmniej jeden plik na liście.")
            return
        dlg = FolderPickerDialog(self.root, "Przenieś pliki do...", self.client)
        if not dlg.selected_folder_id:
            return
        fids = [f.file_id for f in files]
        self._run_async(
            f"Przenoszenie {len(fids)} plików...",
            lambda: self.client.move_items(self.current_folder_id, dlg.selected_folder_id, file_ids=fids),
            lambda _: self._refresh_current(),
        )

    def _copy_selected(self):
        if not self._require_login():
            return
        files = self._selected_files()
        if not files:
            messagebox.showinfo("Kopiowanie", "Zaznacz przynajmniej jeden plik na liście.")
            return
        dlg = FolderPickerDialog(self.root, "Kopiuj pliki do...", self.client)
        if not dlg.selected_folder_id:
            return

        total = len(files)

        def do_copy():
            for idx, f in enumerate(files, start=1):
                self._set_status(f"Kopiowanie pliku {idx}/{total}: {f.name}...")
                self.client.copy_file(
                    f.file_id,
                    dlg.selected_folder_id,
                    source_folder_id=self.current_folder_id,
                )
            return total

        self._run_async(
            f"Kopiowanie {total} plików po kolei...",
            do_copy,
            lambda n: messagebox.showinfo("Kopiowanie", f"Skopiowano {n} plików do '{dlg.selected_path}'."),
        )

    def _copy_current_folder(self):
        if not self._require_login() or self.current_folder_id == "0":
            messagebox.showinfo("Kopiowanie folderu", "Wybierz podfolder (nie główny '/') po lewej stronie.")
            return
        dlg = FolderPickerDialog(self.root, "Wybierz folder nadrzędny dla kopii", self.client)
        if not dlg.selected_folder_id:
            return
        new_name = simpledialog.askstring(
            "Nazwa kopii folderu",
            "Uwaga: Chomikuj nie pozwala skopiować całego folderu jednym kliknięciem.\n"
            "Program utworzy strukturę podfolderów i skopiuje wszystkie pliki pojedynczo.\n\n"
            "Nazwa nowego folderu:",
            initialvalue=os.path.basename(self.current_path) + "_kopia",
        )
        if not new_name:
            return

        def on_prog(done, total, fname, _dest_id):
            self._set_status(f"Kopiowanie folderu: plik {done}/{total} ({fname})...")

        self._run_async(
            f"Skanowanie i kopiowanie folderu {self.current_path}...",
            lambda: self.client.copy_folder_recursive(
                self.current_folder_id,
                dlg.selected_folder_id,
                new_name=new_name,
                progress_callback=on_prog,
            ),
            lambda r: messagebox.showinfo(
                "Kopiowanie zakończone",
                f"Utworzono folderów: {r['created_folders']}\nSkopiowano plików: {r['copied_files']}/{r['total_files']}",
            ),
        )

    def _delete_selected(self):
        if not self._require_login():
            return
        files = self._selected_files()
        if not files:
            return
        if not messagebox.askyesno("Potwierdzenie", f"Czy na pewno trwale usunąć {len(files)} zaznaczonych plików?"):
            return
        fids = [f.file_id for f in files]
        self._run_async(
            f"Usuwanie {len(fids)} plików...",
            lambda: self.client.delete_items(file_ids=fids, parent_folder_id=self.current_folder_id),
            lambda _: self._refresh_current(),
        )

    def _sort_current_folder(self):
        if not self._require_login():
            return
        dlg = OrganizeFolderDialog(self.root, self.current_path)
        if not dlg.result_mode:
            return
        mode = dlg.result_mode
        ranges = dlg.result_ranges

        def preview():
            return self.organizer.sort_folder(
                self.current_folder_id,
                mode=mode,
                size_ranges=ranges,
                dry_run=True,
            )

        def after_preview(res):
            total_files = res["total_files"]
            if total_files == 0:
                messagebox.showinfo("Uporządkuj folder", "Folder nie zawiera żadnych plików do posortowania.")
                return
            lines = [
                f"• {g['target_folder_name']}: {g['count']} plików ({format_size(g['total_bytes'])})"
                for g in res["plan"]
            ]
            summary_head = (
                f"Łącznie plików do posortowania w całości: {total_files} ({format_size(res['total_bytes'])})\n"
                f"Liczba folderów docelowych: {len(res['plan'])}\n\n"
            )
            msg = summary_head + "\n".join(lines[:30])
            if len(lines) > 30:
                msg += f"\n... oraz jeszcze {len(lines) - 30} folderów."
            msg += "\n\nCzy zastosować te zmiany i przenieść pliki?"
            if messagebox.askyesno("Podgląd porządkowania folderu", msg):
                self._run_async(
                    f"Porządkowanie {total_files} plików...",
                    lambda: self.organizer.sort_folder(
                        self.current_folder_id,
                        mode=mode,
                        size_ranges=ranges,
                        dry_run=False,
                    ),
                    lambda r: (
                        messagebox.showinfo("Gotowe", f"Posortowano i przeniesiono {r['moved_files']} plików."),
                        self._refresh_current(),
                    ),
                )

        self._run_async("Przygotowywanie podglądu porządkowania...", preview, after_preview)

    def _upload_file(self):
        if not self._require_login():
            return
        path = filedialog.askopenfilename(title="Wybierz plik do wysłania")
        if not path:
            return
        self._run_async(
            f"Wysyłanie {os.path.basename(path)}...",
            lambda: self.client.upload_file(path, self.current_folder_id),
            lambda _: (messagebox.showinfo("Upload", "Plik został wysłany."), self._refresh_current()),
        )

    def _download_selected(self):
        if not self._require_login():
            return
        files = self._selected_files()
        if len(files) != 1:
            messagebox.showinfo("Pobieranie", "Zaznacz jeden plik do pobrania.")
            return
        f = files[0]
        dest = filedialog.asksaveasfilename(initialfile=f.name, title="Zapisz plik jako")
        if not dest:
            return
        self._run_async(
            f"Pobieranie {f.name}...",
            lambda: self.client.download_file(f.file_id, dest),
            lambda saved: messagebox.showinfo("Pobrano", f"Zapisano do:\n{saved}"),
        )

    # --- Baza SQLite ---

    def _sync_db(self):
        if not self._require_login():
            return

        def on_prog(fp, _fid, cnt, df, tf):
            self._set_status(f"Indeksowanie [{df}]: {fp} (+{cnt} plików, razem {tf})...")

        self._run_async(
            "Skanowanie konta do bazy SQLite (może potrwać chwilę)...",
            lambda: self.db.sync_from_client(self.client, progress_callback=on_prog),
            lambda r: (
                messagebox.showinfo(
                    "Indeksowanie zakończone",
                    f"Zapisano {r['files_count']} plików w {r['folders_count']} folderach ({format_size(r['total_bytes'])}).",
                ),
                self._search_db(),
            ),
        )

    def _import_db(self):
        path = filedialog.askopenfilename(
            title="Importuj listę plików do SQLite",
            filetypes=[("Listy plików", "*.csv *.json *.txt"), ("CSV", "*.csv"), ("JSON", "*.json"), ("TXT", "*.txt"), ("Wszystkie", "*.*")],
        )
        if not path:
            return
        replace = messagebox.askyesno(
            "Tryb importu",
            "Czy wyczyścić obecną zawartość bazy przed importem?\n\nTAK = zastąp bazę\nNIE = dopisz / zaktualizuj istniejące wpisy",
        )
        self._run_async(
            f"Importowanie {os.path.basename(path)}...",
            lambda: self.db.import_file_list(path, replace_existing=replace),
            lambda r: (
                messagebox.showinfo(
                    "Import zakończony",
                    f"Zaimportowano {r['files_count']} plików ({format_size(r['total_bytes'])}) z:\n{r['source']}",
                ),
                self._search_db(),
            ),
        )

    def _search_db(self):
        rows = self.db.search(
            query=self.db_query_var.get().strip() or None,
            extension=self.db_ext_var.get().strip() or None,
            limit=500,
        )
        self.db_table.delete(*self.db_table.get_children())
        for r in rows:
            self.db_table.insert(
                "",
                "end",
                values=(r["full_path"], (r["extension"] or "").upper(), format_size(r["size_bytes"]), r["uploaded_at"] or "-", r["file_id"]),
            )
        self.status_var.set(f"Wyników w bazie: {len(rows)}")

    def _show_stats(self):
        st = self.db.get_stats()
        top_ext = "\n".join(
            f"  .{r['ext']}: {r['files_count']} plików ({format_size(r['total_bytes'])})"
            for r in st["by_extension"][:10]
        )
        messagebox.showinfo(
            "Statystyki bazy SQLite",
            f"Foldery: {st['folders_count']}\nPliki: {st['files_count']}\nŁączny rozmiar: {format_size(st['total_bytes'])}\n\nTop rozszerzenia:\n{top_ext}",
        )

    def _show_duplicates(self):
        groups = self.db.find_duplicates()
        self.db_table.delete(*self.db_table.get_children())
        total_wasted = sum(g["wasted_bytes"] for g in groups)
        for g in groups:
            for item in g["items"]:
                self.db_table.insert(
                    "",
                    "end",
                    values=(
                        f"[DUP x{g['count']}] {item['full_path']}",
                        (item["extension"] or "").upper(),
                        format_size(item["size_bytes"]),
                        item["uploaded_at"] or "-",
                        item["file_id"],
                    ),
                )
        messagebox.showinfo("Duplikaty", f"Znaleziono {len(groups)} grup duplikatów.\nNadmiarowe dane: {format_size(total_wasted)}")

    def _cleanup_duplicates(self):
        if not self._require_login():
            return
        preview = self.organizer.cleanup_duplicates(self.db, action="move", dry_run=True)
        cnt = len(preview["candidates"])
        if cnt == 0:
            messagebox.showinfo("Duplikaty", "Brak duplikatów do przeniesienia.")
            return
        if not messagebox.askyesno("Czyszczenie duplikatów", f"Przenieść {cnt} nadmiarowych plików do /_Duplikaty?"):
            return
        self._run_async(
            f"Przenoszenie {cnt} duplikatów...",
            lambda: self.organizer.cleanup_duplicates(self.db, action="move", dry_run=False),
            lambda r: messagebox.showinfo("Gotowe", f"Przeniesiono {r['processed_count']} duplikatów do /_Duplikaty."),
        )

    def _export_db(self, fmt):
        ext = f".{fmt}"
        path = filedialog.asksaveasfilename(defaultextension=ext, initialfile=f"chomik_export{ext}")
        if not path:
            return
        cnt = self.db.export_json(path) if fmt == "json" else self.db.export_csv(path)
        messagebox.showinfo("Eksport", f"Wyeksportowano {cnt} rekordów do:\n{path}")


def launch_gui(db_path="chomik_index.db", initial_user=""):
    root = tk.Tk()
    ChomikManagerGUI(root, db_path=db_path, initial_user=initial_user)
    root.mainloop()
